"""Connecting Stripe by API key.

The property worth protecting here is not that the happy path works. It is that
a credential which can read every payment a business has taken — and, if it is a
full secret key, move its money — is verified before it is kept, encrypted once
it is, and never handed back out.
"""

from typing import Any

import httpx
import pytest

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.stripe_connection import (
    StripeKeyRejected,
    classify_key,
    verify_key,
)


# ── Reading a key's own prefix ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("key", "kind", "mode"),
    [
        ("sk_live_abc123", "secret", "live"),
        ("sk_test_abc123", "secret", "test"),
        ("rk_live_abc123", "restricted", "live"),
        ("rk_test_abc123", "restricted", "test"),
    ],
)
def test_kind_and_mode_come_from_the_prefix(key: str, kind: str, mode: str) -> None:
    """Stripe guarantees these prefixes, so they beat probing for behaviour."""
    shape = classify_key(key)
    assert (shape.kind, shape.mode) == (kind, mode)


def test_a_publishable_key_is_named_rather_than_called_invalid() -> None:
    """`pk_` is the one wrong key someone is actually likely to paste.

    It is the key that appears in their own front-end code. "Invalid API key"
    would send them hunting for a typo instead of a different key.
    """
    with pytest.raises(StripeKeyRejected, match="publishable key"):
        classify_key("pk_live_abcdef")


@pytest.mark.parametrize("key", ["", "   ", "hunter2", "sk-ant-api03-xyz", "whsec_abc"])
def test_something_that_is_not_a_stripe_key_is_refused(key: str) -> None:
    with pytest.raises(StripeKeyRejected):
        classify_key(key)


# ── Verification against Stripe ───────────────────────────────────────────────


#: Captured before any patching. `stripe_connection` imports the httpx *module*,
#: so patching `stripe_connection.httpx.AsyncClient` patches the shared module
#: attribute — and a fake that reached for `httpx.AsyncClient` itself would call
#: the patch and recurse forever.
_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _client(handler: Any) -> httpx.AsyncClient:
    return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler))


@pytest.fixture()
def stripe(monkeypatch: pytest.MonkeyPatch):
    """Install a fake Stripe. Returns a setter for the route handler."""

    def install(handler: Any) -> None:
        monkeypatch.setattr(
            "amoeba_api.services.stripe_connection.httpx.AsyncClient",
            lambda *args, **kwargs: _client(handler),
        )

    return install


