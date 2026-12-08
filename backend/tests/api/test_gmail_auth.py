"""Gmail OAuth state handling and token lifecycle.

Four defects these tests pin down:

* `state` was `str(business_id)` — unsigned, guessable, and bound to nothing.
  The callback is unauthenticated by construction, so anyone who reached it
  with a valid `code` and a business UUID could bind a mailbox to that
  business, and `send_ar_reminders` would then mail that business's customers
  from it.
* Google omits `refresh_token` on re-consent, and the upsert wrote
  `EXCLUDED.refresh_token` unconditionally — so reconnecting an already
  connected mailbox replaced a working refresh token with `''` and the
  connection could never refresh again.
* Disconnect flipped `is_active` and left both tokens in plaintext, and never
  told Google to revoke the grant.
* Any non-200 from Google's token endpoint marked the connection
  `needs_reauth` — so a 5xx or a rate limit permanently forced the user back
  through OAuth over a blip Google would have recovered from on its own.

The state-lifecycle tests are database-backed because the single-use and
expiry rules live in SQL; they skip when the local Postgres harness cannot
start rather than asserting nothing.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import deployment_settings, gmail_auth
from amoeba_api.services.gmail_auth import (
    _token_is_expiring,
    build_oauth_url,
    consume_oauth_state,
)


BUSINESS_ID = UUID("00000000-0000-0000-0000-000000000001")
PROFILE_ID = UUID("00000000-0000-0000-0000-0000000000a1")


@pytest.fixture()
def settings():
    return Settings(
        google_client_id="test-client-id",
        google_client_secret="test-secret",
        token_encryption_key="test-token-encryption-key-0123456789abcdef",
        google_pubsub_topic="projects/proj/topics/t",
        google_scheduler_token="sched",
        frontend_url="http://localhost:3000",
        supabase_url="http://localhost:54321",
        supabase_jwt_audience="authenticated",
    )


@pytest.fixture(autouse=True)
def _forget_cached_settings() -> Iterator[None]:
    """`deployment_settings` caches for 30 seconds; no test may inherit that.

    The Pub/Sub topic is read through it now, so a test that answers the
    settings table with one value would otherwise decide what the next test
    sees.
    """
    deployment_settings.invalidate()
    yield
    deployment_settings.invalidate()


# ── Recording session ─────────────────────────────────────────────────────────


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def mappings(self) -> "_FakeResult":
        return self

    def scalars(self) -> "_FakeResult":
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self) -> Any:
        if not self._rows:
            return None
        row = self._rows[0]
        return next(iter(row.values())) if isinstance(row, dict) else row


class _RecordingSession:
    def __init__(self, *, responses: list[tuple[str, list[Any]]] | None = None) -> None:
        self.statements: list[tuple[str, dict]] = []
        self._responses = list(responses or [])

    @property
    def sql(self) -> list[str]:
        return [statement for statement, _ in self.statements]

    def find(self, fragment: str) -> tuple[str, dict]:
        for statement, parameters in self.statements:
            if fragment in statement:
                return statement, parameters
        raise AssertionError(f"{fragment!r} never ran; saw {self.sql}")

    def ran(self, fragment: str) -> bool:
        return any(fragment in statement for statement in self.sql)

    async def execute(self, statement: Any, parameters: dict | None = None) -> _FakeResult:
        sql = str(statement)
        self.statements.append((sql, dict(parameters or {})))
        for fragment, rows in self._responses:
            if fragment in sql:
                return _FakeResult(rows)
        return _FakeResult([])

    async def commit(self) -> None:
        pass

    async def rollback(self) -> None:
        pass


# ── httpx stand-in ────────────────────────────────────────────────────────────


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
    """Routes by URL substring and records every call gmail_auth makes."""

    def __init__(self, routes: dict[str, _StubResponse], calls: list[dict]) -> None:
        self.routes = routes
        self.calls = calls

    def __call__(self, *args: Any, **kwargs: Any) -> "_StubHttp":
        return self

    async def __aenter__(self) -> "_StubHttp":
        return self

    async def __aexit__(self, *_exc: Any) -> bool:
        return False

    def _respond(self, method: str, url: str, **kwargs: Any) -> _StubResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        for fragment, response in self.routes.items():
            if fragment in url:
                return response
        return _StubResponse(404, {})

    async def post(self, url: str, **kwargs: Any) -> _StubResponse:
        return self._respond("POST", url, **kwargs)

    async def get(self, url: str, **kwargs: Any) -> _StubResponse:
        return self._respond("GET", url, **kwargs)


@pytest.fixture()
def http_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []
    routes = {
        gmail_auth._TOKEN_URL: _StubResponse(
            200, {"access_token": "at-new", "expires_in": 3600}
        ),
        gmail_auth._GMAIL_PROFILE_URL: _StubResponse(
            200, {"emailAddress": "owner@example.com"}
        ),
        gmail_auth._GMAIL_WATCH_URL: _StubResponse(
            200, {"expiration": "1800000000000"}
        ),
        gmail_auth._REVOKE_URL: _StubResponse(200, {}),
    }
    monkeypatch.setattr(gmail_auth.httpx, "AsyncClient", _StubHttp(routes, calls))
    monkeypatch.setattr(gmail_auth, "_stub_routes", routes, raising=False)
    return calls


def _set_route(calls: list[dict], fragment: str, response: _StubResponse) -> None:
    gmail_auth._stub_routes[fragment] = response


# ── 2a. `state` is a nonce ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_oauth_state_is_a_nonce_not_the_business_id(settings):
    session = _RecordingSession()

    url = await build_oauth_url(
        session, settings, business_id=BUSINESS_ID, profile_id=PROFILE_ID
    )

    assert str(BUSINESS_ID) not in url
    assert str(PROFILE_ID) not in url

    _, parameters = session.find("INSERT INTO amoeba.oauth_states")
    assert parameters["business_id"] == BUSINESS_ID
    assert parameters["profile_id"] == PROFILE_ID
    nonce = parameters["nonce"]
    assert len(nonce) >= 32
    assert f"state={nonce}" in url


@pytest.mark.asyncio
async def test_two_oauth_urls_never_share_a_state(settings):
    first = _RecordingSession()
    second = _RecordingSession()

    await build_oauth_url(first, settings, business_id=BUSINESS_ID, profile_id=PROFILE_ID)
    await build_oauth_url(second, settings, business_id=BUSINESS_ID, profile_id=PROFILE_ID)

    assert (
        first.find("INSERT INTO amoeba.oauth_states")[1]["nonce"]
        != second.find("INSERT INTO amoeba.oauth_states")[1]["nonce"]
    )


@pytest.mark.asyncio
async def test_build_oauth_url_contains_required_params(settings):
    session = _RecordingSession()

    url = await build_oauth_url(
        session, settings, business_id=BUSINESS_ID, profile_id=PROFILE_ID
    )

    assert "accounts.google.com" in url
    assert "gmail.readonly" in url
    assert "gmail.send" in url
    assert "test-client-id" in url
    assert "access_type=offline" in url


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["", "   ", "x" * 129])
async def test_consume_rejects_malformed_state_before_touching_the_database(state):
    session = _RecordingSession()

    with pytest.raises(ApplicationError) as caught:
        await consume_oauth_state(session, state=state)

    assert caught.value.status_code == 400
    assert session.statements == []


# ── Token lifecycle ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_exchange_code_preserves_existing_refresh_token_when_google_omits_it(
    settings, http_calls
):
    """Re-consent used to overwrite a working refresh token with ''."""
    # Matched on the decrypt expression rather than a bare column name. The old
    # matcher was `SELECT refresh_token FROM ...`, which kept matching a query
    # whose column had been dropped — the fake answered happily while the real
    # statement could not have run at all.
    session = _RecordingSession(
        responses=[("pgp_sym_decrypt(refresh_token_encrypted", ["stored-refresh"])]
    )

    await gmail_auth.exchange_code(
        session,
        settings,
        code="auth-code",
        business_id=BUSINESS_ID,
        connected_by_profile_id=PROFILE_ID,
    )

    statement, parameters = session.find("INSERT INTO amoeba.gmail_connections")
    assert parameters["refresh_token"] == ""
    # The stored value wins whenever Google sends nothing.
    assert "COALESCE(" in statement
    assert "refresh_token_encrypted" in statement
    assert "amoeba.gmail_connections.refresh_token_encrypted" in statement


@pytest.mark.asyncio
async def test_exchange_code_rejects_new_connection_without_refresh_token(
    settings, http_calls
):
    """A first connection with no refresh token is unusable an hour later."""
    session = _RecordingSession()

    with pytest.raises(ApplicationError) as caught:
        await gmail_auth.exchange_code(
            session,
            settings,
            code="auth-code",
            business_id=BUSINESS_ID,
            connected_by_profile_id=PROFILE_ID,
        )

    assert caught.value.status_code == 502
    assert caught.value.problem_type == "gmail-refresh-token-missing"
    assert not session.ran("INSERT INTO amoeba.gmail_connections")


@pytest.mark.asyncio
async def test_exchange_code_records_the_connecting_profile(settings, http_calls):
    _set_route(
        http_calls,
        gmail_auth._TOKEN_URL,
        _StubResponse(
            200,
            {"access_token": "at", "refresh_token": "rt-fresh", "expires_in": 3600},
        ),
    )
    session = _RecordingSession()

    await gmail_auth.exchange_code(
        session,
        settings,
        code="auth-code",
        business_id=BUSINESS_ID,
        connected_by_profile_id=PROFILE_ID,
    )

    _, parameters = session.find("INSERT INTO amoeba.gmail_connections")
    assert parameters["profile_id"] == PROFILE_ID
    assert parameters["refresh_token"] == "rt-fresh"


@pytest.mark.asyncio
async def test_exchange_code_survives_a_failed_watch_registration(
    settings, http_calls, caplog
):
    """A swallowed failure left `pubsub_watch_expiry` NULL and said nothing."""
    _set_route(
        http_calls,
        gmail_auth._TOKEN_URL,
        _StubResponse(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 60}),
    )
    _set_route(http_calls, gmail_auth._GMAIL_WATCH_URL, _StubResponse(500, {}))
    session = _RecordingSession()

    with caplog.at_level("WARNING", logger="amoeba_api.services.gmail_auth"):
        await gmail_auth.exchange_code(
            session,
            settings,
            code="auth-code",
            business_id=BUSINESS_ID,
            connected_by_profile_id=PROFILE_ID,
        )

    _, parameters = session.find("INSERT INTO amoeba.gmail_connections")
    assert parameters["watch_expiry"] is None
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert warnings and warnings[0].exc_info is not None


@pytest.mark.asyncio
async def test_disconnect_revokes_and_clears_tokens(settings, http_calls):
    session = _RecordingSession(
        responses=[
            (
                "SELECT id,",
                [
                    {
                        "id": uuid4(),
                        "access_token": "at",
                        "token_expires_at": datetime.now(UTC) + timedelta(hours=1),
                        "refresh_token": "rt-live",
                    }
                ],
            )
        ]
    )

    await gmail_auth.disconnect(session, settings, business_id=BUSINESS_ID)

    revocations = [
        call for call in http_calls if gmail_auth._REVOKE_URL in call["url"]
    ]
    assert revocations, "the grant must be revoked at Google, not just marked inactive"
    assert revocations[0]["data"] == {"token": "rt-live"}

    statement, _ = session.find("UPDATE amoeba.gmail_connections")
    assert "refresh_token_encrypted = NULL" in statement
    assert "access_token_encrypted = NULL" in statement
    assert "status = 'disconnected'" in statement


@pytest.mark.asyncio
async def test_disconnect_logs_a_refused_revocation(settings, http_calls, caplog):
    _set_route(http_calls, gmail_auth._REVOKE_URL, _StubResponse(400, {}))
    session = _RecordingSession(
        responses=[
            (
                "SELECT id,",
                [
                    {
                        "id": uuid4(),
                        "access_token": "at",
                        "token_expires_at": datetime.now(UTC) + timedelta(hours=1),
                        "refresh_token": "rt-live",
                    }
                ],
            )
        ]
    )

    with caplog.at_level("WARNING", logger="amoeba_api.services.gmail_auth"):
        await gmail_auth.disconnect(session, settings, business_id=BUSINESS_ID)

    assert any("revocation" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_renew_watches_includes_null_expiry(settings, http_calls):
    """`NULL <= now() + 24h` is never true, so a connection whose watch never
    registered was skipped forever and push silently never worked for it."""
    session = _RecordingSession()

    await gmail_auth.renew_expiring_watches(session, settings)

    statement, _ = session.find("SELECT id FROM amoeba.gmail_connections")
    assert "pubsub_watch_expiry IS NULL" in statement


@pytest.mark.asyncio
async def test_renew_watches_reports_per_connection_errors(settings, http_calls):
    """The endpoint used to hard-code `errors=[]` no matter what happened."""
    _set_route(http_calls, gmail_auth._GMAIL_WATCH_URL, _StubResponse(500, {}))
    connection_id = uuid4()
    session = _RecordingSession(
        responses=[
            ("SELECT id FROM amoeba.gmail_connections", [connection_id]),
            (
                "SELECT extensions.pgp_sym_decrypt(access_token_encrypted",
                [
                    {
                        "access_token": "at",
                        "token_expires_at": datetime.now(UTC) + timedelta(hours=1),
                        "refresh_token": "rt",
                    }
                ],
            ),
        ]
    )

    renewed, errors = await gmail_auth.renew_expiring_watches(session, settings)

    assert renewed == 0
    assert len(errors) == 1
    assert str(connection_id) in errors[0]


# ── Push watches ──────────────────────────────────────────────────────────────
#
# A Gmail watch expires after seven days, so push is only ever as alive as
# whatever re-registers it. The mailbox in the incident had
# `pubsub_watch_expiry IS NULL`: no watch had been registered at all, nothing
# was calling this job, and the connection still read `active` everywhere a
# person could see it.


def _watch_settings(settings, topic: str):
    """The same settings with the Pub/Sub topic replaced."""
    return settings.model_copy(update={"google_pubsub_topic": topic})


#: The read `deployment_settings` performs for a stored value. A
#: `_RecordingSession` answers the settings table by matching on it, which is
#: how these tests exercise the database path without a database.
_SETTINGS_SELECT = "FROM amoeba.deployment_settings"

#: What `http_calls` has Gmail return from `users.watch`, as a datetime.
STUB_WATCH_EXPIRY = datetime.fromtimestamp(1800000000, tz=UTC)


def _stored_topic(topic: str, *, also: list[tuple[str, list[Any]]] | None = None):
    """A session whose settings table holds `topic` and nothing else does."""
    return _RecordingSession(
        responses=[(_SETTINGS_SELECT, [{"value": topic}]), *(also or [])]
    )


def _one_connection(connection_id: UUID) -> list[tuple[str, list[Any]]]:
    """The rows renewal needs: one connection id, and a token to refresh with."""
    return [
        ("SELECT id FROM amoeba.gmail_connections", [connection_id]),
        (
            "SELECT extensions.pgp_sym_decrypt(access_token_encrypted",
            [
                {
                    "access_token": "at",
                    "token_expires_at": datetime.now(UTC) + timedelta(hours=1),
                    "refresh_token": "rt",
                }
            ],
        ),
    ]


@pytest.mark.asyncio
async def test_connecting_registers_a_watch_when_a_topic_is_configured(
    settings, http_calls
):
    _set_route(
        http_calls,
        gmail_auth._TOKEN_URL,
        _StubResponse(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600}),
    )
    session = _RecordingSession()

    await gmail_auth.exchange_code(
        session,
        settings,
        code="auth-code",
        business_id=BUSINESS_ID,
        connected_by_profile_id=PROFILE_ID,
    )

    watch_calls = [c for c in http_calls if gmail_auth._GMAIL_WATCH_URL in c["url"]]
    assert len(watch_calls) == 1, "connecting must register the push watch"
    assert watch_calls[0]["json"]["topicName"] == settings.google_pubsub_topic
    assert watch_calls[0]["json"]["labelIds"] == ["INBOX"]

    _, parameters = session.find("INSERT INTO amoeba.gmail_connections")
    assert parameters["watch_expiry"] is not None, (
        "the expiry Google returned must be stored, or renewal cannot tell a "
        "registered watch from one that never existed"
    )


@pytest.mark.asyncio
async def test_connecting_without_a_topic_asks_google_for_nothing(settings, http_calls):
    """With no topic there is nothing to watch against.

    Asking anyway earns a 400 that reads in the log exactly like a broken
    grant, which is the wrong thing for an operator to go chasing. The
    connection is still made — polling works — and `pubsub_watch_expiry` stays
    NULL, which is what the UI reports as "push unavailable".
    """
    _set_route(
        http_calls,
        gmail_auth._TOKEN_URL,
        _StubResponse(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600}),
    )
    session = _RecordingSession()

    await gmail_auth.exchange_code(
        session,
        _watch_settings(settings, ""),
        code="auth-code",
        business_id=BUSINESS_ID,
        connected_by_profile_id=PROFILE_ID,
    )

    assert not any(gmail_auth._GMAIL_WATCH_URL in c["url"] for c in http_calls)
    _, parameters = session.find("INSERT INTO amoeba.gmail_connections")
    assert parameters["watch_expiry"] is None
    assert session.ran("INSERT INTO amoeba.gmail_connections"), (
        "a missing topic must not stop the mailbox being connected"
    )


@pytest.mark.asyncio
async def test_renew_re_registers_a_watch_that_has_already_lapsed(settings, http_calls):
    """The state a mailbox is left in by any gap in this job running.

    Nothing else re-arms a lapsed watch, so the predicate has to reach back
    past `now()` as well as forward, and the registration has to actually
    happen for the row it finds.
    """
    connection_id = uuid4()
    session = _RecordingSession(
        responses=[
            ("SELECT id FROM amoeba.gmail_connections", [connection_id]),
            (
                "SELECT extensions.pgp_sym_decrypt(access_token_encrypted",
                [
                    {
                        "access_token": "at",
                        "token_expires_at": datetime.now(UTC) + timedelta(hours=1),
                        "refresh_token": "rt",
                    }
                ],
            ),
        ]
    )

    renewed, errors = await gmail_auth.renew_expiring_watches(session, settings)

    assert (renewed, errors) == (1, [])
    statement, _ = session.find("SELECT id FROM amoeba.gmail_connections")
    # `<= now() + 24h` is true for any expiry in the past, which is what makes a
    # lapsed watch recoverable rather than permanently dead.
    assert "pubsub_watch_expiry <= now() + interval '24 hours'" in statement
    assert any(gmail_auth._GMAIL_WATCH_URL in c["url"] for c in http_calls)
    _, parameters = session.find("SET pubsub_watch_expiry")
    assert parameters["expiry"] is not None


@pytest.mark.asyncio
async def test_renew_asks_google_for_nothing_when_push_is_not_configured(
    settings, http_calls, caplog
):
    """No topic means no watch is possible — once, in the log, not per mailbox.

    The alternative is one failed Google call per connection per run, every
    run, each logged as a renewal failure on a deployment where push was never
    going to work.
    """
    session = _RecordingSession()

    with caplog.at_level("WARNING", logger="amoeba_api.services.gmail_auth"):
        renewed, errors = await gmail_auth.renew_expiring_watches(
            session, _watch_settings(settings, "")
        )

    assert (renewed, errors) == (0, [])
    assert not session.ran("amoeba.gmail_connections"), (
        "no connection is looked at, let alone updated: the only read is the "
        "settings table being asked whether there is a topic"
    )
    assert not any(gmail_auth._GMAIL_WATCH_URL in c["url"] for c in http_calls)
    assert any("scan-all" in r.getMessage() for r in caplog.records), (
        "the log has to name the path that still works, or the operator is told "
        "only that something is switched off"
    )


@pytest.mark.asyncio
async def test_renew_arms_a_watch_for_a_connection_that_has_none(settings, http_calls):
    """How an already-connected mailbox ever gets a watch, now the topic is a setting.

    The topic is normally entered *after* the mailbox was connected — that is
    the whole point of making it configurable — so every existing connection
    has `pubsub_watch_expiry` NULL and nothing at Google. This job is the only
    thing that arms them; without it, switching push on would mean reconnecting
    every mailbox by hand, which is not a thing anyone would discover they had
    to do.
    """
    connection_id = uuid4()
    session = _RecordingSession(responses=_one_connection(connection_id))

    renewed, errors = await gmail_auth.renew_expiring_watches(session, settings)

    assert (renewed, errors) == (1, [])
    statement, _ = session.find("SELECT id FROM amoeba.gmail_connections")
    assert "pubsub_watch_expiry IS NULL" in statement
    assert "is_active = true" in statement, (
        "a disconnected mailbox has no grant to register with and must not be "
        "retried every day forever"
    )
    watch_calls = [c for c in http_calls if gmail_auth._GMAIL_WATCH_URL in c["url"]]
    assert len(watch_calls) == 1
    assert watch_calls[0]["json"]["topicName"] == settings.google_pubsub_topic
    _, parameters = session.find("SET pubsub_watch_expiry")
    assert parameters["expiry"] == STUB_WATCH_EXPIRY, (
        "the row has to carry the expiry Google just gave, or the next run "
        "cannot tell an armed watch from the one it replaced"
    )


@pytest.mark.asyncio
async def test_renew_renews_a_watch_that_is_about_to_expire(settings, http_calls):
    """The ordinary case, and the one that keeps push alive at all.

    A Gmail watch lasts seven days. Re-registering it without writing back the
    new expiry would leave the row claiming a watch that stops tomorrow, and
    the mailbox would go quiet with every screen still saying it was watched.
    """
    session = _RecordingSession(responses=_one_connection(uuid4()))

    renewed, errors = await gmail_auth.renew_expiring_watches(session, settings)

    assert (renewed, errors) == (1, [])
    statement, _ = session.find("SELECT id FROM amoeba.gmail_connections")
    assert "pubsub_watch_expiry <= now() + interval '24 hours'" in statement
    _, parameters = session.find("SET pubsub_watch_expiry")
    assert parameters["expiry"] == STUB_WATCH_EXPIRY


@pytest.mark.asyncio
async def test_renew_registers_against_a_topic_entered_in_the_app(settings, http_calls):
    """No environment variable anywhere: the topic comes out of the table."""
    session = _stored_topic(
        "projects/stored/topics/gmail", also=_one_connection(uuid4())
    )

    renewed, errors = await gmail_auth.renew_expiring_watches(
        session, _watch_settings(settings, "")
    )

    assert (renewed, errors) == (1, [])
    watch_calls = [c for c in http_calls if gmail_auth._GMAIL_WATCH_URL in c["url"]]
    assert [call["json"]["topicName"] for call in watch_calls] == [
        "projects/stored/topics/gmail"
    ]


@pytest.mark.asyncio
async def test_push_configured_reads_the_topic(settings):
    session = _RecordingSession()

    assert await gmail_auth.push_configured(session, settings) is True
    assert await gmail_auth.push_configured(session, _watch_settings(settings, "")) is False
    # Whitespace is how an unset variable arrives in a .env file.
    assert await gmail_auth.push_configured(session, _watch_settings(settings, "   ")) is False


@pytest.mark.asyncio
async def test_push_configured_reads_a_topic_entered_in_the_app(settings):
    """The reason this is a setting: it was never in the environment.

    `AMOEBA_GOOGLE_PUBSUB_TOPIC` has never been set on this deployment, so no
    watch could ever be registered and the inbox was only ever read when
    somebody pressed Scan. Entering the topic under Settings → Setup has to be
    enough on its own.
    """
    session = _stored_topic("projects/proj/topics/stored")
    nothing_in_the_environment = _watch_settings(settings, "")

    assert (
        await gmail_auth.push_topic(session, nothing_in_the_environment)
        == "projects/proj/topics/stored"
    )
    assert await gmail_auth.push_configured(session, nothing_in_the_environment) is True


@pytest.mark.asyncio
async def test_an_environment_topic_wins_over_a_stored_one(settings):
    """A deployment configured the old way cannot be reconfigured from a browser."""
    session = _stored_topic("projects/proj/topics/stored")

    assert await gmail_auth.push_topic(session, settings) == "projects/proj/topics/t"
    assert not session.ran(_SETTINGS_SELECT), (
        "the environment answers by itself; the table is not even consulted"
    )


# ── Refresh-failure triage ────────────────────────────────────────────────────


def _expiring_connection():
    """A `_RecordingSession` whose one connection is due for a refresh."""
    return _RecordingSession(
        responses=[
            (
                "SELECT extensions.pgp_sym_decrypt(access_token_encrypted",
                [
                    {
                        "access_token": "at-stale",
                        "token_expires_at": datetime.now(UTC) - timedelta(minutes=1),
                        "refresh_token": "rt",
                    }
                ],
            )
        ]
    )


@pytest.mark.asyncio
async def test_a_revoked_grant_marks_the_connection_needs_reauth(settings, http_calls):
    """Google saying the grant is gone is the one case that must disconnect."""
    connection_id = uuid4()
    _set_route(
        http_calls, gmail_auth._TOKEN_URL, _StubResponse(400, {"error": "invalid_grant"})
    )
    session = _expiring_connection()

    with pytest.raises(ApplicationError) as caught:
        await gmail_auth.get_valid_access_token(
            session, settings, connection_id=connection_id
        )

    assert caught.value.problem_type == "gmail-token-refresh-failed"
    statement, parameters = session.find("UPDATE amoeba.gmail_connections")
    assert "status = 'needs_reauth'" in statement
    assert "needs_reauth_at = now()" in statement
    assert parameters["id"] == connection_id


@pytest.mark.asyncio
async def test_a_transient_failure_leaves_the_connection_active(
    settings, http_calls, caplog
):
    """Google having a bad minute must not cost the user a trip through OAuth.

    Every non-200 used to run the `needs_reauth` UPDATE, so a single 503 --
    or a rate limit, or a blip behind Google's load balancer -- permanently
    killed a healthy connection. The assertion that matters is the absence of
    any write at all: the row must still read `active` afterwards.
    """
    connection_id = uuid4()
    _set_route(http_calls, gmail_auth._TOKEN_URL, _StubResponse(503, {}))
    session = _expiring_connection()

    with caplog.at_level("WARNING", logger="amoeba_api.services.gmail_auth"):
        with pytest.raises(ApplicationError) as caught:
            await gmail_auth.get_valid_access_token(
                session, settings, connection_id=connection_id
            )

    assert caught.value.status_code == 502
    assert caught.value.problem_type == "gmail-token-refresh-unavailable"
    assert not session.ran("UPDATE"), (
        f"a transient failure must not write to the connection; saw {session.sql}"
    )
    assert not session.ran("needs_reauth")
    assert [statement for statement, _ in session.statements if "SELECT" in statement]
    assert any("transiently" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_a_non_json_error_body_is_treated_as_transient(settings, http_calls):
    """Google's 5xx pages are HTML; `resp.json()` raising must not disconnect."""

    class _HtmlResponse(_StubResponse):
        def json(self) -> dict:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    connection_id = uuid4()
    _set_route(http_calls, gmail_auth._TOKEN_URL, _HtmlResponse(502, {}))
    session = _expiring_connection()

    with pytest.raises(ApplicationError) as caught:
        await gmail_auth.get_valid_access_token(
            session, settings, connection_id=connection_id
        )

    assert caught.value.problem_type == "gmail-token-refresh-unavailable"
    assert not session.ran("UPDATE")


