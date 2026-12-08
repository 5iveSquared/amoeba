"""Generating a token encryption key on a fresh local install.

The convenience is small: someone cloning the repo does not have to know that
`AMOEBA_TOKEN_ENCRYPTION_KEY` exists before Gmail or Stripe will work. The
danger it must not introduce is large, so most of these tests are about the
cases where it declines to act.

Generating a key over existing ciphertext is the worst outcome available here.
pgcrypto fails at decrypt time rather than at startup, so the damage would
surface days later as a broken connection and look like anything but a key
problem.
"""

from pathlib import Path
from uuid import UUID

import pytest
from pydantic import SecretStr
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.config import Environment, Settings
from amoeba_api.core import key_bootstrap
from amoeba_api.core.key_bootstrap import (
    EncryptedDataWouldBeStranded,
    ensure_token_encryption_key,
)

BUSINESS = UUID("10000000-0000-0000-0000-0000000000b1")


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


class _Database:
    """Just the one thing `ensure_token_encryption_key` uses."""

    def __init__(self, engine) -> None:
        self._engine = engine

    def session_factory(self):
        return AsyncSession(self._engine)


class _UnreachableDatabase:
    def session_factory(self):
        raise OSError("connection refused")


@pytest.fixture()
def key_file(tmp_path, monkeypatch) -> Path:
    """Redirect the key file into a temp dir so tests never touch the real one."""
    path = tmp_path / ".amoeba-token-encryption.key"
    monkeypatch.setattr(key_bootstrap, "KEY_PATH", path)
    return path


def _settings(environment: Environment = Environment.LOCAL, key: str = "") -> Settings:
    return Settings(
        environment=environment,
        database_url="postgresql+asyncpg://unused",
        token_encryption_key=key,
        # Production validation needs these; harmless elsewhere.
        supabase_url="https://example.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-files",
        google_scheduler_token="s" * 40,
    )


@pytest.fixture()
async def database(clean_database):
    with clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
            (BUSINESS, "Bootstrap Co LLC", "Bootstrap Co", "bootstrap-co"),
        )
    clean_database.commit()
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    yield _Database(engine)
    await engine.dispose()


# ── The convenience ───────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_clean_local_install_gets_a_key(database, key_file) -> None:
    settings = _settings()

    await ensure_token_encryption_key(settings, database)

    generated = settings.token_encryption_key.get_secret_value()
    assert len(generated) >= 32
    assert key_file.read_text().strip() == generated


@pytest.mark.anyio
async def test_the_same_key_comes_back_on_the_next_boot(database, key_file) -> None:
    """A key regenerated per boot is worse than none: each run would write
    credentials the next run cannot read."""
    first = _settings()
    await ensure_token_encryption_key(first, database)

    second = _settings()
    await ensure_token_encryption_key(second, database)

    assert (
        second.token_encryption_key.get_secret_value()
        == first.token_encryption_key.get_secret_value()
    )


@pytest.mark.anyio
async def test_the_key_file_is_not_world_readable(database, key_file) -> None:
    await ensure_token_encryption_key(_settings(), database)

    assert oct(key_file.stat().st_mode)[-3:] == "600"


# ── The refusals ──────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_it_refuses_to_generate_over_existing_ciphertext(
    database, key_file, clean_database
) -> None:
    """The failure this whole module exists to prevent."""
    with clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.gmail_connections "
            "(business_id, gmail_address, refresh_token_encrypted, status) VALUES "
            "(%s, %s, extensions.pgp_sym_encrypt(%s, %s, 'cipher-algo=aes256'), 'active')",
            (BUSINESS, "someone@example.com", "a-refresh-token", "the-old-key" * 4),
        )
    clean_database.commit()

    with pytest.raises(EncryptedDataWouldBeStranded, match="permanently unreadable"):
        await ensure_token_encryption_key(_settings(), database)

    assert not key_file.exists()


@pytest.mark.anyio
async def test_an_explicitly_configured_key_is_left_alone(database, key_file) -> None:
    settings = _settings(key="a-deliberately-chosen-key-0123456789")

    await ensure_token_encryption_key(settings, database)

    assert settings.token_encryption_key.get_secret_value() == (
        "a-deliberately-chosen-key-0123456789"
    )
    assert not key_file.exists()


@pytest.mark.parametrize("environment", [Environment.STAGING, Environment.TEST])
@pytest.mark.anyio
async def test_only_a_local_install_generates(environment, database, key_file) -> None:
    """A deployed container inventing its own key encrypts data that the next
    revision, with its own invented key, cannot read."""
    settings = _settings(environment=environment)

    await ensure_token_encryption_key(settings, database)

    assert settings.token_encryption_key.get_secret_value() == ""
    assert not key_file.exists()


@pytest.mark.anyio
async def test_an_unreachable_database_generates_nothing(key_file) -> None:
    """Unknown is not empty.

    Reading "I could not check" as "nothing is encrypted" is exactly how a key
    gets generated over live data.
    """
    settings = _settings()

    await ensure_token_encryption_key(settings, _UnreachableDatabase())

    assert settings.token_encryption_key.get_secret_value() == ""
    assert not key_file.exists()


@pytest.mark.anyio
async def test_an_unreadable_key_file_is_not_treated_as_absent(
    database, key_file
) -> None:
    """Otherwise a second key is generated beside a first one nobody can read."""
    key_file.write_text("an-existing-key\n")
    key_file.chmod(0o000)
    try:
        with pytest.raises(EncryptedDataWouldBeStranded, match="only copy"):
            await ensure_token_encryption_key(_settings(), database)
    finally:
        key_file.chmod(0o600)
