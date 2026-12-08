import ssl
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import certifi
import jwt
from jwt import PyJWKClient

from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError


ASYMMETRIC_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "EdDSA"}
)


@dataclass(frozen=True)
class TokenClaims:
    subject: UUID
    #: The address Supabase holds for this identity, and whether Supabase has
    #: confirmed the person controls it. Both are needed to claim an invitation:
    #: matching an invited profile on an *unverified* address would let anyone
    #: who signs up quoting someone else's email inherit that person's role and
    #: every permission attached to it.
    email: str | None = None
    email_verified: bool = False
    #: The OAuth client a token was issued to, when Supabase's OAuth server
    #: issued it (Claude through the connector, or any app that registered
    #: itself). A web-app sign-in has none. It decides which door a token
    #: opens: the connector only, never the web API.
    client_id: str | None = None


@dataclass(frozen=True)
class Principal:
    profile_id: UUID
    auth_user_id: UUID
    email: str | None
    display_name: str


class JWTVerifier:
    def __init__(
        self,
        settings: Settings,
        *,
        jwks_client: Any | None = None,
    ) -> None:
        self.issuer = f"{str(settings.supabase_url).rstrip('/')}/auth/v1"
        self.audience = settings.supabase_jwt_audience
        self.jwks_client = jwks_client

    def get_jwks_client(self) -> Any:
        if self.jwks_client is None:
            ssl_context = ssl.create_default_context(cafile=certifi.where())
            self.jwks_client = PyJWKClient(
                f"{self.issuer}/.well-known/jwks.json",
                cache_keys=False,
                lifespan=3600,
                timeout=5,
                ssl_context=ssl_context,
            )
        return self.jwks_client

    def verify(self, token: str) -> TokenClaims:
        try:
            header = jwt.get_unverified_header(token)
            algorithm = header.get("alg")
            if algorithm not in ASYMMETRIC_ALGORITHMS:
                raise jwt.InvalidAlgorithmError("Unsupported signing algorithm")

            signing_key = self.get_jwks_client().get_signing_key_from_jwt(token)
            key_algorithm = getattr(signing_key, "algorithm_name", None)
            if key_algorithm is not None and key_algorithm != algorithm:
                raise jwt.InvalidAlgorithmError("Signing algorithm mismatch")

            payload = jwt.decode(
                token,
                signing_key.key,
                algorithms=[algorithm],
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
            subject = UUID(str(payload["sub"]))
            email = payload.get("email")
            # Supabase puts the flag in `user_metadata` on some plans and at the
            # top level on others. Absent is read as false, never as true — an
            # unknown verification state must not be treated as a verified one.
            metadata = payload.get("user_metadata") or {}
            email_verified = bool(
                payload.get("email_verified") or metadata.get("email_verified")
            )
            client_id = payload.get("client_id")
        except Exception as exc:
            raise ApplicationError(
                status_code=401,
                problem_type="invalid-access-token",
                title="Authentication required",
                detail="The access token is missing, invalid, or expired.",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

        return TokenClaims(
            subject=subject,
            email=str(email).strip().lower() if email else None,
            email_verified=email_verified,
            client_id=str(client_id) if client_id else None,
        )
