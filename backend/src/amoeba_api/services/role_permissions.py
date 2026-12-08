"""Reading and setting what each role in a business may do.

Since writes stopped being gated on the environment, this is the only thing
standing between a member and the books. It had no interface at all: the sole
code that had ever written a grant was `bootstrap-uat`, hardcoded to one
business and one role, so administering any other business meant a database
console.

Two properties shape the design.

**Setting a role's permissions is declarative.** The caller sends the complete
set the role should end up with, and this makes that true — granting what is
missing and revoking what is no longer listed. An additive API would mean the
only way to remove a permission is a second call nobody remembers to make, and
a permission left behind is the failure that matters here.

**Every role's grants are readable in one query.** An administrator deciding
whether Contractor should keep `accounting.write` needs to see the whole matrix,
not click through five roles assembling it from memory.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError

#: Risk levels in ascending order, so a role's ceiling can be compared with a
#: permission's level. `business_roles.risk_ceiling` has existed since the roles
#: table did and has never been enforced anywhere — this module reports when a
#: grant exceeds it rather than refusing, because the ceiling has been decorative
#: for long enough that enforcing it now would silently invalidate whatever
#: people already rely on. Reporting makes the intent visible and lets someone
#: decide; refusing would make a stored value that nobody has honoured suddenly
#: load-bearing.
_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}


def exceeds_ceiling(*, permission_risk: str, role_ceiling: str) -> bool:
    return _RISK_ORDER.get(permission_risk, 0) > _RISK_ORDER.get(role_ceiling, 0)


async def get_role_matrix(session: AsyncSession, *, business_id: UUID) -> dict[str, Any]:
    """Every role in this business, every permission, and which are granted."""
    roles = (await session.execute(text("""
        SELECT id, role_key, name, description, is_system, risk_ceiling
        FROM amoeba.business_roles
        WHERE business_id = :bid AND archived_at IS NULL
        ORDER BY
            -- System roles first and in a stable order, so the matrix does not
            -- reshuffle between visits and invite a misread.
            is_system DESC,
            CASE role_key
                WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 WHEN 'accountant' THEN 2
                WHEN 'member' THEN 3 WHEN 'contractor' THEN 4 ELSE 5
            END,
            name
    """), {"bid": business_id})).mappings().all()

    permissions = (await session.execute(text("""
        SELECT id, permission_key, module_key, description, risk_level
        FROM amoeba.permissions
        ORDER BY module_key, permission_key
    """))).mappings().all()

    granted = (await session.execute(text("""
        SELECT rp.role_id, p.permission_key
        FROM amoeba.role_permissions rp
        JOIN amoeba.permissions p ON p.id = rp.permission_id
        WHERE rp.business_id = :bid
    """), {"bid": business_id})).mappings().all()

    by_role: dict[str, list[str]] = {}
    for row in granted:
        by_role.setdefault(str(row["role_id"]), []).append(row["permission_key"])

    # How many people each role reaches. Removing a permission from a role
    # nobody holds is harmless; removing it from the role three people have is
    # the same click with a very different consequence.
    holders = (await session.execute(text("""
        SELECT mr.role_id, count(DISTINCT m.id) AS members
        FROM amoeba.membership_roles mr
        JOIN amoeba.business_memberships m
          ON m.id = mr.membership_id AND m.status = 'active'
        WHERE mr.business_id = :bid
        GROUP BY mr.role_id
    """), {"bid": business_id})).mappings().all()
    member_counts = {str(row["role_id"]): row["members"] for row in holders}

    return {
        "roles": [
            {
                **dict(role),
                "granted": sorted(by_role.get(str(role["id"]), [])),
                "member_count": member_counts.get(str(role["id"]), 0),
            }
            for role in roles
        ],
        "permissions": [dict(permission) for permission in permissions],
    }


async def set_role_permissions(
    session: AsyncSession,
    *,
    business_id: UUID,
    role_id: UUID,
    permission_keys: list[str],
) -> dict[str, Any]:
    """Make `permission_keys` the role's complete set. Returns what changed."""
    role = (await session.execute(text("""
        SELECT id, name, role_key, risk_ceiling
        FROM amoeba.business_roles
        WHERE business_id = :bid AND id = :rid AND archived_at IS NULL
    """), {"bid": business_id, "rid": role_id})).mappings().one_or_none()
    if role is None:
        raise ApplicationError(
            status_code=404,
            problem_type="role-not-found",
            title="Role not found",
            detail="That role does not exist in this business.",
        )

    requested = sorted(set(permission_keys))
    if requested:
        known = (await session.execute(text("""
            SELECT permission_key FROM amoeba.permissions
            WHERE permission_key = ANY(:keys)
        """), {"keys": requested})).scalars().all()
        unknown = sorted(set(requested) - set(known))
        if unknown:
            # A typo would otherwise be stored as "no permission", which reads
            # on screen as a deliberate denial rather than a mistake.
            raise ApplicationError(
                status_code=422,
                problem_type="unknown-permission",
                title="Unknown permission",
                detail=f"No such permission: {', '.join(unknown)}.",
            )

    before = set((await session.execute(text("""
        SELECT p.permission_key
        FROM amoeba.role_permissions rp
        JOIN amoeba.permissions p ON p.id = rp.permission_id
        WHERE rp.business_id = :bid AND rp.role_id = :rid
    """), {"bid": business_id, "rid": role_id})).scalars().all())

    await session.execute(text("""
        INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id)
        SELECT :bid, :rid, p.id FROM amoeba.permissions p
        WHERE p.permission_key = ANY(:keys)
        ON CONFLICT (business_id, role_id, permission_id) DO NOTHING
    """), {"bid": business_id, "rid": role_id, "keys": requested or [""]})

    await session.execute(text("""
        DELETE FROM amoeba.role_permissions rp
        USING amoeba.permissions p
        WHERE rp.business_id = :bid
          AND rp.role_id = :rid
          AND p.id = rp.permission_id
          AND p.permission_key <> ALL(:keys)
    """), {"bid": business_id, "rid": role_id, "keys": requested or [""]})

    after = set(requested)
    return {
        "role_id": role_id,
        "granted": sorted(after - before),
        "revoked": sorted(before - after),
        "unchanged": sorted(before & after),
    }
