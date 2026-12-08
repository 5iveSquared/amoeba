"""Connection status: guards on the generated column, and refresh-failure triage.

Two things keep `amoeba.gmail_connections.status` honest:

* `is_active` is `GENERATED ALWAYS`, so every write has to target `status`
  instead. The guards below check that both in the source and in the database.
* Only a grant Google has actually revoked may move a connection to
  `needs_reauth`. A 5xx or a rate limit must leave it active, because
  disconnecting over a transient blip costs the user a round trip through
  OAuth for nothing.
"""

import re
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import BusinessAccess, get_tenant_business_access
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.db.dependencies import get_session
from amoeba_api.main import create_app
from amoeba_api.schemas.businesses import BusinessRead
from amoeba_api.schemas.connectors import GmailConnection
from amoeba_api.services import gmail_auth, gmail_classifier
from amoeba_api.services.gmail_auth import _is_definitive_auth_failure

GMAIL_AUTH = Path(__file__).resolve().parents[2] / "src" / "amoeba_api" / "services" / "gmail_auth.py"
TEST_TOKEN_KEY = "status-test-token-encryption-key-0123456789"


def test_no_write_site_targets_the_generated_is_active_column():
    """is_active is GENERATED ALWAYS; writing it raises at runtime.

    A grep-level guard because the failure would otherwise only appear when a
    real connect or disconnect runs against a migrated database.
    """
    source = GMAIL_AUTH.read_text()

    assert not re.search(r"SET\s+is_active\s*=", source), "found an UPDATE writing is_active"
    assert not re.search(r"is_active\s*=\s*true,\s*\n\s*updated_at", source), "found an ON CONFLICT writing is_active"
    assert "is_active, updated_at)" not in source, "found an INSERT column list containing is_active"


@pytest.fixture()
def status_database(request):
    """The shared `clean_database` harness, skipped instead of errored."""
    try:
        return request.getfixturevalue("clean_database")
    except Exception as error:  # noqa: BLE001 - any harness failure is a skip
        pytest.skip(f"Postgres harness unavailable: {type(error).__name__}: {error}")


def test_the_database_itself_refuses_writes_to_is_active(status_database):
    """Ask PostgreSQL the question the grep guard only approximates.

    Those regexes are pinned to the shape of the SQL they were written against
    and see a single file, so they miss a reordered SET list, an ORM write, and
    anything in a fixture -- and a test-fixture INSERT was one of the two real
    breakages 0035 caused. This holds for every writer of the table.

    Both statements fail in parse analysis, before any row is touched, so the
    empty table and the unparented business_id below are deliberate.
    """
    connection = status_database

    with connection.cursor() as cursor:
        with pytest.raises(psycopg2.errors.GeneratedAlways):
            cursor.execute("UPDATE amoeba.gmail_connections SET is_active = false")
    connection.rollback()

    with connection.cursor() as cursor:
        with pytest.raises(psycopg2.errors.GeneratedAlways):
            cursor.execute(
                """
                INSERT INTO amoeba.gmail_connections
                    (business_id, gmail_address, refresh_token_encrypted,
                     access_token_encrypted, is_active)
                VALUES (
                    %s, 'owner@example.com',
                    extensions.pgp_sym_encrypt('refresh', %s),
                    extensions.pgp_sym_encrypt('access', %s), true
                )
                """,
                (uuid4(), TEST_TOKEN_KEY, TEST_TOKEN_KEY),
            )
    connection.rollback()