# ── Token expiry helper ───────────────────────────────────────────────────────


def test_token_is_expiring_when_within_five_minutes():
    soon = datetime.now(UTC) + timedelta(minutes=3)
    assert _token_is_expiring(soon) is True


def test_token_is_not_expiring_when_far_in_future():
    later = datetime.now(UTC) + timedelta(hours=1)
    assert _token_is_expiring(later) is False


def test_token_is_expiring_when_already_expired():
    past = datetime.now(UTC) - timedelta(minutes=1)
    assert _token_is_expiring(past) is True


# ── Database-backed state lifecycle ───────────────────────────────────────────


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@pytest.fixture()
def oauth_database(request):
    """The shared `clean_database` harness, skipped instead of errored."""
    try:
        return request.getfixturevalue("clean_database")
    except Exception as error:  # noqa: BLE001 - any harness failure is a skip
        pytest.skip(f"Postgres harness unavailable: {type(error).__name__}: {error}")


@pytest.fixture()
def oauth_engine(oauth_database):
    connection = oauth_database
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.user_profiles (id, display_name, status)
                VALUES (%s, 'Connector Owner', 'active')
                """,
                (PROFILE_ID,),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status, base_currency
                ) VALUES (%s, 'State Co', 'State Co', 'state-co', 'active', 'USD')
                """,
                (BUSINESS_ID,),
            )

    engine = create_async_engine(_async_database_url(connection), poolclass=NullPool)
    try:
        yield engine
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _run(coroutine):
    import asyncio

    return asyncio.run(coroutine)