def _account_ok(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/account"):
        return httpx.Response(
            200,
            json={
                "id": "acct_1ABC",
                "business_profile": {"name": "Example Trading LLC"},
                "settings": {"dashboard": {"display_name": "Example Trading"}},
            },
        )
    return httpx.Response(200, json={"data": []})


@pytest.mark.anyio
async def test_a_working_key_reports_the_account_and_what_it_can_read(stripe) -> None:
    stripe(_account_ok)

    verified = await verify_key("rk_live_" + "a" * 24)

    assert verified.stripe_account_id == "acct_1ABC"
    assert verified.account_name == "Example Trading LLC"
    assert verified.granted_reads == ["payouts", "balance_transactions", "charges"]
    assert verified.shape.kind == "restricted"


@pytest.mark.anyio
async def test_a_restricted_key_reports_only_the_reads_it_actually_has(stripe) -> None:
    """Observed, not assumed.

    A restricted key without `payouts` will sync no payouts. Saying so while
    someone is still on the connect screen is far kinder than an empty sync.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/account"):
            return httpx.Response(200, json={"id": "acct_1ABC"})
        if request.url.path.endswith("/payouts"):
            return httpx.Response(403, json={"error": {"message": "not permitted"}})
        return httpx.Response(200, json={"data": []})

    stripe(handler)
    verified = await verify_key("rk_live_" + "a" * 24)

    assert "payouts" not in verified.granted_reads
    assert "charges" in verified.granted_reads


@pytest.mark.anyio
async def test_a_restricted_key_without_account_access_still_connects(stripe) -> None:
    """403 on /account is normal for a restricted key and is not a failure.

    The integration never needed the Account permission; refusing here would
    force people to over-grant the very key we asked them to restrict.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/account"):
            return httpx.Response(403, json={"error": {"message": "no account access"}})
        return httpx.Response(200, json={"data": []})

    stripe(handler)
    verified = await verify_key("rk_live_" + "a" * 24)

    assert verified.stripe_account_id is None
    assert verified.granted_reads


@pytest.mark.anyio
async def test_a_key_stripe_rejects_is_rejected_in_stripes_own_words(stripe) -> None:
    stripe(
        lambda request: httpx.Response(
            401, json={"error": {"message": "Invalid API Key provided: sk_test_****1234"}}
        )
    )

    with pytest.raises(StripeKeyRejected, match="Invalid API Key"):
        await verify_key("sk_live_" + "a" * 24)


@pytest.mark.anyio
async def test_a_key_that_can_read_nothing_is_refused_with_the_remedy(stripe) -> None:
    """A key with no useful permission is not a connection, it is a dead end."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/account"):
            return httpx.Response(200, json={"id": "acct_1ABC"})
        return httpx.Response(403, json={"error": {"message": "not permitted"}})

    stripe(handler)
    with pytest.raises(StripeKeyRejected, match="Grant it read access"):
        await verify_key("rk_live_" + "a" * 24)


@pytest.mark.anyio
async def test_stripe_being_unreachable_is_not_reported_as_a_bad_key(stripe) -> None:
    """Otherwise someone rotates a credential that was fine all along."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    stripe(handler)
    with pytest.raises(ApplicationError) as caught:
        await verify_key("rk_live_" + "a" * 24)

    assert caught.value.problem_type == "stripe-unreachable"
    assert caught.value.status_code == 503
    assert "Nothing\nwas saved" in caught.value.detail or "was saved" in caught.value.detail


# ── At rest ───────────────────────────────────────────────────────────────────
#
# These use a real database, because the property under test is what is actually
# written to the column — which a fake session cannot tell you.

from uuid import UUID  # noqa: E402

from sqlalchemy import URL, text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from amoeba_api.core.config import Settings  # noqa: E402
from amoeba_api.services import stripe_connection  # noqa: E402

STRIPE_BUSINESS = UUID("10000000-0000-0000-0000-000000000001")
PLAINTEXT_KEY = "rk_live_verysecretkeymaterial00"


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@pytest.fixture()
def db_settings():
    return Settings(
        token_encryption_key="test-token-encryption-key-0123456789abcdef",
        database_url="postgresql+asyncpg://unused",
    )


@pytest.fixture()
async def db_session(clean_database):
    with clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
            (STRIPE_BUSINESS, "Stripe Test Co LLC", "Stripe Test Co", "stripe-test-co"),
        )
    clean_database.commit()

    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()


@pytest.mark.anyio
async def test_the_key_is_not_readable_in_the_column(db_session, db_settings, stripe) -> None:
    """A database dump on its own must not be a working Stripe credential."""
    stripe(_account_ok)
    await stripe_connection.connect(
        db_session, db_settings, business_id=STRIPE_BUSINESS, api_key=PLAINTEXT_KEY
    )

    stored = (await db_session.execute(text("""
        SELECT api_key_encrypted FROM amoeba.stripe_connections WHERE business_id = :bid
    """), {"bid": STRIPE_BUSINESS})).scalar_one()

    assert PLAINTEXT_KEY.encode() not in bytes(stored)
    assert b"rk_live" not in bytes(stored)


@pytest.mark.anyio
async def test_the_stored_key_still_decrypts_to_what_was_given(
    db_session, db_settings, stripe
) -> None:
    """Encrypted is only useful if it round-trips; a sync has to use this key."""
    stripe(_account_ok)
    await stripe_connection.connect(
        db_session, db_settings, business_id=STRIPE_BUSINESS, api_key=PLAINTEXT_KEY
    )

    assert (
        await stripe_connection.get_api_key(
            db_session, db_settings, business_id=STRIPE_BUSINESS
        )
        == PLAINTEXT_KEY
    )


@pytest.mark.anyio
async def test_the_connection_projection_carries_no_key(
    db_session, db_settings, stripe
) -> None:
    """What the status endpoint reads must not contain the credential at all.

    A field that is never selected cannot be leaked by a response model that
    forgets to exclude it.
    """
    stripe(_account_ok)
    await stripe_connection.connect(
        db_session, db_settings, business_id=STRIPE_BUSINESS, api_key=PLAINTEXT_KEY
    )

    row = await stripe_connection.get_connection(db_session, business_id=STRIPE_BUSINESS)

    assert row is not None
    assert row["key_last4"] == PLAINTEXT_KEY[-4:]
    assert not any(
        isinstance(value, str) and PLAINTEXT_KEY in value for value in row.values()
    )
    assert "api_key" not in row
    assert "api_key_encrypted" not in row


