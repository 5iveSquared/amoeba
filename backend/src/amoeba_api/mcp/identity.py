"""Who is calling the hosted connector.

Supabase Auth issues the connector's OAuth tokens, so a token is checked
exactly as a browser's is: the same issuer, audience and keys, through
`JWTVerifier`. What this module adds is the MCP SDK's shape, and one rule: the
token must have been issued to an OAuth app (it has a `client_id`). A web-app
sign-in is refused here, as an app's token is refused on the web API, so each
door only takes its own kind of token. A token that fails any check is `None`,
never an exception, so the SDK answers `401` with the metadata header instead
of a `500`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

from amoeba_api.auth.claims import JWTVerifier, TokenClaims
from amoeba_api.core.config import Settings
from mcp.server.auth.provider import AccessToken

logger = logging.getLogger("amoeba_api.mcp")


class SupabaseTokenVerifier:
    """`mcp.server.auth.provider.TokenVerifier` over Amoeba's own JWT check."""

    def __init__(self, settings: Settings, *, jwks_client: Any | None = None) -> None:
        self._verifier = JWTVerifier(settings, jwks_client=jwks_client)

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            # PyJWT is synchronous and may fetch the JWKS; keep it off the loop.
            claims = await asyncio.to_thread(self._verifier.verify, token)
        except Exception:
            # Every refusal reads the same to the caller. Nothing about why goes
            # back, so a token can't be probed claim by claim.
            return None
        if claims.client_id is None:
            return None
        return AccessToken(
            token=token,
            client_id=claims.client_id,
            scopes=[],
            subject=str(claims.subject),
            claims={"email": claims.email, "email_verified": claims.email_verified},
        )


def token_claims_from(access: AccessToken) -> TokenClaims:
    """The verified claims back from an `AccessToken` this module issued."""
    claims = access.claims or {}
    return TokenClaims(
        subject=UUID(str(access.subject)),
        email=claims.get("email"),
        email_verified=bool(claims.get("email_verified")),
    )