def _mint(engine, settings, *, age_minutes: int = 0) -> str:
    async def _work() -> str:
        async with AsyncSession(engine) as session:
            url = await build_oauth_url(
                session, settings, business_id=BUSINESS_ID, profile_id=PROFILE_ID
            )
            if age_minutes:
                await session.execute(
                    text(
                        """
                        UPDATE amoeba.oauth_states
                        SET created_at = now() - make_interval(mins => :age)
                        """
                    ),
                    {"age": age_minutes},
                )
            await session.commit()
        return url.split("state=")[1]

    return _run(_work())


def _consume(engine, nonce: str) -> tuple[UUID, UUID]:
    async def _work():
        async with AsyncSession(engine) as session:
            result = await consume_oauth_state(session, state=nonce)
            await session.commit()
            return result

    return _run(_work())


def test_callback_state_resolves_the_business_and_profile(oauth_engine, settings):
    nonce = _mint(oauth_engine, settings)

    business_id, profile_id = _consume(oauth_engine, nonce)

    assert business_id == BUSINESS_ID
    assert profile_id == PROFILE_ID


def test_callback_rejects_unknown_state(oauth_engine, settings):
    with pytest.raises(ApplicationError) as caught:
        _consume(oauth_engine, "a-nonce-nobody-minted")

    assert caught.value.status_code == 400
    assert caught.value.problem_type == "invalid-oauth-state"


