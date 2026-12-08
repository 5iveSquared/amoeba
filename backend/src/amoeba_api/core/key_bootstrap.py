"""Give a fresh local install a token encryption key without handing it a footgun.

`AMOEBA_TOKEN_ENCRYPTION_KEY` is the pgcrypto passphrase behind every credential
Amoeba stores for a user — Gmail tokens, the Stripe API key. Someone cloning the
repo for the first time has no reason to know it exists, and today they find out
when a connection attempt fails at runtime with a message about an unset setting.

So on a local install this generates one and remembers it. Three rules make that
safe rather than convenient-but-dangerous:

1. **Never generate over existing ciphertext.** A new key cannot read data
   encrypted under an old one, and pgcrypto fails at decrypt time rather than at
   startup — so the damage would surface days later as a broken Gmail connection
   and look like anything but a key problem. If encrypted rows exist and no key
   is configured, that is a misconfiguration to shout about, not to paper over.

2. **Only locally.** A deployed instance must be configured deliberately. A
   container that invents its own key would encrypt data that the next revision,
   with its own freshly invented key, cannot read — an outage that arrives one
   deploy after the mistake. Production already refuses to boot without the
   setting; this does not soften that, and staging is treated the same way.

3. **Persist it, then reuse it.** A key regenerated on every boot is worse than
   no key at all: each run would write credentials the next run cannot read.
"""

from __future__ import annotations

import logging
import os
import secrets
import stat
from pathlib import Path

from pydantic import SecretStr
from sqlalchemy import text

from amoeba_api.core.config import Environment, Settings

logger = logging.getLogger(__name__)

#: Anchored to the backend package rather than the working directory, so the
#: key does not move when the app is started from somewhere else and quietly
#: get regenerated. `.gitignore` covers `*.key`.
KEY_PATH = Path(__file__).resolve().parents[3] / ".amoeba-token-encryption.key"

#: Every column `services/secrets.py` will decrypt, and therefore everything a
#: replacement key would strand. Kept in step with `secrets.ENCRYPTED_COLUMNS`.
_CIPHERTEXT_SOURCES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("amoeba.gmail_connections", ("refresh_token_encrypted", "access_token_encrypted")),
    ("amoeba.stripe_connections", ("api_key_encrypted",)),
    ("amoeba.deployment_settings", ("value_encrypted",)),
)


class EncryptedDataWouldBeStranded(RuntimeError):
    """Encrypted rows exist and no key is configured to read them."""


def _read_stored_key() -> str | None:
    try:
        stored = KEY_PATH.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as exc:
        # Unreadable is not the same as absent. Treating it as absent would
        # generate a second key beside a first one nobody can read.
        raise EncryptedDataWouldBeStranded(
            f"{KEY_PATH} exists but could not be read ({exc}). Fix its permissions "
            "rather than deleting it — it may be the only copy of the key."
        ) from exc
    return stored or None


def _write_key(key: str) -> None:
    KEY_PATH.write_text(key + "\n", encoding="utf-8")
    # Owner-only. The file is a credential and lives in a working tree.
    os.chmod(KEY_PATH, stat.S_IRUSR | stat.S_IWUSR)


async def _count_encrypted_rows(database) -> int | None:
    """Rows holding ciphertext, or None when that cannot be established.

    None is not zero. A database that is unreachable, or a schema that has not
    been migrated far enough to have these tables, must not be read as "nothing
    is encrypted" — that is the reading that leads to generating a key over live
    data.
    """
    try:
        async with database.session_factory() as session:
            present = []
            for table, columns in _CIPHERTEXT_SOURCES:
                exists = (await session.execute(
                    text("SELECT to_regclass(:name) IS NOT NULL"), {"name": table}
                )).scalar_one()
                if exists:
                    present.append((table, columns))

            # No tables yet is a genuinely empty install, not an unknown one:
            # there is nowhere for ciphertext to be hiding.
            if not present:
                return 0

            total = 0
            for table, columns in present:
                predicate = " OR ".join(f"{column} IS NOT NULL" for column in columns)
                total += (await session.execute(
                    text(f"SELECT count(*) FROM {table} WHERE {predicate}")
                )).scalar_one()
            return total
    except Exception as exc:
        logger.warning(
            "Could not check for encrypted data, so no key will be generated: %s", exc
        )
        return None


async def ensure_token_encryption_key(settings: Settings, database) -> None:
    """Resolve a key for local development, or leave the setting alone."""
    if settings.token_encryption_key.get_secret_value().strip():
        return

    if settings.environment is not Environment.LOCAL:
        # Deployed environments configure this explicitly. Production raises in
        # `Settings.validate_production_settings` before reaching here; staging
        # is left unset on purpose so the failure is loud at first use rather
        # than silently papered over with a key that only this instance knows.
        return

    stored = _read_stored_key()
    if stored:
        settings.token_encryption_key = SecretStr(stored)
        logger.info("Using the token encryption key stored at %s", KEY_PATH)
        return

    encrypted_rows = await _count_encrypted_rows(database)
    if encrypted_rows is None:
        return
    if encrypted_rows > 0:
        raise EncryptedDataWouldBeStranded(
            f"{encrypted_rows} encrypted row(s) exist but AMOEBA_TOKEN_ENCRYPTION_KEY "
            f"is unset and {KEY_PATH} is missing. Generating a key now would make "
            "those Gmail and Stripe credentials permanently unreadable. Restore the "
            "key file, set the environment variable, or clear the encrypted rows "
            "deliberately before starting again."
        )

    key = secrets.token_urlsafe(48)
    _write_key(key)
    settings.token_encryption_key = SecretStr(key)
    logger.warning(
        "Generated a token encryption key and saved it to %s. It protects every "
        "Gmail and Stripe credential this install stores. Keep it: losing it means "
        "reconnecting all of them, and it is not recoverable from the database. "
        "Set AMOEBA_TOKEN_ENCRYPTION_KEY from this file before deploying anywhere.",
        KEY_PATH,
    )