@pytest.mark.anyio
async def test_disconnecting_destroys_the_key(db_session, db_settings, stripe) -> None:
    """"Disconnected" should mean the secret is gone, not merely unused."""
    stripe(_account_ok)
    await stripe_connection.connect(
        db_session, db_settings, business_id=STRIPE_BUSINESS, api_key=PLAINTEXT_KEY
    )

    await stripe_connection.disconnect(db_session, business_id=STRIPE_BUSINESS)

    assert await stripe_connection.get_connection(db_session, business_id=STRIPE_BUSINESS) is None
    remaining = (await db_session.execute(text("""
        SELECT api_key_encrypted FROM amoeba.stripe_connections WHERE business_id = :bid
    """), {"bid": STRIPE_BUSINESS})).scalar_one()
    assert bytes(remaining) == b""


@pytest.mark.anyio
async def test_a_second_key_replaces_the_first(db_session, db_settings, stripe) -> None:
    """Two live connections would make "which key ran that sync" unanswerable."""
    stripe(_account_ok)
    await stripe_connection.connect(
        db_session, db_settings, business_id=STRIPE_BUSINESS, api_key=PLAINTEXT_KEY
    )
    await stripe_connection.connect(
        db_session, db_settings, business_id=STRIPE_BUSINESS, api_key="rk_live_replacementkey9999"
    )

    live = (await db_session.execute(text("""
        SELECT count(*) FROM amoeba.stripe_connections
        WHERE business_id = :bid AND status <> 'disconnected'
    """), {"bid": STRIPE_BUSINESS})).scalar_one()
    assert live == 1

    row = await stripe_connection.get_connection(db_session, business_id=STRIPE_BUSINESS)
    assert row is not None and row["key_last4"] == "9999"


@pytest.mark.anyio
async def test_a_rejected_key_is_never_written(db_session, db_settings, stripe) -> None:
    """A failed attempt must leave no trace of the credential behind."""
    stripe(lambda request: httpx.Response(401, json={"error": {"message": "Invalid API Key"}}))

    with pytest.raises(StripeKeyRejected):
        await stripe_connection.connect(
            db_session, db_settings, business_id=STRIPE_BUSINESS, api_key=PLAINTEXT_KEY
        )

    count = (await db_session.execute(text("""
        SELECT count(*) FROM amoeba.stripe_connections WHERE business_id = :bid
    """), {"bid": STRIPE_BUSINESS})).scalar_one()
    assert count == 0


@pytest.mark.anyio
async def test_connecting_works_as_the_role_a_real_request_runs_under(
    db_session, db_settings, stripe
) -> None:
    """The test that was missing, and the bug it would have caught.

    Every other database test here connects as the owner, which can reach the
    `extensions` schema. A real request cannot: it runs `SET LOCAL ROLE
    amoeba_app` first, and `0001` granted USAGE on `amoeba` but never on
    `extensions`, where pgcrypto lives. So every encrypt and decrypt failed with
    "permission denied for schema extensions" the moment it went through a
    request, while passing here.

    Fixed in `0049`. This asserts it stays fixed, under the role that matters.
    """
    stripe(_account_ok)
    await db_session.execute(
        text("SELECT set_config('app.business_id', :b, true)"),
        {"b": str(STRIPE_BUSINESS)},
    )
    await db_session.execute(text("SET LOCAL ROLE amoeba_app"))
    # Assert the role actually took. `SET LOCAL` outside a transaction is a
    # silent no-op, and a test that quietly ran as the owner would pass while
    # proving nothing — which is precisely how the bug survived this long.
    assert (await db_session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"

    await stripe_connection.connect(
        db_session, db_settings, business_id=STRIPE_BUSINESS, api_key=PLAINTEXT_KEY
    )

    # Both directions, because the grant gates encryption and decryption alike.
    assert (
        await stripe_connection.get_api_key(
            db_session, db_settings, business_id=STRIPE_BUSINESS
        )
        == PLAINTEXT_KEY
    )