# ── Refresh-failure triage ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "status_code,body,expected",
    [
        # The only failure that is about the user's own grant.
        pytest.param(400, {"error": "invalid_grant"}, True, id="revoked-grant"),
        # Our client credentials, not theirs. A rotated or mistyped
        # AMOEBA_GOOGLE_CLIENT_SECRET produces these for every connection at
        # once, and Google reports invalid_client as a bare 401.
        pytest.param(401, {"error": "invalid_client"}, False, id="rotated-secret-401"),
        pytest.param(401, {}, False, id="rotated-secret-bare-401"),
        pytest.param(400, {"error": "invalid_client"}, False, id="rotated-secret-400"),
        pytest.param(400, {"error": "unauthorized_client"}, False, id="unauthorized-client"),
        # Our request, not their grant: an unset google_client_id earns this
        # one for every connection too. Its grant-level cause — a refresh token
        # we no longer hold — never reaches Google; see
        # test_a_connection_with_no_refresh_token_is_marked_needs_reauth.
        pytest.param(400, {"error": "invalid_request"}, False, id="malformed-request"),
        # Google having a bad minute.
        pytest.param(400, {"error": "temporarily_unavailable"}, False, id="temporary"),
        pytest.param(500, {}, False, id="server-error"),
        pytest.param(503, {}, False, id="unavailable"),
        pytest.param(429, {}, False, id="rate-limited"),
    ],
)
def test_only_a_revoked_grant_is_treated_as_definitive(status_code, body, expected):
    """Only the user's own revoked grant may disconnect them.

    A network blip must not permanently disconnect a healthy account — and
    neither may a credential of *ours*. `invalid_client`, its bare-401
    spelling, and `unauthorized_client` are an ops incident that fixes itself
    when the secret is restored. Marking connections `needs_reauth` over one
    would tell every user in the system that their connection expired, hand
    them a Reconnect that posts the same bad secret to the same endpoint, and
    still leave every row needing a manual reconnect afterwards.
    """
    assert _is_definitive_auth_failure(status_code, body) is expected


# ── The shape the UI receives ─────────────────────────────────────────────────


def test_gmail_connection_schema_carries_status_and_reauth_time():
    connection = GmailConnection(
        id="00000000-0000-0000-0000-000000000001",
        business_id="00000000-0000-0000-0000-000000000002",
        gmail_address="owner@example.com",
        is_active=False,
        status="needs_reauth",
        needs_reauth_at="2026-08-18T12:00:00Z",
        created_at="2026-08-01T00:00:00Z",
    )
    assert connection.status == "needs_reauth"
    assert connection.needs_reauth_at is not None


# ── Disconnecting a connection that has already expired ───────────────────────
#
# `disconnect()` used to read with `WHERE business_id = :id AND is_active = true`.
# Once `is_active` became `status = 'active'`, a `needs_reauth` row failed that
# guard and `disconnect()` returned before doing anything, while the endpoint
# still answered 204. Those rows are precisely the ones whose plaintext refresh
# token is still in the table and whose grant is still live in the user's Google
# account, and the UI offers no other way to revoke them.


BUSINESS_ID = UUID("00000000-0000-0000-0000-0000000000d1")


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


class _StubResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"stub HTTP {self.status_code}")


class _StubHttp:
    """Routes by URL substring and records every call, so nothing leaves the box."""

    def __init__(self, routes: dict[str, _StubResponse], calls: list[dict]) -> None:
        self.routes = routes
        self.calls = calls

    def __call__(self, *args, **kwargs) -> "_StubHttp":
        return self

    async def __aenter__(self) -> "_StubHttp":
        return self

    async def __aexit__(self, *_exc) -> bool:
        return False

    def _respond(self, url: str, **kwargs) -> _StubResponse:
        self.calls.append({"url": url, **kwargs})
        for fragment, response in self.routes.items():
            if fragment in url:
                # A route may be an exception instance. Returning status codes
                # is all these stubs could once do, which is exactly why the
                # transport-failure gap survived review: `httpx.ConnectError`
                # is not something a response object can express.
                if isinstance(response, Exception):
                    raise response
                return response
        return _StubResponse(404, {})

    async def post(self, url: str, **kwargs) -> _StubResponse:
        return self._respond(url, **kwargs)

    async def get(self, url: str, **kwargs) -> _StubResponse:
        return self._respond(url, **kwargs)


def _settings() -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        google_client_id="test-client-id",
        google_client_secret="test-secret",
        token_encryption_key=TEST_TOKEN_KEY,
        google_pubsub_topic="projects/proj/topics/t",
        frontend_url="http://localhost:3000",
        openapi_enabled=True,
    )


