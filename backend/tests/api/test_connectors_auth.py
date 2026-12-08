"""Authentication for the two machine-to-machine surfaces on the connectors router.

The bug these tests exist for: `_scheduler_auth` built its expected header as
``f"Bearer {settings.google_scheduler_token.get_secret_value()}"``. The setting
defaults to ``SecretStr("")`` and was never set in `backend/.env`, so the
expected header was the literal string ``"Bearer "`` — which any caller can
send. That authorized `POST /v1/connectors/gmail/send-reminders`, which walks
every business with an active Gmail connection and mails every customer on file
from the owner's mailbox.

`POST /v1/connectors/gmail/webhook` had no authentication at all.

None of these tests need a database.
"""

import hmac
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import ValidationError

import jwt

from amoeba_api.api.v1.endpoints import connectors
from amoeba_api.core.config import Environment, Settings
from amoeba_api.db.dependencies import get_database, get_session
from amoeba_api.main import create_app
from amoeba_api.services import deployment_settings, gmail_sender


SCHEDULER_TOKEN = "s" * 40
SCHEDULER_ENDPOINTS = (
    "/v1/connectors/gmail/renew-watches",
    "/v1/connectors/gmail/send-reminders",
)
WEBHOOK = "/v1/connectors/gmail/webhook"
CONNECTION_ID = UUID("11111111-1111-1111-1111-111111111111")
BUSINESS_ID = UUID("22222222-2222-2222-2222-222222222222")


# ── Session stand-in ──────────────────────────────────────────────────────────


class _FakeResult:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def mappings(self) -> "_FakeResult":
        return self

    def scalars(self) -> "_FakeResult":
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any:
        return SimpleNamespace(**self._rows[0]) if self._rows else None

    def one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar_one(self) -> Any:
        return next(iter(self._rows[0].values()))

    def scalar_one_or_none(self) -> Any:
        if not self._rows:
            return None
        return next(iter(self._rows[0].values()))


class _RecordingSession:
    """Enough of `AsyncSession` to drive these routes and record what they ran."""

    def __init__(self, *, replay_counts: list[int] | None = None) -> None:
        self.statements: list[tuple[str, dict]] = []
        self.commits = 0
        self.rollbacks = 0
        self._replay_counts = list(replay_counts or [])

    @property
    def sql(self) -> list[str]:
        return [statement for statement, _ in self.statements]

    def ran(self, fragment: str) -> bool:
        return any(fragment in statement for statement in self.sql)

    async def execute(self, statement: Any, parameters: dict | None = None) -> _FakeResult:
        sql = str(statement)
        self.statements.append((sql, dict(parameters or {})))

        if "amoeba.rate_limit_buckets" in sql:
            count = self._replay_counts.pop(0) if self._replay_counts else 1
            return _FakeResult([{"request_count": count}])
        if "pg_try_advisory_xact_lock" in sql:
            # Nothing else is running the job: the route's own claim succeeds.
            return _FakeResult([{"locked": True}])
        if "amoeba.scheduled_job_settings" in sql:
            # Every scheduled job is switched on; these tests are about auth.
            return _FakeResult([{"enabled": True}])
        if "FROM amoeba.gmail_connections" in sql:
            return _FakeResult([])
        return _FakeResult([])

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


