import logging
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import JWTVerifier, Principal, TokenClaims
from amoeba_api.core.errors import ApplicationError
from amoeba_api.db.dependencies import get_session

logger = logging.getLogger(__name__)


bearer_scheme = HTTPBearer(auto_error=False)


def get_jwt_verifier(request: Request) -> JWTVerifier:
    return request.app.state.jwt_verifier


def get_token_claims(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
    verifier: Annotated[JWTVerifier, Depends(get_jwt_verifier)],
) -> TokenClaims:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise ApplicationError(
            status_code=401,
            problem_type="invalid-access-token",
            title="Authentication required",
            detail="A bearer access token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    claims = verifier.verify(credentials.credentials)
    if claims.client_id is not None:
        # Supabase gives an OAuth app's token the same reach as a sign-in.
        # Someone approved that app for the read-only connector, not for the
        # web API, where their write permissions would apply.
        raise ApplicationError(
            status_code=403,
            problem_type="connector-token-not-allowed",
            title="Connector token not allowed",
            detail="This token was issued to a connected app and only works with the Amoeba connector.",
        )
    return claims


async def _claim_invitation(
    session: AsyncSession, claims: TokenClaims
) -> Any | None:
    """Bind a Supabase identity to an invitation addressed to it.

    An invitation is a `user_profiles` row created by an administrator with an
    email and no `auth_user_id`. It becomes a usable account the first time the
    person signs in — this is that moment.

    Four conditions, and every one of them is load-bearing:

    * **The address must be verified by Supabase.** Matching on an unverified
      email would let anyone who signs up quoting someone else's address inherit
      that person's role and every permission attached to it. This is the whole
      security of the flow.
    * **Exactly one profile may match.** Duplicate profiles for one address are
      not hypothetical here — the Odoo import produced them — and picking one
      arbitrarily would hand out whichever role happened to sort first.
    * **The profile must be unclaimed.** `auth_user_id IS NULL` ensures a second
      Supabase account cannot take over a profile someone is already using.
    * **It must be invited or active.** An `invited` profile is an open
      invitation. An `active` profile with no identity yet is an owner made by
      `cli setup` or `create-owner`, who has been using Amoeba through the local
      MCP server and is now signing in to the web app for the first time. A
      `suspended` or `deactivated` profile is neither, and reactivating one by
      signing in would undo an administrator's decision.
    """
    if not claims.email or not claims.email_verified:
        return None

    candidates = (await session.execute(
        text("""
            SELECT id FROM amoeba.user_profiles
            WHERE lower(primary_email::text) = :email
              AND status IN ('invited', 'active')
              AND auth_user_id IS NULL
        """),
        {"email": claims.email},
    )).scalars().all()
    if len(candidates) != 1:
        if len(candidates) > 1:
            logger.warning(
                "Refusing to claim an invitation: %d profiles share that address",
                len(candidates),
                extra={"auth_user_id": str(claims.subject)},
            )
        return None

    profile_id = candidates[0]
    row = (await session.execute(
        text("""
            UPDATE amoeba.user_profiles
            SET auth_user_id = :subject, status = 'active',
                admitted_at = COALESCE(admitted_at, now())
            WHERE id = :profile_id
              AND status IN ('invited', 'active')
              AND auth_user_id IS NULL
            RETURNING id, auth_user_id, primary_email, display_name
        """),
        {"subject": claims.subject, "profile_id": profile_id},
    )).mappings().one_or_none()
    if row is None:
        # Someone else claimed it between the select and the update. The
        # predicate is repeated on the UPDATE for exactly this reason.
        return None

    # The invitation was to a business, not merely to Amoeba, so the membership
    # opens with the profile. Roles were attached when the invitation was made.
    await session.execute(
        text("""
            UPDATE amoeba.business_memberships
            SET status = 'active', joined_at = now(), updated_at = now()
            WHERE user_id = :profile_id AND status = 'invited'
        """),
        {"profile_id": profile_id},
    )
    await session.commit()
    logger.info(
        "Claimed an invitation for a newly verified identity",
        extra={"profile_id": str(profile_id)},
    )
    return row


async def get_principal(
    claims: Annotated[TokenClaims, Depends(get_token_claims)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Principal:
    return await principal_for_subject(
        session, subject=str(claims.subject), claims=claims
    )


async def principal_for_subject(
    session: AsyncSession, *, subject: str, claims: TokenClaims
) -> Principal:
    """The admitted person behind a verified token, outside a request.

    `get_principal` and the hosted connector both come through here, so a
    person is admitted, refused or bound to an invitation the same way whether
    they clicked in the web app or asked through Claude.
    """
    result = await session.execute(
        text(
            """
            SELECT id, auth_user_id, primary_email, display_name
            FROM amoeba.user_profiles
            WHERE auth_user_id = :subject
              AND status = 'active'
            """
        ),
        {"subject": subject},
    )
    row = result.mappings().one_or_none()
    if row is None:
        # No profile is bound to this identity yet. It may be someone signing in
        # for the first time against an invitation left for them.
        row = await _claim_invitation(session, claims)
    if row is None:
        raise ApplicationError(
            status_code=403,
            problem_type="amoeba-admission-required",
            title="Amoeba admission required",
            detail="This identity is not admitted to Amoeba.",
        )
    return Principal(
        profile_id=row["id"],
        auth_user_id=row["auth_user_id"],
        email=str(row["primary_email"]) if row["primary_email"] else None,
        display_name=row["display_name"],
    )