def _insert_business(connection) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status, base_currency
                ) VALUES (%s, 'Reconnect Co', 'Reconnect Co', 'reconnect-co', 'active', 'USD')
                """,
                (BUSINESS_ID,),
            )


def _insert_connection(
    connection,
    *,
    status: str,
    refresh_token: str = "rt-still-live",
    access_token: str = "at-stale",
    token_expires_at: str = "now() + interval '1 hour'",
    needs_reauth_at: str = "NULL",
    inbox_synced_through: str = "NULL",
) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                INSERT INTO amoeba.gmail_connections
                    (business_id, gmail_address, refresh_token_encrypted, access_token_encrypted,
                     token_expires_at, status, needs_reauth_at, inbox_synced_through)
                VALUES (%s, 'owner@example.com',
                        extensions.pgp_sym_encrypt(%s, %s),
                        extensions.pgp_sym_encrypt(%s, %s),
                        {token_expires_at}, %s, {needs_reauth_at}, {inbox_synced_through})
                """,
                (BUSINESS_ID, refresh_token, TEST_TOKEN_KEY, access_token, TEST_TOKEN_KEY, status),
            )


def _connection_id(connection):
    connection.rollback()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id FROM amoeba.gmail_connections WHERE business_id = %s", (BUSINESS_ID,)
        )
        row = cursor.fetchone()
    connection.rollback()
    return row[0]


def _read_connection(connection) -> dict:
    connection.rollback()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT status,
                   extensions.pgp_sym_decrypt(refresh_token_encrypted, %s),
                   extensions.pgp_sym_decrypt(access_token_encrypted, %s),
                   needs_reauth_at, is_active
            FROM amoeba.gmail_connections
            WHERE business_id = %s
            """,
            (TEST_TOKEN_KEY, TEST_TOKEN_KEY, BUSINESS_ID),
        )
        row = cursor.fetchone()
    connection.rollback()
    columns = ("status", "refresh_token", "access_token", "needs_reauth_at", "is_active")
    return dict(zip(columns, row, strict=True))


@pytest.fixture()
def status_engine(status_database):
    connection = status_database
    _insert_business(connection)
    engine = create_async_engine(_async_database_url(connection), poolclass=NullPool)
    try:
        yield engine
    finally:
        import asyncio

        asyncio.run(engine.dispose())


@pytest.fixture()
def stub_http(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Nothing in this module may reach Google."""
    calls: list[dict] = []
    routes = {
        gmail_auth._REVOKE_URL: _StubResponse(200, {}),
        gmail_auth._GMAIL_WATCH_STOP_URL: _StubResponse(200, {}),
        gmail_auth._TOKEN_URL: _StubResponse(200, {"access_token": "at-fresh", "expires_in": 3600}),
    }
    monkeypatch.setattr(gmail_auth.httpx, "AsyncClient", _StubHttp(routes, calls))
    monkeypatch.setattr(gmail_auth, "_status_test_routes", routes, raising=False)
    return calls


def _route(fragment: str, response: _StubResponse) -> None:
    gmail_auth._status_test_routes[fragment] = response


def test_disconnect_clears_the_secrets_of_an_expired_connection(
    status_database, status_engine, stub_http
):
    """The real `disconnect()`, driven against a real `needs_reauth` row.

    A hand-written UPDATE here would pass against the reverted `is_active =
    true` guard, so this calls the function under test and asserts the
    *post-state*: what matters is that the plaintext refresh token is gone and
    the grant was revoked, not that some predicate matched.
    """
    import asyncio

    _insert_connection(
        status_database,
        status="needs_reauth",
        needs_reauth_at="now() - interval '1 day'",
        token_expires_at="now() - interval '1 day'",
    )
    assert _read_connection(status_database)["is_active"] is False, (
        "precondition: an expired connection is not is_active, which is why the "
        "old guard skipped it"
    )

    async def _work() -> None:
        async with AsyncSession(status_engine) as session:
            await gmail_auth.disconnect(session, _settings(), business_id=BUSINESS_ID)
            await session.commit()

    asyncio.run(_work())

    row = _read_connection(status_database)
    assert row["refresh_token"] is None, "the encrypted refresh token survived a disconnect"
    assert row["access_token"] is None
    assert row["status"] == "disconnected"
    assert row["needs_reauth_at"] is None, "needs_reauth_at is set iff status is needs_reauth"
    assert any(gmail_auth._REVOKE_URL in call["url"] for call in stub_http), (
        "the grant must be revoked at Google, not merely marked disconnected locally"
    )


