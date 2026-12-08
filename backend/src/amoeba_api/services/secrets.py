"""Centralized database encryption expressions for application secrets."""

from __future__ import annotations

from amoeba_api.core.config import Settings

TOKEN_KEY_PARAM = "token_encryption_key"


def token_encryption_key(settings: Settings) -> str:
    key = settings.token_encryption_key.get_secret_value().strip()
    if not key:
        raise RuntimeError("AMOEBA_TOKEN_ENCRYPTION_KEY is not configured")
    return key


def token_key_params(settings: Settings) -> dict[str, str]:
    return {TOKEN_KEY_PARAM: token_encryption_key(settings)}


def encrypt_token_sql(value_param: str) -> str:
    """Return the only sanctioned SQL expression that encrypts a token."""
    return (
        "extensions.pgp_sym_encrypt(CAST(:"
        + value_param
        + " AS text), CAST(:"
        + TOKEN_KEY_PARAM
        + " AS text), 'cipher-algo=aes256')"
    )


#: Columns this module will decrypt. An allowlist rather than a free string,
#: because the column name is interpolated into SQL — and because adding one
#: should be a deliberate edit here, where the encryption contract lives, not an
#: incidental consequence of writing a new query somewhere else.
ENCRYPTED_COLUMNS = frozenset({
    "refresh_token_encrypted",
    "access_token_encrypted",
    "api_key_encrypted",
    #: amoeba.deployment_settings — the deployment's own Google OAuth client,
    #: Anthropic key and public URL, entered on the Setup screen when the
    #: environment has none (services/deployment_settings.py).
    "value_encrypted",
})


def decrypt_token_sql(column: str) -> str:
    """Return the only sanctioned SQL expression that decrypts a token."""
    if column not in ENCRYPTED_COLUMNS:
        raise ValueError("Unsupported encrypted token column")
    return f"extensions.pgp_sym_decrypt({column}, CAST(:{TOKEN_KEY_PARAM} AS text))"


def encrypt_token_sql_positional(value_placeholder: str = "%s", key_placeholder: str = "%s") -> str:
    """PostgreSQL-driver variant used by the key-rotation CLI."""
    return (
        f"extensions.pgp_sym_encrypt({value_placeholder}, {key_placeholder}, "
        "'cipher-algo=aes256')"
    )


def decrypt_token_sql_positional(column: str, key_placeholder: str = "%s") -> str:
    if column not in ENCRYPTED_COLUMNS:
        raise ValueError("Unsupported encrypted token column")
    return f"extensions.pgp_sym_decrypt({column}, {key_placeholder})"