def test_callback_rejects_reused_state(oauth_engine, settings):
    nonce = _mint(oauth_engine, settings)
    _consume(oauth_engine, nonce)

    with pytest.raises(ApplicationError) as caught:
        _consume(oauth_engine, nonce)

    assert caught.value.status_code == 400


def test_callback_rejects_expired_state(oauth_engine, settings):
    nonce = _mint(
        oauth_engine, settings, age_minutes=gmail_auth.OAUTH_STATE_TTL_MINUTES + 1
    )

    with pytest.raises(ApplicationError) as caught:
        _consume(oauth_engine, nonce)

    assert caught.value.status_code == 400


# ── The callback endpoint ─────────────────────────────────────────────────────


CALLBACK = "/v1/connectors/gmail/oauth/callback"


@pytest.fixture()
def callback_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, list[dict]]]:
    from fastapi.testclient import TestClient

    from amoeba_api.core.config import Environment
    from amoeba_api.db.dependencies import get_session
    from amoeba_api.main import create_app

    exchanges: list[dict] = []

    async def fake_consume_oauth_state(session, *, state):
        if state != "a-valid-nonce":
            raise ApplicationError(
                status_code=400,
                problem_type="invalid-oauth-state",
                title="Invalid OAuth state",
                detail="unknown",
            )
        return BUSINESS_ID, PROFILE_ID

    async def fake_exchange_code(session, settings, **kwargs):
        exchanges.append(kwargs)

    monkeypatch.setattr(gmail_auth, "consume_oauth_state", fake_consume_oauth_state)
    monkeypatch.setattr(gmail_auth, "exchange_code", fake_exchange_code)

    app = create_app(
        Settings(
            environment=Environment.TEST,
            database_url="postgresql+asyncpg://unused",
            openapi_enabled=True,
        )
    )

    async def provide_session():
        yield _RecordingSession()

    app.dependency_overrides[get_session] = provide_session
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, exchanges