# ── The status endpoint ───────────────────────────────────────────────────────


GMAIL_STATUS = f"/v1/businesses/{BUSINESS_ID}/connectors/gmail"

PRINCIPAL = Principal(
    profile_id=UUID("00000000-0000-0000-0000-0000000000e1"),
    auth_user_id=UUID("00000000-0000-0000-0000-0000000000e3"),
    email="owner@example.com",
    display_name="Connection Owner",
)

BUSINESS_ACCESS = BusinessAccess(
    membership_id=UUID("00000000-0000-0000-0000-0000000000e2"),
    business=BusinessRead(
        id=BUSINESS_ID,
        legal_name="Reconnect Co",
        display_name="Reconnect Co",
        slug="reconnect-co",
        business_type=None,
        country_code="US",
        timezone="UTC",
        base_currency="USD",
        status="active",
    ),
)


@pytest.fixture()
def status_client(status_engine, stub_http):
    """The real router over a real database; only the tenant lookup is stubbed.

    `get_tenant_business_access` is overridden rather than seeded because
    membership resolution is another router's concern and is covered by its own
    tests; everything this endpoint actually does runs for real.
    """
    app = create_app(_settings())
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL
    app.dependency_overrides[get_tenant_business_access] = lambda: BUSINESS_ACCESS

    async def provide_session():
        async with AsyncSession(status_engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_status_reports_a_connection_that_needs_reauthorizing(status_client, status_database):
    """The whole point: an expired connection must not look like no connection.

    Before `status` existed this row was `is_active = false`, the endpoint read
    `... AND is_active = true`, and the Finance → Gmail tab rendered the
    never-connected empty state — so the user had no way to learn that their
    inbox had stopped arriving.
    """
    _insert_connection(
        status_database,
        status="needs_reauth",
        needs_reauth_at="now() - interval '2 days'",
        token_expires_at="now() - interval '2 days'",
    )

    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data is not None, "an expired connection must not be reported as absent"
    assert data["status"] == "needs_reauth"
    assert data["is_active"] is False
    assert data["needs_reauth_at"] is not None
    assert data["gmail_address"] == "owner@example.com"


def test_status_never_validates_a_connection_already_marked_needs_reauth(
    status_client, status_database, stub_http
):
    """`needs_reauth_at` must not creep forward every time the page loads."""
    _insert_connection(
        status_database,
        status="needs_reauth",
        needs_reauth_at="now() - interval '2 days'",
        token_expires_at="now() - interval '2 days'",
    )
    before = _read_connection(status_database)["needs_reauth_at"]

    assert status_client.get(GMAIL_STATUS).status_code == 200

    assert stub_http == [], "no token request may be made for a connection already known dead"
    assert _read_connection(status_database)["needs_reauth_at"] == before


def test_status_hides_a_deliberately_disconnected_connection(status_client, status_database):
    """A disconnect the user asked for is indistinguishable from never connecting."""
    _insert_connection(
        status_database,
        status="disconnected",
        refresh_token="",
        access_token="",
        token_expires_at="NULL",
    )

    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200
    # `response_model_exclude_none=True` drops the null `data` key entirely, so
    # the body is `{}` rather than `{"data": null}`. Tasks 5-7 branch on this,
    # and the whole shape rests on that one keyword -- assert the bytes, not
    # `.get("data") is None`, which cannot tell the two apart.
    assert response.json() == {}


def test_status_reports_nothing_when_no_connection_exists(status_client):
    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200
    assert response.json() == {}


def test_status_reports_a_healthy_connection_as_active(status_client, status_database):
    _insert_connection(status_database, status="active")

    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "active"
    assert data["is_active"] is True
    assert "needs_reauth_at" not in data, "an active connection has no reauth time to report"


def test_status_reports_a_revoked_grant_on_the_same_request_that_finds_it(
    status_client, status_database
):
    """Proactive validation: the row flips to needs_reauth and is reported now.

    Without the re-read the user would see `active` on the request that
    discovered the grant was dead, and the real state only on the next load.
    """
    _route(gmail_auth._TOKEN_URL, _StubResponse(400, {"error": "invalid_grant"}))
    _insert_connection(
        status_database, status="active", token_expires_at="now() - interval '1 minute'"
    )

    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200, "reporting state must never fail with the state"
    data = response.json()["data"]
    assert data["status"] == "needs_reauth"
    assert data["needs_reauth_at"] is not None

    persisted = _read_connection(status_database)
    assert persisted["status"] == "needs_reauth", "the transition must be committed, not rolled back"
    assert persisted["needs_reauth_at"] is not None


def test_status_leaves_a_connection_alone_when_google_is_merely_unavailable(
    status_client, status_database
):
    """A 503 from Google is not a revoked grant and must not disconnect anyone."""
    _route(gmail_auth._TOKEN_URL, _StubResponse(503, {}))
    _insert_connection(
        status_database, status="active", token_expires_at="now() - interval '1 minute'"
    )

    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200, "a transient Google failure must not 500 a status read"
    assert response.json()["data"]["status"] == "active"

    persisted = _read_connection(status_database)
    assert persisted["status"] == "active"
    assert persisted["needs_reauth_at"] is None


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(_StubResponse(401, {"error": "invalid_client"}), id="401-invalid-client"),
        pytest.param(_StubResponse(401, {}), id="bare-401"),
        pytest.param(_StubResponse(400, {"error": "invalid_client"}), id="400-invalid-client"),
    ],
)
def test_a_rotated_client_secret_leaves_every_healthy_mailbox_connected(
    status_client, status_database, response
):
    """The blast radius of one wrong environment variable.

    `AMOEBA_GOOGLE_CLIENT_SECRET` is rotated and the deployment still holds the
    old value. Google rejects the refresh for *every* connection in the system
    at once, though not one grant has been revoked. Marking them `needs_reauth`
    would tell every user their connection expired, offer a Reconnect that
    posts the same dead secret to this same endpoint and fails too, and still
    require a manual reconnect for each of them once ops fixed the secret.

    So the connection is left exactly as it is, and recovers by itself on the
    next status load after the secret is restored.
    """
    _route(gmail_auth._TOKEN_URL, response)
    _insert_connection(
        status_database, status="active", token_expires_at="now() - interval '1 minute'"
    )

    result = status_client.get(GMAIL_STATUS)

    assert result.status_code == 200, "our own broken credential must not 500 a status read"
    assert result.json()["data"]["status"] == "active", (
        "a user whose grant is still good must not be told their connection expired"
    )

    persisted = _read_connection(status_database)
    assert persisted["status"] == "active", "our credential failing is not their grant failing"
    assert persisted["needs_reauth_at"] is None


