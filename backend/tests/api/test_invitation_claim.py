"""Turning an invitation into a usable account on first sign-in.

An administrator creates a `user_profiles` row with an email and no
`auth_user_id`. The first time that person signs in through Supabase, the
identity is bound to the profile and both it and its memberships go active.

Most of these tests are about the cases where that must NOT happen. Claiming an
invitation grants whatever role the administrator attached to it, so a loose
match here is account takeover — someone signs up at Supabase quoting an address
they do not control and inherits an Owner role.
"""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.auth.claims import TokenClaims
from amoeba_api.auth.dependencies import _claim_invitation

BUSINESS = UUID("10000000-0000-0000-0000-0000000000d1")
INVITED_EMAIL = "newcomer@example.com"


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@pytest.fixture()
async def db(clean_database):
    with clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",
            (BUSINESS, "Invite Co LLC", "Invite Co", "invite-co"),
        )
    clean_database.commit()
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()


async def _invite(session, *, email: str | None = INVITED_EMAIL, status: str = "invited",
                  auth_user_id: UUID | None = None) -> UUID:
    profile_id = (await session.execute(
        text("""
            INSERT INTO amoeba.user_profiles
                (display_name, primary_email, status, auth_user_id)
            VALUES ('Newcomer', :email, :status, :auth)
            RETURNING id
        """),
        {"email": email, "status": status, "auth": auth_user_id},
    )).scalar_one()
    await session.execute(
        text("""
            INSERT INTO amoeba.business_memberships (business_id, user_id, status)
            VALUES (:bid, :uid, 'invited')
        """),
        {"bid": BUSINESS, "uid": profile_id},
    )
    await session.commit()
    return profile_id


def _claims(email: str | None, verified: bool, subject: UUID | None = None) -> TokenClaims:
    return TokenClaims(
        subject=subject or uuid4(), email=email, email_verified=verified
    )


# ── The one case that should work ─────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_verified_identity_claims_its_invitation(db) -> None:
    profile_id = await _invite(db)
    subject = uuid4()

    row = await _claim_invitation(db, _claims(INVITED_EMAIL, True, subject))

    assert row is not None
    assert row["id"] == profile_id
    assert row["auth_user_id"] == subject

    status = (await db.execute(
        text("SELECT status FROM amoeba.user_profiles WHERE id = :id"),
        {"id": profile_id},
    )).scalar_one()
    assert status == "active"


@pytest.mark.anyio
async def test_claiming_opens_the_membership_too(db) -> None:
    """The invitation was to a business, not merely to Amoeba.

    A profile that went active while its membership stayed `invited` would sign
    in successfully and then find nothing it was allowed to see.
    """
    profile_id = await _invite(db)

    await _claim_invitation(db, _claims(INVITED_EMAIL, True))

    membership = (await db.execute(
        text("SELECT status FROM amoeba.business_memberships WHERE user_id = :id"),
        {"id": profile_id},
    )).scalar_one()
    assert membership == "active"


# ── The refusals ──────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_an_unverified_address_claims_nothing(db) -> None:
    """The whole security of the flow.

    Without this, anyone who signs up at Supabase quoting an address they do not
    control inherits whatever role was waiting for its real owner.
    """
    profile_id = await _invite(db)

    assert await _claim_invitation(db, _claims(INVITED_EMAIL, False)) is None

    status = (await db.execute(
        text("SELECT status FROM amoeba.user_profiles WHERE id = :id"),
        {"id": profile_id},
    )).scalar_one()
    assert status == "invited"


@pytest.mark.anyio
async def test_a_token_with_no_address_claims_nothing(db) -> None:
    await _invite(db)
    assert await _claim_invitation(db, _claims(None, True)) is None


@pytest.mark.anyio
async def test_two_profiles_sharing_an_address_claim_nothing(db) -> None:
    """Duplicate profiles for one address are real here, not hypothetical — the
    Odoo import produced them. Picking one arbitrarily would hand out whichever
    role happened to sort first."""
    await _invite(db)
    await _invite(db)

    assert await _claim_invitation(db, _claims(INVITED_EMAIL, True)) is None

    still_invited = (await db.execute(
        text("SELECT count(*) FROM amoeba.user_profiles WHERE status = 'invited'")
    )).scalar_one()
    assert still_invited == 2


@pytest.mark.anyio
async def test_an_already_claimed_profile_is_not_rebound(db) -> None:
    """Otherwise a second Supabase account with the same address takes over an
    account someone is already using."""
    original = uuid4()
    await _invite(db, status="active", auth_user_id=original)

    assert await _claim_invitation(db, _claims(INVITED_EMAIL, True, uuid4())) is None

    bound = (await db.execute(
        text("SELECT auth_user_id FROM amoeba.user_profiles WHERE primary_email = :e"),
        {"e": INVITED_EMAIL},
    )).scalar_one()
    assert bound == original


# `removed` is a membership status, not a profile one — the profile
# constraint allows invited, active, suspended and deactivated.
@pytest.mark.parametrize("status", ["suspended", "deactivated"])
@pytest.mark.anyio
async def test_a_profile_that_is_not_an_open_invitation_is_left_alone(db, status) -> None:
    """Signing in must not undo an administrator's decision to close an account."""
    await _invite(db, status=status)

    assert await _claim_invitation(db, _claims(INVITED_EMAIL, True)) is None


@pytest.mark.anyio
async def test_a_different_address_claims_nothing(db) -> None:
    await _invite(db)
    assert await _claim_invitation(db, _claims("someone.else@example.com", True)) is None


@pytest.mark.anyio
async def test_the_match_ignores_case(db) -> None:
    """Supabase may present a different case than the invitation was typed in;
    an address is not case-sensitive and refusing on that would be a confusing
    dead end."""
    await _invite(db, email="Newcomer@Example.com")

    assert await _claim_invitation(db, _claims("newcomer@example.com", True)) is not None


# ── One lookup for requests and the connector ─────────────────────────────────


@pytest.mark.anyio
async def test_principal_for_subject_matches_get_principal(db) -> None:
    """The connector finds the same person a browser request would."""
    from amoeba_api.auth.dependencies import get_principal, principal_for_subject

    subject = uuid4()
    profile_id = await _invite(db, status="active", auth_user_id=subject)
    claims = _claims(INVITED_EMAIL, True, subject)

    via_connector = await principal_for_subject(db, subject=str(subject), claims=claims)
    via_request = await get_principal(claims, db)

    assert via_connector == via_request
    assert via_connector.profile_id == profile_id


@pytest.mark.anyio
async def test_principal_for_subject_refuses_inactive(db) -> None:
    from amoeba_api.auth.dependencies import principal_for_subject
    from amoeba_api.core.errors import ApplicationError

    subject = uuid4()
    await _invite(db, status="suspended", auth_user_id=subject)

    with pytest.raises(ApplicationError) as refused:
        await principal_for_subject(
            db, subject=str(subject), claims=_claims(INVITED_EMAIL, True, subject)
        )
    assert refused.value.problem_type == "amoeba-admission-required"


@pytest.mark.anyio
async def test_principal_for_subject_claims_invitation(db) -> None:
    from amoeba_api.auth.dependencies import principal_for_subject

    profile_id = await _invite(db)
    subject = uuid4()

    principal = await principal_for_subject(
        db, subject=str(subject), claims=_claims(INVITED_EMAIL, True, subject)
    )

    assert principal.profile_id == profile_id
    assert principal.auth_user_id == subject
