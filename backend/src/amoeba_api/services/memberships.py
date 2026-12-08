"""Who belongs to a business, and what role they hold.

The other half of `role_permissions`: that decides what a role may do, this
decides who has it. Neither is useful alone — a permission matrix nobody is
attached to grants nothing, and a member with no role is admitted to a business
they cannot act in.

Inviting someone creates a profile and a membership in `invited` state with the
role already attached. Nothing can sign in with it: Amoeba does not own login
credentials, Supabase does, and the invitation only becomes an account when that
person signs in with a Supabase identity whose verified address matches — see
`auth/dependencies._claim_invitation`, which is where the security of this lives.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError


def _error(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(
        status_code=status_code, problem_type=kind, title=title, detail=detail
    )


#: Losing this permission entirely is not like losing any other. It is the one
#: that gates the screen you would use to grant it back, so a business with
#: nobody holding it can only be repaired from a database console.
MANAGE_PERMISSION = "memberships.manage"


async def _managers_after(
    session: AsyncSession,
    *,
    business_id: UUID,
    excluding_membership: UUID | None = None,
    with_role_override: tuple[UUID, UUID] | None = None,
) -> int:
    """How many active memberships would still hold MANAGE_PERMISSION.

    `with_role_override` is a `(membership_id, role_id)` pair applied on top of
    what is stored, so a role change can be evaluated before it is written.
    """
    rows = (await session.execute(text("""
        SELECT m.id AS membership_id, mr.role_id
        FROM amoeba.business_memberships m
        LEFT JOIN amoeba.membership_roles mr ON mr.membership_id = m.id
        WHERE m.business_id = :bid AND m.status = 'active'
    """), {"bid": business_id})).mappings().all()

    holders = (await session.execute(text("""
        SELECT rp.role_id
        FROM amoeba.role_permissions rp
        JOIN amoeba.permissions p ON p.id = rp.permission_id
        WHERE rp.business_id = :bid AND p.permission_key = :key
    """), {"bid": business_id, "key": MANAGE_PERMISSION})).scalars().all()
    managing_roles = {str(role_id) for role_id in holders}

    remaining = 0
    for row in rows:
        membership_id = row["membership_id"]
        if excluding_membership is not None and membership_id == excluding_membership:
            continue
        role_id = row["role_id"]
        if with_role_override is not None and membership_id == with_role_override[0]:
            role_id = with_role_override[1]
        if role_id is not None and str(role_id) in managing_roles:
            remaining += 1
    return remaining


def _lockout(detail: str) -> ApplicationError:
    return _error(
        "would-lock-out-administrators",
        "That would leave nobody able to manage this business",
        detail,
    )


async def list_members(session: AsyncSession, *, business_id: UUID) -> list[dict[str, Any]]:
    """Everyone attached to this business, whatever state they are in.

    Removed and suspended members are included rather than filtered out. A
    screen that shows only active people cannot answer "why can this person
    still not sign in", which is the question someone actually arrives with.
    """
    rows = (await session.execute(text("""
        SELECT m.id AS membership_id,
               m.status AS membership_status,
               m.joined_at,
               up.id AS profile_id,
               up.display_name,
               up.primary_email::text AS email,
               up.status AS profile_status,
               up.auth_user_id IS NOT NULL AS has_signed_in,
               r.id AS role_id,
               r.name AS role_name,
               r.role_key
        FROM amoeba.business_memberships m
        JOIN amoeba.user_profiles up ON up.id = m.user_id
        LEFT JOIN amoeba.membership_roles mr ON mr.membership_id = m.id
        LEFT JOIN amoeba.business_roles r ON r.id = mr.role_id
        WHERE m.business_id = :bid
        ORDER BY
            -- Active first: the people who can act come before the archive.
            CASE m.status WHEN 'active' THEN 0 WHEN 'invited' THEN 1
                          WHEN 'suspended' THEN 2 ELSE 3 END,
            lower(coalesce(up.primary_email::text, up.display_name))
    """), {"bid": business_id})).mappings().all()
    return [dict(row) for row in rows]


async def invite_member(
    session: AsyncSession,
    *,
    business_id: UUID,
    email: str,
    display_name: str,
    role_id: UUID,
    invited_by_user_id: UUID | None = None,
) -> dict[str, Any]:
    """Create a pending profile and membership carrying `role_id`."""
    address = email.strip().lower()
    if not address or "@" not in address:
        raise _error(
            "invalid-email", "That is not an email address",
            "An invitation is matched to a Supabase identity by address, so it "
            "needs a real one.", 422,
        )

    role = (await session.execute(text("""
        SELECT id, name FROM amoeba.business_roles
        WHERE business_id = :bid AND id = :rid AND archived_at IS NULL
    """), {"bid": business_id, "rid": role_id})).mappings().one_or_none()
    if role is None:
        raise _error(
            "role-not-found", "Role not found",
            "That role does not exist in this business.", 404,
        )

    # Someone already attached to this business is not invited again. Doing so
    # would create a second profile for one address, and two profiles sharing an
    # address is precisely what stops an invitation from ever being claimed.
    existing = (await session.execute(text("""
        SELECT m.status FROM amoeba.business_memberships m
        JOIN amoeba.user_profiles up ON up.id = m.user_id
        WHERE m.business_id = :bid
          AND lower(up.primary_email::text) = :email
          AND m.status <> 'removed'
    """), {"bid": business_id, "email": address})).scalar_one_or_none()
    if existing is not None:
        raise _error(
            "already-a-member",
            "That person is already here",
            f"{address} already has a {existing} membership in this business. "
            "Change their role or reinstate them instead of inviting again.",
        )

    profile_id = (await session.execute(text("""
        INSERT INTO amoeba.user_profiles (display_name, primary_email, status)
        VALUES (:name, :email, 'invited')
        RETURNING id
    """), {"name": display_name.strip() or address, "email": address})).scalar_one()

    membership_id = (await session.execute(text("""
        INSERT INTO amoeba.business_memberships
            (business_id, user_id, status, invited_by_user_id)
        VALUES (:bid, :uid, 'invited', :invited_by)
        RETURNING id
    """), {
        "bid": business_id, "uid": profile_id, "invited_by": invited_by_user_id,
    })).scalar_one()

    await session.execute(text("""
        INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id)
        VALUES (:bid, :mid, :rid)
    """), {"bid": business_id, "mid": membership_id, "rid": role_id})

    return {
        "membership_id": membership_id,
        "profile_id": profile_id,
        "email": address,
        "role_name": role["name"],
        "status": "invited",
    }


async def set_member_role(
    session: AsyncSession, *, business_id: UUID, membership_id: UUID, role_id: UUID
) -> dict[str, Any]:
    """Give a membership exactly one role, replacing whatever it had.

    One role per membership on purpose. Two would make "what can this person do"
    a union of permission sets that nobody reads before clicking, and the screen
    could not honestly answer the question it exists to answer.
    """
    membership = (await session.execute(text("""
        SELECT id FROM amoeba.business_memberships
        WHERE business_id = :bid AND id = :mid
    """), {"bid": business_id, "mid": membership_id})).scalar_one_or_none()
    if membership is None:
        raise _error(
            "membership-not-found", "Member not found",
            "That person is not attached to this business.", 404,
        )

    role = (await session.execute(text("""
        SELECT name FROM amoeba.business_roles
        WHERE business_id = :bid AND id = :rid AND archived_at IS NULL
    """), {"bid": business_id, "rid": role_id})).scalar_one_or_none()
    if role is None:
        raise _error(
            "role-not-found", "Role not found",
            "That role does not exist in this business.", 404,
        )

    if await _managers_after(
        session,
        business_id=business_id,
        with_role_override=(membership_id, role_id),
    ) == 0:
        raise _lockout(
            "Moving this person to that role would leave no active member "
            f"holding {MANAGE_PERMISSION}, and that is the permission needed to "
            "grant it back. Give someone else a role that has it first."
        )

    await session.execute(text("""
        DELETE FROM amoeba.membership_roles
        WHERE business_id = :bid AND membership_id = :mid
    """), {"bid": business_id, "mid": membership_id})
    await session.execute(text("""
        INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id)
        VALUES (:bid, :mid, :rid)
    """), {"bid": business_id, "mid": membership_id, "rid": role_id})

    return {"membership_id": membership_id, "role_name": role}


async def set_member_status(
    session: AsyncSession, *, business_id: UUID, membership_id: UUID, status: str
) -> dict[str, Any]:
    """Suspend, reinstate or remove a membership."""
    if status not in {"active", "suspended", "removed"}:
        raise _error(
            "invalid-status", "Unknown status",
            "A membership can be active, suspended or removed.", 422,
        )

    if status != "active" and await _managers_after(
        session, business_id=business_id, excluding_membership=membership_id
    ) == 0:
        raise _lockout(
            f"They are the last active member holding {MANAGE_PERMISSION}. "
            "Give someone else a role that has it before removing them."
        )

    row = (await session.execute(text("""
        UPDATE amoeba.business_memberships
        SET status = :status,
            removed_at = CASE WHEN :status = 'removed' THEN now() ELSE NULL END,
            updated_at = now()
        WHERE business_id = :bid AND id = :mid
        RETURNING id, status
    """), {"bid": business_id, "mid": membership_id, "status": status})).mappings().one_or_none()
    if row is None:
        raise _error(
            "membership-not-found", "Member not found",
            "That person is not attached to this business.", 404,
        )
    return dict(row)