def _build_client(
    *,
    scheduler_token: str,
    replay_counts: list[int] | None = None,
    recorder: dict | None = None,
) -> Iterator[TestClient]:
    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        google_scheduler_token=scheduler_token,
        openapi_enabled=True,
    )
    app = create_app(settings)

    async def provide_session():
        session = _RecordingSession(replay_counts=replay_counts)
        if recorder is not None:
            recorder["session"] = session
        yield session

    @asynccontextmanager
    async def lock_session() -> AsyncIterator[_RecordingSession]:
        yield _RecordingSession()

    app.dependency_overrides[get_session] = provide_session
    # The scheduled routes take the job's lock on a session of their own.
    app.dependency_overrides[get_database] = lambda: SimpleNamespace(
        session_factory=lock_session
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture()
def recorder() -> dict:
    return {}


@pytest.fixture(autouse=True)
def _forget_cached_settings() -> Iterator[None]:
    """No test inherits another's view of the deployment settings.

    The webhook's audience is read through a cache that outlives a test by
    thirty seconds, so without this whether the table is consulted at all would
    depend on which file ran first.
    """
    deployment_settings.invalidate()
    yield
    deployment_settings.invalidate()


@pytest.fixture()
def unconfigured_client(recorder) -> Iterator[TestClient]:
    """An API deployed exactly as production is today: no scheduler token."""
    yield from _build_client(scheduler_token="", recorder=recorder)


@pytest.fixture()
def configured_client(recorder) -> Iterator[TestClient]:
    yield from _build_client(scheduler_token=SCHEDULER_TOKEN, recorder=recorder)


@pytest.fixture(autouse=True)
def _no_outbound_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    """`send-reminders` must never reach Gmail from a test.

    Returns a `ReminderOutcome` rather than a bare count: the reminder
    functions now report per-send failures alongside the count, because the
    endpoint used to hard-code `errors=[]` and report a wholly broken Gmail
    connection as a success.
    """

    async def _sent(session, settings):  # noqa: ANN001 - stand-in signature
        return gmail_sender.ReminderOutcome(sent=0, errors=[])

    monkeypatch.setattr(gmail_sender, "send_ar_reminders", _sent)
    monkeypatch.setattr(gmail_sender, "send_ap_reminders", _sent)


# ── 1a. The empty-token bypass ────────────────────────────────────────────────


@pytest.mark.parametrize("endpoint", SCHEDULER_ENDPOINTS)
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-header"),
        # The exact string the old implementation compared against and accepted.
        pytest.param({"Authorization": "Bearer "}, id="bearer-trailing-space"),
        pytest.param({"Authorization": "Bearer"}, id="bearer-bare"),
        pytest.param({"Authorization": "Bearer anything"}, id="bearer-guess"),
        pytest.param({"Authorization": "bearer "}, id="lowercase-scheme"),
    ],
)
def test_scheduler_endpoints_fail_closed_when_token_unset(
    unconfigured_client, recorder, endpoint, headers
):
    """No configured secret means no caller can be authorized — 503, never 200.

    `Authorization: Bearer ` is the payload that used to work: with an empty
    secret the expected header was the literal `"Bearer "`.
    """
    response = unconfigured_client.post(endpoint, headers=headers)

    assert response.status_code == 503
    assert response.json()["type"].endswith("/scheduler-not-configured")
    # Nothing ran: no reminder query, no watch query, no transaction.
    assert recorder["session"].statements == []


@pytest.mark.parametrize("endpoint", SCHEDULER_ENDPOINTS)
def test_scheduler_endpoints_reject_wrong_token(configured_client, recorder, endpoint):
    response = configured_client.post(
        endpoint, headers={"Authorization": f"Bearer {'s' * 39}x"}
    )

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert recorder["session"].statements == []


@pytest.mark.parametrize("endpoint", SCHEDULER_ENDPOINTS)
@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_scheduler_endpoints_accept_correct_token(configured_client, endpoint, scheme):
    """The scheme is parsed, not string-compared, so casing behaves predictably."""
    response = configured_client.post(
        endpoint, headers={"Authorization": f"{scheme} {SCHEDULER_TOKEN}"}
    )

    assert response.status_code == 200


def test_scheduler_auth_uses_constant_time_comparison(monkeypatch: pytest.MonkeyPatch):
    """A plain `!=` on a secret leaks its prefix through response timing."""
    calls: list[tuple[str, str]] = []
    real = hmac.compare_digest

    def recording(left, right):
        calls.append((left, right))
        return real(left, right)

    monkeypatch.setattr(connectors.hmac, "compare_digest", recording)

    settings = Settings(
        environment=Environment.TEST,
        google_scheduler_token=SCHEDULER_TOKEN,
    )
    connectors._verify_shared_secret(settings, SCHEDULER_TOKEN)

    assert calls == [(SCHEDULER_TOKEN, SCHEDULER_TOKEN)]


