"""Telling a deployment what it needs, from inside the app.

The incident: production had never been given `AMOEBA_GOOGLE_CLIENT_ID`, so
"Connect Gmail" sent an empty `client_id` to Google and Google answered "Access
blocked: Authorization Error — Missing required parameter: client_id". Nothing
in Amoeba said what was wrong, and nothing offered a way to fix it.

So the properties worth pinning here are not that a PUT stores a string. They
are that an environment variable still wins, that a stored value never comes
back out of any response or into the audit trail, that only someone holding
`deployment.configure` can write one, and that a value which is still missing is
*named*, before anything empty reaches Google.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from psycopg2 import errors as pg_errors
from fastapi.testclient import TestClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.main import create_app
from amoeba_api.services import deployment_settings, gmail_auth

BUSINESS = UUID("10000000-0000-0000-0000-0000000000d1")
ADMIN = UUID("40000000-0000-0000-0000-0000000000d2")
MEMBER = UUID("40000000-0000-0000-0000-0000000000d3")
STRANGER = UUID("40000000-0000-0000-0000-0000000000d4")

TOKEN_KEY = "test-token-encryption-key-0123456789abcdef"

#: Shaped like the real thing, because the hint is derived from the tail of it.
CLIENT_ID = "1234567890-abcdefghijklmnopqrst.apps.googleusercontent.com"
#: Never appears in a response, a problem detail or an audit row.
SECRET = "sk-ant-api03-this-is-not-a-real-key-0000"


def _principal(profile_id: UUID) -> Principal:
    return Principal(
        profile_id=profile_id, auth_user_id=profile_id, email=None, display_name="Test"
    )


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _settings(**overrides) -> Settings:
    """The deployment's environment. Nothing from this feature is set by default.

    `token_encryption_key` is, because it is the one setting that cannot be
    entered in the app — without it there is nothing to encrypt a stored value
    with, which is a case of its own further down.
    """
    values = {
        "environment": Environment.TEST,
        "database_url": "postgresql+asyncpg://unused",
        "token_encryption_key": TOKEN_KEY,
        "openapi_enabled": True,
    }
    values.update(overrides)
    return Settings(**values)


def _seed(connection) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                "VALUES ('deployment.configure','business','high'), "
                "       ('agents.configure','agents','high') "
                "ON CONFLICT (permission_key) DO NOTHING"
            )
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                "VALUES (%s,'Setup Co LLC','Setup Co','setup-co')",
                (BUSINESS,),
            )
            owner_role, viewer_role = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high'), (%s,%s,'viewer','Viewer','low')",
                (owner_role, BUSINESS, viewer_role, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                "SELECT %s, %s, id FROM amoeba.permissions "
                "WHERE permission_key = 'deployment.configure'",
                (BUSINESS, owner_role),
            )
            for profile_id, role_id in ((ADMIN, owner_role), (MEMBER, viewer_role)):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                    "VALUES (%s,%s,'Person','active')",
                    (profile_id, profile_id),
                )
                membership_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                    "VALUES (%s,%s,%s,'active')",
                    (membership_id, BUSINESS, profile_id),
                )
                cursor.execute(
                    "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                    "VALUES (%s,%s,%s)",
                    (BUSINESS, membership_id, role_id),
                )
            # A profile with no membership anywhere: Setup is deployment-wide but
            # not public.
            cursor.execute(
                "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                "VALUES (%s,%s,'Stranger','active')",
                (STRANGER, STRANGER),
            )


class _Caller:
    profile_id = ADMIN


@pytest.fixture(autouse=True)
def _forget_cached_settings() -> Iterator[None]:
    """The process cache outlives a test by 30 seconds; no test may inherit it."""
    deployment_settings.invalidate()
    yield
    deployment_settings.invalidate()


@pytest.fixture()
def engine(clean_database):
    _seed(clean_database)
    made = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        yield made
    finally:
        asyncio.run(made.dispose())


@pytest.fixture()
def clients(engine):
    """Build a client over a deployment whose environment you choose."""

    def build(**overrides) -> TestClient:
        app = create_app(_settings(**overrides))
        app.dependency_overrides[get_principal] = lambda: _principal(_Caller.profile_id)

        async def provide_session() -> AsyncIterator[AsyncSession]:
            async with AsyncSession(engine) as session:
                try:
                    yield session
                except Exception:
                    await session.rollback()
                    raise

        app.dependency_overrides[get_session] = provide_session
        return TestClient(app, raise_server_exceptions=False)

    _Caller.profile_id = ADMIN
    yield build


@pytest.fixture()
def client(clients) -> Iterator[TestClient]:
    with clients() as made:
        yield made


def _rows(document: dict) -> dict[str, dict]:
    """The settings of a `GET /v1/setup` body, by key."""
    return {row["key"]: row for row in document["data"]}


def _row(response) -> dict:
    """The single setting a write returns."""
    return response.json()["data"]


def _store(connection, key: str, value: str) -> None:
    """Put a value in the table without going through the API."""
    connection.rollback()
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.deployment_settings (key, value_encrypted) "
                "VALUES (%s, extensions.pgp_sym_encrypt(%s, %s, 'cipher-algo=aes256')) "
                "ON CONFLICT (key) DO UPDATE SET value_encrypted = EXCLUDED.value_encrypted",
                (key, value, TOKEN_KEY),
            )


def _column(connection, key: str, column: str):
    connection.rollback()
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {column} FROM amoeba.deployment_settings WHERE key = %s", (key,)
        )
        row = cursor.fetchone()
    return row[0] if row else None


def _audit(connection) -> list[tuple[str, str]]:
    """Every audit event, as `(action_key, the whole row rendered as text)`."""
    connection.rollback()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT action_key, event::text FROM amoeba.audit_events AS event "
            "ORDER BY append_sequence"
        )
        return list(cursor.fetchall())


# ── What the screen is told ───────────────────────────────────────────────────


def test_an_unconfigured_deployment_says_so_setting_by_setting(client) -> None:
    """The silence this feature exists to break, turned into an answer each."""
    response = client.get("/v1/setup")

    assert response.status_code == 200, response.text
    document = response.json()
    rows = _rows(document)
    assert list(rows) == [
        "google_client_id",
        "google_client_secret",
        "anthropic_api_key",
        "frontend_url",
        "token_encryption_key",
        "in_app_scheduler",
        "google_pubsub_topic",
        "google_pubsub_audience",
        "google_scheduler_token",
    ]
    # Every credential row is a value to be typed in; the one switch is not,
    # and says so, because a screen that offered a text field for on and off
    # would be asking somebody to guess the spelling.
    assert [row["kind"] for key, row in rows.items() if key != "in_app_scheduler"] == [
        "text"
    ] * (len(rows) - 1)
    assert rows["in_app_scheduler"]["kind"] == "boolean"
    assert rows["in_app_scheduler"]["hint"] == "off"
    assert rows["in_app_scheduler"]["editable"] is True
    assert rows["in_app_scheduler"]["secret"] is False
    assert rows["google_client_id"]["source"] == "unset"
    assert rows["google_client_id"]["configured"] is False
    assert rows["google_client_id"]["env_var"] == "AMOEBA_GOOGLE_CLIENT_ID"
    assert rows["google_client_id"]["required_for"]
    assert rows["google_client_id"]["editable"] is True
    assert rows["anthropic_api_key"]["source"] == "unset"
    # The one setting this deployment does have, and it can only come that way.
    assert rows["token_encryption_key"]["source"] == "environment"
    assert rows["token_encryption_key"]["configured"] is True
    assert rows["token_encryption_key"]["editable"] is False
    assert rows["token_encryption_key"]["hint"] is None
    assert rows["google_scheduler_token"]["editable"] is False
    assert rows["google_client_secret"]["secret"] is True
    assert rows["google_client_id"]["secret"] is False
    # Nobody chose a public URL, so the built-in default is in force — and the
    # screen still needs it, because the callback URL to register in Google
    # follows from it.
    assert rows["frontend_url"]["source"] == "unset"
    assert rows["frontend_url"]["configured"] is False
    assert rows["frontend_url"]["hint"] == "http://localhost:3000"


def test_no_response_ever_carries_a_value(client, clean_database) -> None:
    """Including for the settings that are not secret: nothing stored comes back."""
    _store(clean_database, "google_client_secret", SECRET)
    _store(clean_database, "google_client_id", CLIENT_ID)

    body = client.get("/v1/setup").text

    assert SECRET not in body
    assert CLIENT_ID not in body
    rows = _rows(client.get("/v1/setup").json())
    assert rows["google_client_secret"]["hint"] is None
    assert rows["google_client_secret"]["configured"] is True
    # The client ID is not secret — it travels in every consent URL — but only
    # its tail is shown, because a stored value is never returned.
    assert rows["google_client_id"]["hint"] == f"…{CLIENT_ID[-6:]}"


# ── Precedence ────────────────────────────────────────────────────────────────


def test_the_environment_wins_over_a_stored_value(clients, clean_database) -> None:
    """Otherwise a deployment could be reconfigured out from under its operator."""
    _store(clean_database, "google_client_id", CLIENT_ID)

    with clients(google_client_id="from-the-environment") as client:
        rows = _rows(client.get("/v1/setup").json())

    assert rows["google_client_id"]["source"] == "environment"
    assert rows["google_client_id"]["hint"] == "…onment"


def test_a_real_environment_variable_is_what_counts(monkeypatch) -> None:
    """The precedence test above models the environment; this pins the mechanism.

    `frontend_url` defaults to `http://localhost:3000`, and a default is not a
    configuration decision — if it counted as one, no stored value could ever be
    reached.
    """
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    assert "frontend_url" not in Settings().model_fields_set

    monkeypatch.setenv("AMOEBA_FRONTEND_URL", "https://books.example.com")
    assert "frontend_url" in Settings().model_fields_set


def test_a_stored_value_is_used_when_the_environment_has_none(client) -> None:
    written = client.put("/v1/setup/google_client_id", json={"value": CLIENT_ID})

    assert written.status_code == 200, written.text
    assert _row(written)["source"] == "database"
    assert _rows(client.get("/v1/setup").json())["google_client_id"]["source"] == "database"


def test_the_public_url_is_stored_as_the_callback_will_be_built_from_it(client) -> None:
    """Stored without the trailing slash it was typed with.

    The Gmail callback is `<public app URL>/api/gmail/callback` and Google
    matches redirect URIs exactly, so the slash cannot be left to chance. The
    URL is not a secret, so the hint is the whole of it — which is what lets the
    screen show the callback to register.
    """
    response = client.put(
        "/v1/setup/frontend_url", json={"value": "https://books.example.com/"}
    )

    assert response.status_code == 200, response.text
    assert _row(response)["hint"] == "https://books.example.com"
    assert _rows(client.get("/v1/setup").json())["frontend_url"]["hint"] == (
        "https://books.example.com"
    )


def test_storing_a_value_twice_replaces_it(client, clean_database) -> None:
    client.put("/v1/setup/google_client_id", json={"value": "first-client-id"})
    client.put("/v1/setup/google_client_id", json={"value": CLIENT_ID})

    assert _column(clean_database, "google_client_id", "version") == 2
    assert _rows(client.get("/v1/setup").json())["google_client_id"]["hint"] == (
        f"…{CLIENT_ID[-6:]}"
    )


def test_deleting_a_stored_value_leaves_it_unset(client) -> None:
    client.put("/v1/setup/anthropic_api_key", json={"value": SECRET})

    response = client.delete("/v1/setup/anthropic_api_key")

    assert response.status_code == 200, response.text
    assert _row(response)["source"] == "unset"
    assert _row(response)["configured"] is False


def test_deleting_a_stored_value_falls_back_to_the_environment(
    clients, clean_database
) -> None:
    _store(clean_database, "google_client_id", CLIENT_ID)

    with clients(google_client_id="from-the-environment") as client:
        response = client.delete("/v1/setup/google_client_id")

    assert response.status_code == 200, response.text
    assert _row(response)["source"] == "environment"
    assert _column(clean_database, "google_client_id", "key") is None


# ── At rest, and in the trail ─────────────────────────────────────────────────


def test_the_value_is_not_readable_in_the_column(client, clean_database) -> None:
    """A database dump on its own must not be a working Anthropic key."""
    assert client.put("/v1/setup/anthropic_api_key", json={"value": SECRET}).status_code == 200

    stored = bytes(_column(clean_database, "anthropic_api_key", "value_encrypted"))

    assert SECRET.encode() not in stored
    assert b"sk-ant" not in stored


def test_the_secret_is_not_in_the_audit_trail(client, clean_database) -> None:
    """A trail records that a credential changed, never a copy of it.

    The audit table is built to be exported. A trail holding every secret ever
    entered would be the softest place in Amoeba to steal them from.
    """
    client.put("/v1/setup/anthropic_api_key", json={"value": SECRET})

    events = _audit(clean_database)

    assert [action for action, _ in events] == ["deployment_setting.updated"]
    assert all(SECRET not in row for _, row in events)
    assert "anthropic_api_key" in events[0][1]


def test_clearing_a_value_is_audited_too(client, clean_database) -> None:
    client.put("/v1/setup/anthropic_api_key", json={"value": SECRET})
    client.delete("/v1/setup/anthropic_api_key")

    events = _audit(clean_database)

    assert [action for action, _ in events] == [
        "deployment_setting.updated",
        "deployment_setting.cleared",
    ]
    assert all(SECRET not in row for _, row in events)


# ── Who may write ─────────────────────────────────────────────────────────────


def test_writing_takes_the_permission(client, clean_database) -> None:
    _Caller.profile_id = MEMBER

    response = client.put("/v1/setup/anthropic_api_key", json={"value": SECRET})

    assert response.status_code == 403, response.text
    assert response.json()["type"].endswith("/permission-denied")
    assert _column(clean_database, "anthropic_api_key", "key") is None


def test_deleting_takes_the_permission(client, clean_database) -> None:
    _store(clean_database, "anthropic_api_key", SECRET)
    _Caller.profile_id = MEMBER

    response = client.delete("/v1/setup/anthropic_api_key")

    assert response.status_code == 403, response.text
    assert _column(clean_database, "anthropic_api_key", "key") == "anthropic_api_key"


def test_reading_takes_a_membership(client) -> None:
    """Deployment-wide is not the same as public."""
    _Caller.profile_id = STRANGER

    response = client.get("/v1/setup")

    assert response.status_code == 404, response.text
    assert response.json()["type"].endswith("/business-not-found")


def test_a_member_may_read_what_is_missing(client) -> None:
    """Seeing that a key is absent is how anyone knows to ask for it."""
    _Caller.profile_id = MEMBER

    response = client.get("/v1/setup")

    assert response.status_code == 200, response.text
    assert _rows(response.json())["anthropic_api_key"]["source"] == "unset"


# ── What may be written ───────────────────────────────────────────────────────


@pytest.mark.parametrize("value", ["", "   ", "\n"])
def test_a_blank_value_is_refused(client, value: str) -> None:
    """Blank is not "unset" — deleting is how something stops being stored."""
    response = client.put("/v1/setup/google_client_id", json={"value": value})

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("/deployment-setting-invalid")
    assert "delete" in response.json()["detail"]


@pytest.mark.parametrize(
    "value",
    [
        "books.example.com",
        "ftp://books.example.com",
        "https://",
        "https://books.example.com/amoeba",
        "https://books.example.com/?next=1",
        "https://books.example.com#top",
    ],
)
def test_a_public_url_that_is_not_one_is_refused(client, value: str) -> None:
    """The Gmail callback is built from this, and Google matches it exactly."""
    response = client.put("/v1/setup/frontend_url", json={"value": value})

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("/deployment-setting-invalid")


def test_a_rejected_value_is_never_echoed_back(client) -> None:
    """The value that failed validation is the one most likely to be a secret
    pasted into the wrong field, and a problem detail is logged and displayed."""
    response = client.put(
        "/v1/setup/frontend_url", json={"value": f"https://books.example.com/{SECRET}"}
    )

    assert response.status_code == 422, response.text
    assert SECRET not in response.text


def test_a_value_longer_than_any_real_one_is_refused(client) -> None:
    response = client.put(
        "/v1/setup/anthropic_api_key",
        json={"value": "k" * (deployment_settings.MAX_VALUE_LENGTH + 1)},
    )

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("/deployment-setting-invalid")


@pytest.mark.parametrize("key", ["token_encryption_key", "google_scheduler_token"])
def test_the_environment_only_settings_cannot_be_stored(client, key: str) -> None:
    """One encrypts this table; the other is checked before any database read."""
    response = client.put(f"/v1/setup/{key}", json={"value": "x" * 40})

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("/deployment-setting-not-editable")
    assert "environment" in response.json()["detail"]


@pytest.mark.parametrize("key", ["token_encryption_key", "google_scheduler_token"])
def test_the_database_refuses_the_environment_only_settings_too(
    clean_database, key: str
) -> None:
    """Enforced, not merely agreed: the application is not the only guard."""
    clean_database.rollback()
    with pytest.raises(pg_errors.CheckViolation):
        with clean_database.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.deployment_settings (key, value_encrypted) "
                "VALUES (%s, extensions.pgp_sym_encrypt('x', %s))",
                (key, TOKEN_KEY),
            )
    clean_database.rollback()


def test_an_unknown_setting_is_a_404(client) -> None:
    response = client.put("/v1/setup/database_url", json={"value": "postgres://x"})

    assert response.status_code == 404, response.text
    assert response.json()["type"].endswith("/deployment-setting-unknown")


# ── The cache ─────────────────────────────────────────────────────────────────


def test_a_write_invalidates_the_cache_a_direct_insert_does_not(
    client, engine, clean_database
) -> None:
    """Both halves of the 30-second cache, in one test.

    A hot path — every classified email, every agent run — must not query per
    call, so a value is remembered. That is only safe because the write path
    forgets it, and this asserts both: an insert behind the API's back stays
    invisible until the TTL, and a PUT is visible immediately.
    """
    settings = _settings()

    async def read() -> str:
        async with AsyncSession(engine) as session:
            return await deployment_settings.effective(
                session, "google_client_id", settings=settings
            )

    assert asyncio.run(read()) == ""

    _store(clean_database, "google_client_id", "written-behind-the-api")
    assert asyncio.run(read()) == "", "the cached miss is what makes this cheap"

    assert client.put("/v1/setup/google_client_id", json={"value": CLIENT_ID}).status_code == 200
    assert asyncio.run(read()) == CLIENT_ID


# ── Under the role a request actually runs as ─────────────────────────────────


def test_storing_and_reading_work_as_amoeba_app(engine) -> None:
    """The bug this shape of test exists to catch, kept caught.

    `0049` had to grant amoeba_app USAGE on `extensions`, where pgcrypto lives;
    a test that connects as the owner passes while a real request fails. This
    one runs under the role and the RLS policy a request really has.
    """
    settings = _settings()

    async def work() -> tuple[str, str]:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("SELECT set_config('app.business_id', :b, true)"),
                {"b": str(BUSINESS)},
            )
            await session.execute(text("SET LOCAL ROLE amoeba_app"))
            # `SET LOCAL` outside a transaction is a silent no-op, and a test
            # that quietly ran as the owner would prove nothing.
            current = (await session.execute(text("SELECT current_user"))).scalar_one()
            await deployment_settings.put(
                session,
                "anthropic_api_key",
                SECRET,
                _principal(ADMIN),
                business_id=BUSINESS,
                request_id="req_role_test",
                settings=settings,
            )
            deployment_settings.invalidate()
            value = await deployment_settings.effective(
                session, "anthropic_api_key", settings=settings
            )
            await session.commit()
            return current, value

    current_user, value = asyncio.run(work())

    assert current_user == "amoeba_app"
    assert value == SECRET


def test_the_worker_may_read_but_not_write(engine, clean_database) -> None:
    """A background job needs the key; it has no business changing it."""
    _store(clean_database, "anthropic_api_key", SECRET)
    settings = _settings()

    async def read() -> tuple[str, str]:
        async with AsyncSession(engine) as session:
            await session.execute(text("RESET app.business_id"))
            await session.execute(text("SET LOCAL ROLE amoeba_worker"))
            current = (await session.execute(text("SELECT current_user"))).scalar_one()
            value = await deployment_settings.effective(
                session, "anthropic_api_key", settings=settings
            )
            return current, value

    current_user, value = asyncio.run(read())
    assert current_user == "amoeba_worker"
    assert value == SECRET

    clean_database.rollback()
    with pytest.raises(pg_errors.InsufficientPrivilege):
        with clean_database.cursor() as cursor:
            cursor.execute("SET LOCAL ROLE amoeba_worker")
            # A literal bytea, not pgcrypto: the only privilege this statement
            # can lack is INSERT on the table itself.
            cursor.execute(
                "INSERT INTO amoeba.deployment_settings (key, value_encrypted) "
                "VALUES ('frontend_url', '\\x00'::bytea)"
            )
    clean_database.rollback()


# ── The incident ──────────────────────────────────────────────────────────────


def test_a_missing_google_client_is_named_and_nothing_reaches_google(engine) -> None:
    """What used to happen: `client_id=` went to Google empty, Google refused.

    Its error named a parameter, not a deployment, and no state was left behind
    to explain it. Now the refusal happens here, says which setting is missing
    and where to put it, and no nonce is minted for a flow that cannot work.
    """
    settings = _settings()

    async def attempt() -> tuple[ApplicationError, int]:
        async with AsyncSession(engine) as session:
            with pytest.raises(ApplicationError) as caught:
                await gmail_auth.build_oauth_url(
                    session, settings, business_id=BUSINESS, profile_id=ADMIN
                )
            minted = (
                await session.execute(text("SELECT count(*) FROM amoeba.oauth_states"))
            ).scalar_one()
            return caught.value, minted

    error, minted = asyncio.run(attempt())

    assert error.status_code == 503
    assert error.problem_type == "google-oauth-not-configured"
    assert "AMOEBA_GOOGLE_CLIENT_ID" in error.detail
    assert "Setup" in error.detail
    assert minted == 0


def test_a_client_entered_in_the_app_makes_the_consent_url_work(client, engine) -> None:
    """The fix, end to end: no environment variable anywhere in this test."""
    assert client.put("/v1/setup/google_client_id", json={"value": CLIENT_ID}).status_code == 200
    assert client.put(
        "/v1/setup/google_client_secret", json={"value": "google-oauth-secret"}
    ).status_code == 200
    assert client.put(
        "/v1/setup/frontend_url", json={"value": "https://books.example.com"}
    ).status_code == 200

    settings = _settings()

    async def consent_url() -> str:
        async with AsyncSession(engine) as session:
            url = await gmail_auth.build_oauth_url(
                session, settings, business_id=BUSINESS, profile_id=ADMIN
            )
            await session.commit()
            return url

    url = asyncio.run(consent_url())

    assert f"client_id={CLIENT_ID}" in url
    assert "redirect_uri=https%3A%2F%2Fbooks.example.com%2Fapi%2Fgmail%2Fcallback" in url


def test_a_missing_value_is_named_wherever_it_is_fatal() -> None:
    """Every fatal read site raises through here, so the answer names the setting."""
    error = deployment_settings.not_configured(
        "anthropic_api_key",
        problem_type="agents-not-configured",
        title="Agents are not configured",
    )

    assert error.status_code == 503
    assert "Anthropic API key" in error.detail
    assert "AMOEBA_ANTHROPIC_API_KEY" in error.detail
    assert "Setup" in error.detail


def test_a_value_cannot_be_stored_with_no_encryption_key(clients) -> None:
    """Refusing beats writing a credential in the clear."""
    with clients(token_encryption_key="") as client:
        response = client.put("/v1/setup/anthropic_api_key", json={"value": SECRET})

    assert response.status_code == 503, response.text
    assert response.json()["type"].endswith("/deployment-settings-unavailable")
    assert "AMOEBA_TOKEN_ENCRYPTION_KEY" in response.json()["detail"]
    assert SECRET not in response.text


# ── Gmail push ────────────────────────────────────────────────────────────────
#
# The second half of the same incident. `AMOEBA_GOOGLE_PUBSUB_TOPIC` was never
# set, so registering a watch always failed, `pubsub_watch_expiry` was always
# NULL, and the only thing that ever read the inbox was a person pressing Scan
# — which is how it went forty days unread. Making the topic and the audience
# settings means push can be switched on without a redeploy, which is the
# difference between "we will do that next deploy" and "it is on".

PUBSUB_TOPIC = "projects/amoeba/topics/gmail-inbound"
PUBSUB_AUDIENCE = "https://api.amoeba.example.com/v1/connectors/gmail/webhook"
WEBHOOK = "/v1/connectors/gmail/webhook"

#: A push body is irrelevant to every assertion here: all of these are refused
#: before the body is read.
PUSH_BODY: dict = {"message": {"data": ""}}


def test_a_pubsub_topic_entered_in_the_app_switches_push_on(client, engine) -> None:
    """The fix, end to end: no environment variable anywhere in this test."""
    assert client.put(
        "/v1/setup/google_pubsub_topic", json={"value": PUBSUB_TOPIC}
    ).status_code == 200

    settings = _settings()

    async def ask() -> tuple[bool, str]:
        async with AsyncSession(engine) as session:
            return (
                await gmail_auth.push_configured(session, settings),
                await gmail_auth.push_topic(session, settings),
            )

    configured, topic = asyncio.run(ask())

    assert configured is True, (
        "a topic in the table has to be as good as one in the environment, or "
        "turning push on still means a redeploy"
    )
    assert topic == PUBSUB_TOPIC


def test_an_environment_pubsub_topic_still_wins(clients, clean_database, engine) -> None:
    """A deployment configured the old way cannot be reconfigured from a browser."""
    _store(clean_database, "google_pubsub_topic", "projects/stored/topics/ignored")
    settings = _settings(google_pubsub_topic=PUBSUB_TOPIC)

    async def ask() -> str:
        async with AsyncSession(engine) as session:
            return await gmail_auth.push_topic(session, settings)

    assert asyncio.run(ask()) == PUBSUB_TOPIC

    with clients(google_pubsub_topic=PUBSUB_TOPIC) as client:
        row = _rows(client.get("/v1/setup").json())["google_pubsub_topic"]

    assert row["source"] == "environment"
    assert row["hint"] == PUBSUB_TOPIC, "the value in force, not the one it shadows"


def test_neither_pubsub_setting_is_a_secret_so_both_show_their_value(
    client, clean_database
) -> None:
    """An operator has to be able to compare these against what Google holds.

    The last six characters of `projects/amoeba/topics/gmail-inbound` identify
    nothing, and the whole value is not a credential: the topic is a resource
    name and the audience is a URL. Both are therefore shown in full — which is
    the only exception this table has, and it is an exception about hints, not
    about returning stored secrets.
    """
    _store(clean_database, "google_pubsub_topic", PUBSUB_TOPIC)
    _store(clean_database, "google_pubsub_audience", PUBSUB_AUDIENCE)

    rows = _rows(client.get("/v1/setup").json())

    assert rows["google_pubsub_topic"]["secret"] is False
    assert rows["google_pubsub_topic"]["hint"] == PUBSUB_TOPIC
    assert rows["google_pubsub_topic"]["source"] == "database"
    assert rows["google_pubsub_audience"]["hint"] == PUBSUB_AUDIENCE
    assert rows["google_pubsub_audience"]["env_var"] == "AMOEBA_GOOGLE_PUBSUB_AUDIENCE"
    # Still a credential screen: the two secrets beside them are unchanged.
    assert rows["anthropic_api_key"]["hint"] is None


def test_the_webhook_audience_is_read_from_the_table(client) -> None:
    """Which check the webhook applies is now a setting, not a deploy.

    With neither the audience nor the scheduler token configured the endpoint
    refuses to run — it has no way to tell Google apart from anyone who found
    the URL. Entering the audience is what turns the OIDC check on, and the
    proof that the stored value was read is that an unsigned bearer is now
    rejected as a bad token rather than refused as an unconfigured endpoint.
    """
    refused = client.post(
        WEBHOOK, json=PUSH_BODY, headers={"Authorization": "Bearer not-a-jwt"}
    )
    assert refused.status_code == 503, refused.text
    assert refused.json()["type"].endswith("/scheduler-not-configured")
    assert "Setup" in refused.json()["detail"]

    assert client.put(
        "/v1/setup/google_pubsub_audience", json={"value": PUBSUB_AUDIENCE}
    ).status_code == 200

    rejected = client.post(
        WEBHOOK, json=PUSH_BODY, headers={"Authorization": "Bearer not-a-jwt"}
    )
    assert rejected.status_code == 401, rejected.text
    assert rejected.json()["type"].endswith("/unauthorized")