def test_callback_records_connecting_profile(callback_client):
    """`connected_by_profile_id` was hard-coded to None, so no connect was attributable."""
    client, exchanges = callback_client

    response = client.get(CALLBACK, params={"code": "auth-code", "state": "a-valid-nonce"})

    assert response.status_code == 200
    assert response.json() == {"status": "connected"}
    assert exchanges == [
        {
            "code": "auth-code",
            "business_id": BUSINESS_ID,
            "connected_by_profile_id": PROFILE_ID,
        }
    ]


def test_callback_never_exchanges_a_code_for_an_unredeemable_state(callback_client):
    client, exchanges = callback_client

    response = client.get(
        CALLBACK, params={"code": "auth-code", "state": str(BUSINESS_ID)}
    )

    assert response.status_code == 400
    assert exchanges == [], "a business UUID must no longer work as a state"


def test_callback_does_not_redirect_the_browser(callback_client):
    """A 302 back to the frontend was how the authorization code reached
    browser history and the `Referer` header in the first place."""
    client, _ = callback_client

    response = client.get(
        CALLBACK,
        params={"code": "auth-code", "state": "a-valid-nonce"},
        follow_redirects=False,
    )

    assert response.status_code == 200
    assert "location" not in {key.lower() for key in response.headers}


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"code": "auth-code"}, id="no-state"),
        pytest.param({"state": "a-valid-nonce"}, id="no-code"),
        pytest.param({"code": "auth-code", "state": "x" * 200}, id="oversized-state"),
        pytest.param({"code": "c" * 4096, "state": "a-valid-nonce"}, id="oversized-code"),
    ],
)
def test_callback_rejects_missing_or_oversized_parameters(callback_client, params):
    client, exchanges = callback_client

    response = client.get(CALLBACK, params=params)

    assert response.status_code == 422
    assert exchanges == []