def test_scheduler_auth_never_calls_compare_digest_on_an_empty_secret(
    monkeypatch: pytest.MonkeyPatch,
):
    """Fail closed happens *before* any comparison; '' must never be an expectation."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        connectors.hmac,
        "compare_digest",
        lambda left, right: calls.append((left, right)) or True,
    )

    settings = Settings(environment=Environment.TEST, google_scheduler_token="")

    with pytest.raises(connectors.ApplicationError) as caught:
        connectors._verify_shared_secret(settings, "")

    assert caught.value.status_code == 503
    assert calls == []


@pytest.mark.xfail(
    reason=(
        "Requires the `google_scheduler_token` entry in "
        "`validate_production_settings`. `core/config.py` is owned by another "
        "change in this wave; this test is the acceptance criterion waiting for it."
    ),
    strict=False,
)
def test_production_settings_require_scheduler_token():
    with pytest.raises(ValidationError):
        Settings(
            environment=Environment.PRODUCTION,
            database_url="postgresql+asyncpg://user:secret@db/amoeba",
            supabase_url="https://exampleprojectref.supabase.co",
            supabase_jwt_audience="authenticated",
            gcs_bucket="amoeba-private",
            google_scheduler_token="",
        )


# ── 1b. Webhook authentication ────────────────────────────────────────────────


def _push_body(email: str = "owner@example.com", history_id: str = "424242") -> dict:
    import base64
    import json

    payload = json.dumps({"emailAddress": email, "historyId": history_id}).encode()
    return {"message": {"data": base64.b64encode(payload).decode()}}


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-header"),
        pytest.param({"Authorization": "Bearer "}, id="bearer-trailing-space"),
        pytest.param({"Authorization": "Bearer wrong"}, id="wrong-token"),
    ],
)
def test_webhook_rejects_unauthenticated_request(configured_client, recorder, headers):
    response = configured_client.post(WEBHOOK, json=_push_body(), headers=headers)

    assert response.status_code == 401
    assert recorder["session"].statements == []


def test_webhook_fails_closed_when_no_credential_is_configured(
    unconfigured_client, recorder
):
    """With neither an audience nor a shared secret there is no way to tell
    Pub/Sub apart from anyone else, so the endpoint refuses rather than
    processing caller-supplied mailbox names."""
    response = unconfigured_client.post(WEBHOOK, json=_push_body())

    assert response.status_code == 503
    assert recorder["session"].statements == []


def test_webhook_accepts_the_shared_secret_as_a_query_parameter(configured_client):
    """Pub/Sub push endpoints can carry the secret in the URL as well."""
    response = configured_client.post(
        f"{WEBHOOK}?token={SCHEDULER_TOKEN}", json=_push_body()
    )

    assert response.status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="empty-object"),
        pytest.param({"message": {}}, id="no-data"),
        pytest.param({"message": {"data": "!!!not-base64!!!"}}, id="not-base64"),
        pytest.param({"message": {"data": "eyJub3BlIjogdHJ1ZX0="}}, id="no-email-address"),
    ],
)
def test_webhook_acks_malformed_payload_from_authenticated_caller(
    configured_client, caplog, body
):
    """Anything but 200 makes Pub/Sub retry a message that can never succeed."""
    with caplog.at_level("WARNING", logger="amoeba_api.api.v1.endpoints.connectors"):
        response = configured_client.post(
            WEBHOOK, json=body, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"}
        )

    assert response.status_code == 200
    assert any(record.levelname == "WARNING" for record in caplog.records)


def test_webhook_ignores_replayed_history_id(recorder):
    """A `(emailAddress, historyId)` pair already counted this minute is dropped.

    Pub/Sub delivers at-least-once. Processing the same notification twice means
    a second round of Gmail fetches and Claude calls over the same messages.
    """
    client_iter = _build_client(
        scheduler_token=SCHEDULER_TOKEN, replay_counts=[2], recorder=recorder
    )
    with next(client_iter) as client:
        response = client.post(
            WEBHOOK,
            json=_push_body(),
            headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"},
        )

    session = recorder["session"]
    assert response.status_code == 200
    assert session.ran("amoeba.rate_limit_buckets")
    # Dropped before the connection lookup, so nothing was scheduled.
    assert not session.ran("FROM amoeba.gmail_connections")


def test_webhook_processes_the_first_delivery_of_a_history_id(recorder):
    client_iter = _build_client(
        scheduler_token=SCHEDULER_TOKEN, replay_counts=[1], recorder=recorder
    )
    with next(client_iter) as client:
        response = client.post(
            WEBHOOK,
            json=_push_body(),
            headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"},
        )

    session = recorder["session"]
    assert response.status_code == 200
    assert session.ran("FROM amoeba.gmail_connections")


# ── Preferred credential: the Pub/Sub OIDC token ──────────────────────────────


AUDIENCE = "https://api.amoeba.test/v1/connectors/gmail/webhook"


class _StubSigningKey:
    def __init__(self, key: Any) -> None:
        self.key = key
        self.algorithm_name = "RS256"


class _StubJWKSClient:
    """Stands in for `PyJWKClient` so the test never reaches Google."""

    def __init__(self, public_key: Any) -> None:
        self._public_key = public_key

    def get_signing_key_from_jwt(self, token: str) -> _StubSigningKey:
        return _StubSigningKey(self._public_key)


@pytest.fixture(scope="module")
def rsa_key_pair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


@pytest.fixture()
def oidc_client(monkeypatch: pytest.MonkeyPatch, rsa_key_pair, recorder) -> Iterator[TestClient]:
    """A webhook configured with an OIDC audience rather than a shared secret.

    The endpoint reads `google_pubsub_audience` through `_pubsub_audience`,
    which asks `deployment_settings` and so needs a session; patching that one
    seam keeps these tests about the OIDC verification rather than about where
    the audience was configured.
    """

    async def audience(session, settings):  # noqa: ANN001 - stand-in signature
        return AUDIENCE

    monkeypatch.setattr(connectors, "_pubsub_audience", audience)

    _, public_key = rsa_key_pair
    client_iter = _build_client(scheduler_token="", recorder=recorder)
    client = next(client_iter)
    client.app.state.pubsub_jwks_client = _StubJWKSClient(public_key)
    with client:
        yield client


def _oidc_token(private_key, **overrides) -> str:
    claims = {
        "iss": "https://accounts.google.com",
        "aud": AUDIENCE,
        "azp": "pubsub@amoeba.iam.gserviceaccount.com",
        "email": "pubsub@amoeba.iam.gserviceaccount.com",
        "email_verified": True,
        "exp": 4102444800,
        "iat": 1,
    }
    claims.update(overrides)
    return jwt.encode(claims, private_key, algorithm="RS256")


def test_webhook_accepts_a_valid_pubsub_oidc_token(oidc_client, rsa_key_pair, recorder):
    private_key, _ = rsa_key_pair
    response = oidc_client.post(
        WEBHOOK,
        json=_push_body(),
        headers={"Authorization": f"Bearer {_oidc_token(private_key)}"},
    )

    assert response.status_code == 200
    assert recorder["session"].ran("FROM amoeba.gmail_connections")


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"aud": "https://somewhere-else.test"}, id="wrong-audience"),
        pytest.param({"iss": "https://accounts.evil.test"}, id="wrong-issuer"),
        pytest.param({"email_verified": False}, id="unverified-service-account"),
        pytest.param({"exp": 1}, id="expired"),
    ],
)
def test_webhook_rejects_a_bad_pubsub_oidc_token(
    oidc_client, rsa_key_pair, recorder, overrides
):
    private_key, _ = rsa_key_pair
    response = oidc_client.post(
        WEBHOOK,
        json=_push_body(),
        headers={"Authorization": f"Bearer {_oidc_token(private_key, **overrides)}"},
    )

    assert response.status_code == 401
    assert recorder["session"].statements == []


def test_webhook_rejects_a_token_signed_by_the_wrong_key(oidc_client, recorder):
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    response = oidc_client.post(
        WEBHOOK,
        json=_push_body(),
        headers={"Authorization": f"Bearer {_oidc_token(other_key)}"},
    )

    assert response.status_code == 401
    assert recorder["session"].statements == []


def test_webhook_rejects_an_unsigned_token(oidc_client, recorder):
    """`alg: none` is the classic JWT bypass; the algorithm allowlist blocks it."""
    unsigned = jwt.encode(
        {"iss": "https://accounts.google.com", "aud": AUDIENCE, "exp": 4102444800},
        key="",
        algorithm="none",
    )

    response = oidc_client.post(
        WEBHOOK, json=_push_body(), headers={"Authorization": f"Bearer {unsigned}"}
    )

    assert response.status_code == 401
    assert recorder["session"].statements == []