def test_a_connection_with_no_refresh_token_is_marked_needs_reauth(
    status_client, status_database, stub_http
):
    """Nothing to refresh with is a grant-level dead end, and is decided locally.

    Google answers a blank `refresh_token` with 400 `invalid_request` — the
    same code an unset `google_client_id` earns, which is why that code cannot
    be definitive. Classifying it transient instead would leave this row
    reading `active` forever while every scan told the user to try again
    shortly, so the case is settled before the request is made, where the fact
    is certain rather than inferred.
    """
    _insert_connection(
        status_database,
        status="active",
        refresh_token="",
        token_expires_at="now() - interval '1 minute'",
    )

    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200
    assert response.json()["data"]["status"] == "needs_reauth"

    persisted = _read_connection(status_database)
    assert persisted["status"] == "needs_reauth"
    assert persisted["needs_reauth_at"] is not None
    assert not [call for call in stub_http if gmail_auth._TOKEN_URL in call["url"]], (
        "a refresh with no refresh token has nothing to ask Google"
    )


def test_status_persists_a_refreshed_access_token(status_client, status_database):
    """Without the commit every status load would discard the refresh it just did."""
    _insert_connection(
        status_database, status="active", token_expires_at="now() - interval '1 minute'"
    )

    assert status_client.get(GMAIL_STATUS).status_code == 200

    assert _read_connection(status_database)["access_token"] == "at-fresh"


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(httpx.ConnectError("connection refused"), id="connect-error"),
        pytest.param(httpx.ReadTimeout("read timed out"), id="read-timeout"),
        pytest.param(httpx.ConnectTimeout("connect timed out"), id="connect-timeout"),
        pytest.param(httpx.RemoteProtocolError("server disconnected"), id="protocol-error"),
    ],
)
def test_status_survives_google_being_unreachable(status_client, status_database, failure):
    """A socket failure is not an HTTP status, and used to escape the catch.

    `except ApplicationError` only ever saw failures Google managed to express
    as a response. A refused connection or a timeout propagated and the Finance
    → Gmail tab answered 500 — for the single most common transient failure
    there is. The stub raises here rather than returning a status code, which
    is the case the earlier stubs structurally could not reach.
    """
    _route(gmail_auth._TOKEN_URL, failure)
    _insert_connection(
        status_database, status="active", token_expires_at="now() - interval '1 minute'"
    )

    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200, "an unreachable Google must not 500 a status read"
    assert response.json()["data"]["status"] == "active"

    persisted = _read_connection(status_database)
    assert persisted["status"] == "active", "a transport failure is not a revoked grant"
    assert persisted["needs_reauth_at"] is None