# ── The guard query, against a real database ──────────────────────────────────
#
# Every other test in this file drives a fake session that returns canned rows,
# so the SQL in this module is never executed. That is how
# `SELECT refresh_token FROM amoeba.gmail_connections` survived the move to
# encrypted columns: the column had been gone for weeks, the tests all passed,
# and connecting Gmail failed with a 500 for every business — right after Google
# had already approved the grant, so it looked like Google's fault.

import pytest as _pytest
from sqlalchemy import URL as _URL, text as _text
from sqlalchemy.ext.asyncio import (
    AsyncSession as _AsyncSession,
    create_async_engine as _create_async_engine,
)
from sqlalchemy.pool import NullPool as _NullPool

from amoeba_api.services import secrets as _token_secrets

_GMAIL_BUSINESS = UUID("10000000-0000-0000-0000-000000000001")


def _async_url_for(connection):
    parameters = connection.get_dsn_parameters()
    return _URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@_pytest.fixture()
async def real_session(clean_database):
    with clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
            (_GMAIL_BUSINESS, "Gmail Test Co LLC", "Gmail Test Co", "gmail-test-co"),
        )
    clean_database.commit()
    engine = _create_async_engine(_async_url_for(clean_database), poolclass=_NullPool)
    async with _AsyncSession(engine) as session:
        yield session
    await engine.dispose()


