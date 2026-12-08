"""Rotating the token encryption key.

This command was dead code that looked alive. Its SQL was built with a plain
string literal rather than an f-string, so `{token_secrets...}` reached Postgres
verbatim and the statement was a syntax error — `rotate-gmail-token-key` could
never have rotated anything. Nothing caught it because nothing ever executed it.

It also predated the Stripe connection, so even once it ran it would have
re-encrypted the two Gmail columns and silently left `api_key_encrypted` under
the old key, where no key anyone still held could read it.

These tests run the real statements against a real database, because every
interesting failure here is one only Postgres can report.
"""

from uuid import UUID

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.config import Settings
from amoeba_api.services import secrets as token_secrets


OLD_KEY = "old-key-" + "o" * 32
NEW_KEY = "new-key-" + "n" * 32
BUSINESS = UUID("10000000-0000-0000-0000-0000000000a0")

GMAIL_REFRESH = "1//0gRefreshTokenValue"
STRIPE_KEY = "rk_live_rotationtestkey0000"


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _reencrypt(column: str) -> str:
    return token_secrets.encrypt_token_sql_positional(
        token_secrets.decrypt_token_sql_positional(column)
    )


@pytest.fixture()
async def seeded(clean_database):
    """A mailbox and a Stripe key, both encrypted under OLD_KEY."""
    with clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
            (BUSINESS, "Rotation Co LLC", "Rotation Co", "rotation-co"),
        )
        cursor.execute(
            "INSERT INTO amoeba.gmail_connections "
            "(business_id, gmail_address, refresh_token_encrypted, status) "
            "VALUES (%s, %s, extensions.pgp_sym_encrypt(%s, %s, 'cipher-algo=aes256'), 'active')",
            (BUSINESS, "rotate@example.com", GMAIL_REFRESH, OLD_KEY),
        )
        cursor.execute(
            "INSERT INTO amoeba.stripe_connections "
            "(business_id, api_key_encrypted, key_last4, key_kind, key_mode, status) "
            "VALUES (%s, extensions.pgp_sym_encrypt(%s, %s, 'cipher-algo=aes256'), "
            "%s, 'restricted', 'live', 'active')",
            (BUSINESS, STRIPE_KEY, OLD_KEY, STRIPE_KEY[-4:]),
        )
    clean_database.commit()

    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()


async def _rotate(session) -> tuple[int, int]:
    """The statements `cli.py` runs, executed the same way it runs them."""
    gmail = await session.execute(
        text(f"""
            UPDATE amoeba.gmail_connections
            SET refresh_token_encrypted = {_reencrypt("refresh_token_encrypted")
                .replace("%s", ":old", 1).replace("%s", ":new", 1)},
                access_token_encrypted = {_reencrypt("access_token_encrypted")
                .replace("%s", ":old", 1).replace("%s", ":new", 1)}
            WHERE refresh_token_encrypted IS NOT NULL
               OR access_token_encrypted IS NOT NULL
        """),
        {"old": OLD_KEY, "new": NEW_KEY},
    )
    stripe = await session.execute(
        text(f"""
            UPDATE amoeba.stripe_connections
            SET api_key_encrypted = {_reencrypt("api_key_encrypted")
                .replace("%s", ":old", 1).replace("%s", ":new", 1)}
            WHERE api_key_encrypted IS NOT NULL AND length(api_key_encrypted) > 0
        """),
        {"old": OLD_KEY, "new": NEW_KEY},
    )
    return gmail.rowcount, stripe.rowcount


@pytest.mark.anyio
async def test_the_rotation_statements_are_valid_sql(seeded) -> None:
    """The bug that made this command dead: braces reaching Postgres verbatim.

    A syntax error is what the old statement produced, so simply executing
    without raising is the assertion that matters.
    """
    gmail_rows, stripe_rows = await _rotate(seeded)

    assert gmail_rows == 1
    assert stripe_rows == 1


@pytest.mark.anyio
async def test_everything_reads_back_under_the_new_key(seeded) -> None:
    await _rotate(seeded)

    refresh = (await seeded.execute(text("""
        SELECT extensions.pgp_sym_decrypt(refresh_token_encrypted, :key)
        FROM amoeba.gmail_connections WHERE business_id = :bid
    """), {"key": NEW_KEY, "bid": BUSINESS})).scalar_one()
    api_key = (await seeded.execute(text("""
        SELECT extensions.pgp_sym_decrypt(api_key_encrypted, :key)
        FROM amoeba.stripe_connections WHERE business_id = :bid
    """), {"key": NEW_KEY, "bid": BUSINESS})).scalar_one()

    assert refresh == GMAIL_REFRESH
    assert api_key == STRIPE_KEY


@pytest.mark.anyio
async def test_the_stripe_key_is_rotated_too(seeded) -> None:
    """The gap that would have stranded a credential.

    Rotating only the Gmail columns leaves `api_key_encrypted` readable solely
    with a key the operator has just retired — so the Stripe connection breaks,
    and it breaks later, at sync time, not at rotation time.
    """
    await _rotate(seeded)

    stale = (await seeded.execute(text("""
        SELECT count(*) FROM amoeba.stripe_connections
        WHERE business_id = :bid
          AND extensions.pgp_sym_decrypt(api_key_encrypted, :new) IS NOT NULL
    """), {"bid": BUSINESS, "new": NEW_KEY})).scalar_one()

    assert stale == 1


@pytest.mark.anyio
async def test_the_old_key_no_longer_opens_anything(seeded) -> None:
    """Rotation has to actually retire the old key, not merely add a new one."""
    await _rotate(seeded)

    with pytest.raises(Exception):
        await seeded.execute(text("""
            SELECT extensions.pgp_sym_decrypt(api_key_encrypted, :key)
            FROM amoeba.stripe_connections WHERE business_id = :bid
        """), {"key": OLD_KEY, "bid": BUSINESS})