def test_status_survives_a_malformed_success_from_google(status_client, status_database):
    """A 200 carrying no `access_token` raises `KeyError` inside the refresh.

    `gmail_auth.get_valid_access_token` indexes `token_data["access_token"]`
    directly. That is not an `ApplicationError` either, so it took the settings
    tab down the same way a socket error did.
    """
    _route(gmail_auth._TOKEN_URL, _StubResponse(200, {"expires_in": 3600}))
    _insert_connection(
        status_database, status="active", token_expires_at="now() - interval '1 minute'"
    )

    response = status_client.get(GMAIL_STATUS)

    assert response.status_code == 200, "a malformed 200 must not 500 a status read"
    assert response.json()["data"]["status"] == "active"
    assert _read_connection(status_database)["status"] == "active"


# ── Racing a disconnect ───────────────────────────────────────────────────────


class _DisconnectingStub(_StubHttp):
    """Commits a disconnect from another connection mid-refresh.

    The race is otherwise untestable from outside: it needs the token POST to
    be in flight at the moment the other transaction commits, and the only
    place to stand between the SELECT and the UPDATE is inside the HTTP call.
    """

    def __init__(self, routes, calls, connection) -> None:
        super().__init__(routes, calls)
        self._connection = connection

    def _respond(self, url: str, **kwargs) -> _StubResponse:
        if gmail_auth._TOKEN_URL in url:
            with self._connection:
                with self._connection.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE amoeba.gmail_connections
                        SET status = 'disconnected', needs_reauth_at = NULL,
                            refresh_token_encrypted = NULL,
                            access_token_encrypted = NULL,
                            token_expires_at = NULL, updated_at = now()
                        WHERE business_id = %s
                        """,
                        (BUSINESS_ID,),
                    )
        return super()._respond(url, **kwargs)


def test_a_disconnect_racing_a_refresh_is_not_undone(
    status_database, status_engine, monkeypatch: pytest.MonkeyPatch
):
    """The user clicks Disconnect while the settings tab is validating the token.

    Nothing locks the row between the SELECT in `get_valid_access_token` and
    its `needs_reauth` UPDATE. Without `AND status <> 'disconnected'` on that
    UPDATE, the in-flight refresh resurrects the row the user just removed and
    the status endpoint commits it — leaving the tab telling them to reconnect
    a connection that no longer exists, with its tokens already cleared.

    This is newly reachable because validating on read makes that write fire
    while rendering the very page the Disconnect button lives on.
    """
    import asyncio

    calls: list[dict] = []
    routes = {gmail_auth._TOKEN_URL: _StubResponse(400, {"error": "invalid_grant"})}
    monkeypatch.setattr(
        gmail_auth.httpx, "AsyncClient", _DisconnectingStub(routes, calls, status_database)
    )

    _insert_connection(
        status_database, status="active", token_expires_at="now() - interval '1 minute'"
    )

    async def _work() -> None:
        async with AsyncSession(status_engine) as session:
            with pytest.raises(ApplicationError):
                await gmail_auth.get_valid_access_token(
                    session, _settings(), connection_id=_connection_id(status_database)
                )
            await session.commit()

    asyncio.run(_work())

    persisted = _read_connection(status_database)
    assert persisted["status"] == "disconnected", (
        "an in-flight refresh overwrote a disconnect the user had already committed"
    )
    assert persisted["needs_reauth_at"] is None
    assert persisted["refresh_token"] is None


# ── Sync health, as the UI receives it ────────────────────────────────────────
#
# The connection in the incident passed every assertion above: `active`, token
# refreshed that morning, no reauth needed. What it also was, and what this
# endpoint did not say, was forty days behind with 237 messages waiting and no
# push watch ever registered.


STALE_DAYS = 40


def test_status_reports_how_far_behind_the_inbox_is(status_client, status_database):
    """The silence this whole change exists to end.

    A healthy connection above an empty bill list is indistinguishable from a
    broken product unless the response says how long it has been since anything
    was read.
    """
    _route(
        gmail_classifier._GMAIL_MESSAGES_URL,
        _StubResponse(200, {"resultSizeEstimate": 237, "messages": [{"id": "m1"}]}),
    )
    _insert_connection(
        status_database,
        status="active",
        inbox_synced_through=f"now() - interval '{STALE_DAYS * 24} hours'",
    )

    data = status_client.get(GMAIL_STATUS).json()["data"]

    assert data["status"] == "active", "the grant is fine; the sync is not"
    assert data["inbox_synced_through"] is not None
    sync = data["sync"]
    assert sync["is_stale"] is True
    assert sync["hours_behind"] == pytest.approx(STALE_DAYS * 24, abs=1)
    assert sync["backlog_estimate"] == 237
    assert sync["push_registered"] is False, "pubsub_watch_expiry was never set"
    assert sync["can_scan"] is True
    assert sync["stale_after_hours"] == gmail_classifier.STALE_AFTER_HOURS


def test_status_stays_quiet_about_a_mailbox_read_minutes_ago(
    status_client, status_database
):
    """`is_stale` has to be false for a current mailbox or it means nothing."""
    _insert_connection(
        status_database,
        status="active",
        inbox_synced_through="now() - interval '10 minutes'",
        token_expires_at="now() + interval '1 hour'",
    )

    sync = status_client.get(GMAIL_STATUS).json()["data"]["sync"]

    assert sync["is_stale"] is False
    # `response_model_exclude_none=True` drops a null estimate entirely, which
    # is the right shape: nothing was probed, so nothing is claimed.
    assert "backlog_estimate" not in sync


def test_status_reports_an_unread_inbox_on_a_connection_made_and_never_scanned(
    status_client, status_database
):
    """Never synced is not up to date.

    This is the state every new connection starts in, and the one where an
    empty inbox is most likely to be mistaken for a broken integration.
    """
    _route(gmail_classifier._GMAIL_MESSAGES_URL, _StubResponse(500, {}))
    _insert_connection(status_database, status="active")

    data = status_client.get(GMAIL_STATUS).json()["data"]

    assert "inbox_synced_through" not in data, "nothing has been read yet"
    assert data["sync"]["is_stale"] is True
    # Gmail refused the probe. Reporting state must not fail with the state.
    assert "backlog_estimate" not in data["sync"]
