import pytest

from amoeba_api.core.config import Settings
from amoeba_api.services import secrets


def test_token_key_is_required_before_database_crypto():
    with pytest.raises(RuntimeError, match="TOKEN_ENCRYPTION_KEY"):
        secrets.token_encryption_key(Settings())


def test_token_sql_only_allows_known_encrypted_columns():
    assert "pgp_sym_encrypt" in secrets.encrypt_token_sql("token")
    assert "pgp_sym_decrypt(refresh_token_encrypted" in secrets.decrypt_token_sql(
        "refresh_token_encrypted"
    )
    with pytest.raises(ValueError):
        secrets.decrypt_token_sql("refresh_token")


def test_positional_rotation_sql_uses_the_same_crypto_helpers():
    sql = secrets.encrypt_token_sql_positional(
        secrets.decrypt_token_sql_positional("access_token_encrypted")
    )
    assert sql.count("pgp_sym_") == 2
    assert "cipher-algo=aes256" in sql
