import base64
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWK, PyJWKClient

import amoeba_api.auth.claims as claims_module
from amoeba_api.auth.claims import JWTVerifier
from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError


def _encode_uint(value: int) -> str:
    size = (value.bit_length() + 7) // 8
    return base64.urlsafe_b64encode(value.to_bytes(size, "big")).rstrip(b"=").decode()


def _jwk_dict(private_key, *, kid: str = "test-key", algorithm: str = "RS256"):
    numbers = private_key.public_key().public_numbers()
    return {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": algorithm,
        "n": _encode_uint(numbers.n),
        "e": _encode_uint(numbers.e),
    }


@pytest.fixture()
def signing_material():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = PyJWK.from_dict(_jwk_dict(private_key))

    class StaticJWKClient:
        def get_signing_key_from_jwt(self, token: str) -> PyJWK:
            return jwk

    return private_key, StaticJWKClient()


def _token(private_key, settings, **changes) -> str:
    now = datetime.now(UTC)
    claims = {
        "iss": f"{settings.supabase_url}/auth/v1",
        "aud": settings.supabase_jwt_audience,
        "sub": "00000000-0000-0000-0000-000000000002",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    claims.update(changes)
    return jwt.encode(
        claims,
        private_key,
        algorithm="RS256",
        headers={"kid": "test-key"},
    )


def test_local_verifier_defers_jwks_client_until_token_verification():
    verifier = JWTVerifier(Settings())

    assert verifier.jwks_client is None


def test_correctly_signed_supabase_token_is_verified(test_settings, signing_material):
    private_key, jwks_client = signing_material
    verifier = JWTVerifier(test_settings, jwks_client=jwks_client)

    claims = verifier.verify(_token(private_key, test_settings))

    assert claims.subject == UUID("00000000-0000-0000-0000-000000000002")


@pytest.mark.parametrize(
    "changes",
    [
        {"aud": "wrong-audience"},
        {"exp": datetime.now(UTC) - timedelta(minutes=1)},
        {"sub": "not-a-uuid"},
    ],
)
def test_invalid_claims_are_rejected_without_token_detail(
    test_settings,
    signing_material,
    changes,
):
    private_key, jwks_client = signing_material
    verifier = JWTVerifier(test_settings, jwks_client=jwks_client)
    token = _token(private_key, test_settings, **changes)

    with pytest.raises(ApplicationError) as raised:
        verifier.verify(token)

    assert raised.value.status_code == 401
    assert token not in raised.value.detail


def test_wrong_issuer_is_rejected(test_settings, signing_material):
    private_key, jwks_client = signing_material
    verifier = JWTVerifier(test_settings, jwks_client=jwks_client)
    token = _token(
        private_key,
        test_settings,
        iss="https://attacker.invalid/auth/v1",
    )

    with pytest.raises(ApplicationError) as raised:
        verifier.verify(token)

    assert raised.value.status_code == 401
    assert token not in raised.value.detail


def test_tampered_signature_is_rejected(test_settings, signing_material):
    _, jwks_client = signing_material
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verifier = JWTVerifier(test_settings, jwks_client=jwks_client)
    token = _token(attacker_key, test_settings)

    with pytest.raises(ApplicationError) as raised:
        verifier.verify(token)

    assert raised.value.status_code == 401
    assert token not in raised.value.detail


def test_jwk_algorithm_mismatch_is_rejected(test_settings):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    mismatched_jwk = PyJWK.from_dict(_jwk_dict(private_key, algorithm="RS512"))

    class MismatchedJWKClient:
        def get_signing_key_from_jwt(self, token: str) -> PyJWK:
            return mismatched_jwk

    verifier = JWTVerifier(test_settings, jwks_client=MismatchedJWKClient())
    token = _token(private_key, test_settings)

    with pytest.raises(ApplicationError) as raised:
        verifier.verify(token)

    assert raised.value.status_code == 401


def test_jwks_failure_is_mapped_to_generic_unauthorized(
    test_settings,
    signing_material,
):
    private_key, _ = signing_material

    class FailingJWKClient:
        def get_signing_key_from_jwt(self, token: str):
            raise TimeoutError("internal JWKS endpoint detail")

    verifier = JWTVerifier(test_settings, jwks_client=FailingJWKClient())
    token = _token(private_key, test_settings)

    with pytest.raises(ApplicationError) as raised:
        verifier.verify(token)

    assert raised.value.status_code == 401
    assert raised.value.detail == "The access token is missing, invalid, or expired."
    assert "JWKS" not in raised.value.detail


def test_warmed_signing_key_is_rejected_after_jwks_cache_expires(
    monkeypatch,
    test_settings,
):
    old_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    new_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    active_jwks = {"keys": [_jwk_dict(old_key)]}

    class RotatingJWKClient(PyJWKClient):
        def fetch_data(self):
            data = {"keys": [dict(key) for key in active_jwks["keys"]]}
            if self.jwk_set_cache is not None:
                self.jwk_set_cache.put(data)
            return data

    def build_rotating_client(uri, **kwargs):
        return RotatingJWKClient(uri, **kwargs)

    monkeypatch.setattr(claims_module, "PyJWKClient", build_rotating_client)
    verifier = JWTVerifier(test_settings)
    old_token = _token(old_key, test_settings)

    assert verifier.verify(old_token).subject == UUID(
        "00000000-0000-0000-0000-000000000002"
    )

    active_jwks["keys"] = [_jwk_dict(new_key)]
    verifier.jwks_client.jwk_set_cache.lifespan = 0

    with pytest.raises(ApplicationError) as raised:
        verifier.verify(old_token)

    assert raised.value.status_code == 401


def test_unsigned_token_is_rejected(test_settings, signing_material):
    _, jwks_client = signing_material
    verifier = JWTVerifier(test_settings, jwks_client=jwks_client)
    token = jwt.encode(
        {
            "iss": f"{test_settings.supabase_url}/auth/v1",
            "aud": test_settings.supabase_jwt_audience,
            "sub": "00000000-0000-0000-0000-000000000002",
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        key="",
        algorithm="none",
    )

    with pytest.raises(ApplicationError) as raised:
        verifier.verify(token)

    assert raised.value.status_code == 401


def test_client_id_is_read_from_an_oauth_token(test_settings, signing_material):
    """Supabase's OAuth server stamps the app a token was issued to."""
    private_key, jwks_client = signing_material
    verifier = JWTVerifier(test_settings, jwks_client=jwks_client)

    claims = verifier.verify(_token(private_key, test_settings, client_id="claude-client"))

    assert claims.client_id == "claude-client"


def test_a_session_token_has_no_client_id(test_settings, signing_material):
    private_key, jwks_client = signing_material
    verifier = JWTVerifier(test_settings, jwks_client=jwks_client)

    assert verifier.verify(_token(private_key, test_settings)).client_id is None


def _static_verifier(claims):
    class StaticVerifier:
        def verify(self, token: str):
            return claims

    return StaticVerifier()


def test_api_refuses_a_token_issued_to_a_connected_app():
    """An app that someone connected through OAuth (Claude, or any client that
    registered itself) holds a token for the Amoeba connector only. It must not
    be able to call the web API, where the person's write permissions apply."""
    from fastapi.security import HTTPAuthorizationCredentials

    from amoeba_api.auth.claims import TokenClaims
    from amoeba_api.auth.dependencies import get_token_claims

    claims = TokenClaims(subject=UUID(int=2), client_id="claude-client")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="t")

    with pytest.raises(ApplicationError) as refused:
        get_token_claims(credentials, _static_verifier(claims))

    assert refused.value.status_code == 403
    assert refused.value.problem_type == "connector-token-not-allowed"


def test_api_accepts_a_session_token():
    from fastapi.security import HTTPAuthorizationCredentials

    from amoeba_api.auth.claims import TokenClaims
    from amoeba_api.auth.dependencies import get_token_claims

    claims = TokenClaims(subject=UUID(int=2))
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="t")

    assert get_token_claims(credentials, _static_verifier(claims)) == claims
