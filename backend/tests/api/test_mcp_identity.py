"""The hosted connector's token check.

A token that fails any check becomes `None`, which the MCP SDK answers with a
`401` and the metadata header. It must never raise: an exception here would be
a `500`, or worse, a request treated as anonymous.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWK

from amoeba_api.mcp.identity import SupabaseTokenVerifier, token_claims_from
from tests.api.test_auth import _jwk_dict, _token

SUBJECT = "00000000-0000-0000-0000-000000000002"


@pytest.fixture()
def signing_material():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = PyJWK.from_dict(_jwk_dict(private_key))

    class StaticJWKClient:
        def get_signing_key_from_jwt(self, token: str) -> PyJWK:
            return jwk

    return private_key, StaticJWKClient()


@pytest.mark.anyio
async def test_verifier_accepts_valid_token(test_settings, signing_material) -> None:
    private_key, jwks_client = signing_material
    verifier = SupabaseTokenVerifier(test_settings, jwks_client=jwks_client)
    token = _token(
        private_key, test_settings, client_id="claude-client",
        email="Owner@Example.com", email_verified=True,
    )

    access = await verifier.verify_token(token)

    assert access is not None
    assert access.subject == SUBJECT
    assert access.client_id == "claude-client"
    assert access.token == token
    claims = token_claims_from(access)
    assert claims.subject == UUID(SUBJECT)
    assert claims.email == "owner@example.com"
    assert claims.email_verified is True


@pytest.mark.anyio
async def test_verifier_rejects_a_session_token(test_settings, signing_material) -> None:
    """A web-app sign-in has no `client_id`: it was never issued to an app, so
    it is not a connector token, however valid it is for the web app."""
    private_key, jwks_client = signing_material
    verifier = SupabaseTokenVerifier(test_settings, jwks_client=jwks_client)

    assert await verifier.verify_token(_token(private_key, test_settings)) is None


@pytest.mark.anyio
async def test_verifier_rejects_expired_token(test_settings, signing_material) -> None:
    private_key, jwks_client = signing_material
    verifier = SupabaseTokenVerifier(test_settings, jwks_client=jwks_client)
    past = datetime.now(UTC) - timedelta(hours=1)

    token = _token(private_key, test_settings, iat=past, exp=past + timedelta(minutes=5))

    assert await verifier.verify_token(token) is None


@pytest.mark.anyio
async def test_verifier_rejects_wrong_issuer(test_settings, signing_material) -> None:
    private_key, jwks_client = signing_material
    verifier = SupabaseTokenVerifier(test_settings, jwks_client=jwks_client)

    token = _token(private_key, test_settings, iss="https://another.supabase.co/auth/v1")

    assert await verifier.verify_token(token) is None


@pytest.mark.anyio
async def test_verifier_rejects_wrong_audience(test_settings, signing_material) -> None:
    private_key, jwks_client = signing_material
    verifier = SupabaseTokenVerifier(test_settings, jwks_client=jwks_client)

    assert await verifier.verify_token(_token(private_key, test_settings, aud="anon")) is None


@pytest.mark.anyio
async def test_verifier_rejects_garbage(test_settings, signing_material) -> None:
    _, jwks_client = signing_material
    verifier = SupabaseTokenVerifier(test_settings, jwks_client=jwks_client)

    assert await verifier.verify_token("not-a-jwt") is None