@_pytest.mark.anyio
async def test_the_existing_refresh_token_guard_runs_against_the_real_schema(
    real_session, settings
) -> None:
    """The exact query `exchange_code` runs before it will accept a connection.

    It reads a column, so it can only be verified against a real table. Asserting
    it here means a future column rename breaks a test instead of breaking the
    OAuth callback in production.
    """
    result = await real_session.execute(
        _text(
            f"""
            SELECT {_token_secrets.decrypt_token_sql("refresh_token_encrypted")}
            FROM amoeba.gmail_connections
            WHERE business_id = :business_id
            """
        ),
        {
            "business_id": _GMAIL_BUSINESS,
            **_token_secrets.token_key_params(settings),
        },
    )
    # No connection yet, so no row — the point is that the statement executes.
    assert result.scalar_one_or_none() is None


@_pytest.mark.anyio
async def test_a_stored_refresh_token_reads_back_through_the_guard(
    real_session, settings
) -> None:
    """And it must return the token, not just run.

    A guard that always reads NULL would refuse every re-consent with "Google did
    not return a refresh token" while a perfectly good one sat in the row.
    """
    params = {
        "business_id": _GMAIL_BUSINESS,
        "address": "hello@example.com",
        "refresh_token": "1//0gRefreshTokenValue",
        **_token_secrets.token_key_params(settings),
    }
    await real_session.execute(
        _text(f"""
            INSERT INTO amoeba.gmail_connections
                (business_id, gmail_address, refresh_token_encrypted, status)
            VALUES (:business_id, :address,
                    {_token_secrets.encrypt_token_sql("refresh_token")}, 'active')
        """),
        params,
    )

    stored = (
        await real_session.execute(
            _text(f"""
                SELECT {_token_secrets.decrypt_token_sql("refresh_token_encrypted")}
                FROM amoeba.gmail_connections WHERE business_id = :business_id
            """),
            {"business_id": _GMAIL_BUSINESS, **_token_secrets.token_key_params(settings)},
        )
    ).scalar_one()

    assert stored == "1//0gRefreshTokenValue"
