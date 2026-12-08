from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.businesses import BusinessRead


@dataclass(frozen=True)
class BusinessAccess:
    membership_id: UUID
    business: BusinessRead


ACTIVE_BUSINESS_ACCESS_SQL = text(
    """
    SELECT
        membership_id,
        business_id AS id,
        legal_name,
        display_name,
        slug,
        business_type,
        country_code,
        timezone,
        base_currency,
        status
    FROM amoeba.authorized_business_directory(:user_id, :business_id)
    """
)


EFFECTIVE_PERMISSION_SQL = text(
    """
    SELECT EXISTS (
        SELECT 1
        FROM amoeba.business_memberships AS membership
        JOIN amoeba.membership_roles AS membership_role
          ON membership_role.business_id = membership.business_id
         AND membership_role.membership_id = membership.id
        JOIN amoeba.business_roles AS role
          ON role.business_id = membership_role.business_id
         AND role.id = membership_role.role_id
        JOIN amoeba.role_permissions AS role_permission
          ON role_permission.business_id = membership_role.business_id
         AND role_permission.role_id = membership_role.role_id
        JOIN amoeba.permissions AS permission
          ON permission.id = role_permission.permission_id
        WHERE membership.id = :membership_id
          AND membership.business_id = :business_id
          AND membership.status = 'active'
          AND membership.archived_at IS NULL
          AND role.archived_at IS NULL
          AND permission.permission_key = :permission_key
    )
    """
)


def _business_access(row) -> BusinessAccess:
    return BusinessAccess(
        membership_id=row["membership_id"],
        business=BusinessRead(
            id=row["id"],
            legal_name=row["legal_name"],
            display_name=row["display_name"],
            slug=str(row["slug"]),
            business_type=row["business_type"],
            country_code=row["country_code"],
            timezone=row["timezone"],
            base_currency=row["base_currency"],
            status=row["status"],
        ),
    )


async def list_active_business_accesses(
    session: AsyncSession,
    principal: Principal,
) -> list[BusinessAccess]:
    result = await session.execute(
        ACTIVE_BUSINESS_ACCESS_SQL,
        {"user_id": principal.profile_id, "business_id": None},
    )
    return [_business_access(row) for row in result.mappings().all()]


async def authorize_business_access(
    session: AsyncSession,
    principal: Principal,
    business_id: UUID,
) -> BusinessAccess:
    result = await session.execute(
        ACTIVE_BUSINESS_ACCESS_SQL,
        {"user_id": principal.profile_id, "business_id": business_id},
    )
    row = result.mappings().one_or_none()
    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="business-not-found",
            title="Business not found",
            detail="The business does not exist or is not available to this user.",
        )
    return _business_access(row)


async def establish_tenant_context(
    session: AsyncSession,
    business_id: UUID,
) -> None:
    await session.execute(
        text("SELECT set_config('app.business_id', :business_id, true)"),
        {"business_id": str(business_id)},
    )
    await session.execute(text("SET LOCAL ROLE amoeba_app"))


async def establish_worker_context(session: AsyncSession) -> None:
    """Assume the worker role for authenticated cross-tenant jobs.

    Only machine-authenticated scheduler and Pub/Sub paths use this context.
    User requests must use :func:`establish_tenant_context` instead.
    """
    await session.execute(text("RESET app.business_id"))
    await session.execute(text("SET LOCAL ROLE amoeba_worker"))


async def get_business_access(
    business_id: UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BusinessAccess:
    return await authorize_business_access(session, principal, business_id)


async def get_tenant_business_access(
    access: Annotated[BusinessAccess, Depends(get_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BusinessAccess:
    await establish_tenant_context(session, access.business.id)
    return access


def permission_denied() -> ApplicationError:
    """The one 403 every permission check answers with."""
    return ApplicationError(
        status_code=403,
        problem_type="permission-denied",
        title="Permission denied",
        detail="The active membership does not have the required permission.",
    )


async def require_permission(
    access: BusinessAccess,
    permission_key: str,
    session: AsyncSession,
    settings: Settings,
) -> BusinessAccess:
    """Allow a write when the active membership holds `permission_key`.

    This used to be `require_permission`, and it refused every write unless the
    environment was `local` or `test` *and* the business was the single
    configured UAT business. That was the right rail while Amoeba could not be
    trusted with real books, but it meant a deployed instance was read-only:
    fifty-one endpoints returned 403 in staging and production, whatever the
    caller was entitled to do.

    What decides now is the permission system that was underneath it all along —
    membership → role → permission, scoped to the business and requiring an
    active membership. Removing the environment check does not open anything by
    itself: a role with no permissions attached still grants nothing, so a
    business nobody has provisioned stays exactly as writable as it was
    yesterday, which is to say not at all.

    `settings` is retained deliberately. It is unused today, and every caller
    already passes it; a permission decision that later needs to know about the
    environment — a break-glass switch, a read-only maintenance mode — should
    not have to thread a new argument through fifty-one call sites to get it.
    """
    has_permission = (
        await session.execute(
            EFFECTIVE_PERMISSION_SQL,
            {
                "business_id": access.business.id,
                "membership_id": access.membership_id,
                "permission_key": permission_key,
            },
        )
    ).scalar_one()
    if not has_permission:
        raise permission_denied()
    return access


async def has_permission(
    access: BusinessAccess,
    permission_key: str,
    session: AsyncSession,
    settings: Settings,
) -> bool:
    """The same decision as `require_permission`, without raising.

    Read models use this to decide whether to offer an action. It must stay in
    lockstep with the raising version or the screen shows a button that the API
    then refuses — or worse, hides one the caller was entitled to press.
    """
    return bool(
        (
            await session.execute(
                EFFECTIVE_PERMISSION_SQL,
                {
                    "business_id": access.business.id,
                    "membership_id": access.membership_id,
                    "permission_key": permission_key,
                },
            )
        ).scalar_one()
    )


#: The permission that governs deployment-wide settings, the scheduled-job
#: switches among them. Not scoped to any business.
DEPLOYMENT_CONFIGURE_PERMISSION = "deployment.configure"


def no_membership() -> ApplicationError:
    """The same problem `authorize_business_access` raises, for the same reason.

    A deployment-wide route is not public: someone with no active membership
    has no business knowing what this installation is missing or running.
    """
    return ApplicationError(
        status_code=404,
        problem_type="business-not-found",
        title="Business not found",
        detail="This user has no active business membership.",
    )


async def _holds_in_its_own_business(
    session: AsyncSession,
    access: BusinessAccess,
    permission_key: str,
    settings: Settings,
) -> bool:
    """`has_permission`, asked under the membership's *own* tenant context.

    The membership → role → permission tables are tenant-scoped by RLS. A
    caller that has already set the tenant context to business A (every route
    behind `get_tenant_business_access` has, before its body runs) cannot see
    a role granted in business B — so "does this person hold
    `deployment.configure` anywhere?" answered no for an admin whose grant
    lives in B while they looked at A's Automations screen, and the one person
    who could use the switches was shown them disabled.

    So each membership is checked as its own business, inside a savepoint that
    is rolled back afterwards. `set_config(..., true)` and `SET LOCAL ROLE` are
    undone by a rollback to savepoint, so whatever context the caller had —
    A's, the worker's, or none — is exactly what it has again, and this works
    the same whichever order a route asks things in.

    Only the caller's own memberships ever reach here (from the SECURITY
    DEFINER directory), so setting a business's context is no wider than what
    `get_tenant_business_access` would do for the same person.
    """
    savepoint = await session.begin_nested()
    try:
        await establish_tenant_context(session, access.business.id)
        return await has_permission(access, permission_key, session, settings)
    finally:
        await savepoint.rollback()


async def _configuring_access_or_none(
    session: AsyncSession,
    principal: Principal,
    settings: Settings,
    accesses: list[BusinessAccess],
) -> BusinessAccess | None:
    for access in accesses:
        if await _holds_in_its_own_business(
            session, access, DEPLOYMENT_CONFIGURE_PERMISSION, settings
        ):
            return access
    return None


async def configuring_access(
    session: AsyncSession,
    principal: Principal,
    settings: Settings,
) -> BusinessAccess:
    """The caller's membership that holds `deployment.configure`, or a refusal.

    Every other write in Amoeba is scoped to one business and asks
    `require_permission` about that membership. A deployment setting — a Setup
    value, a scheduled job's switch — is not scoped to anything, so the
    question is whether *any* of the caller's memberships carries the
    permission. In a self-hosted instance with one business those are the same
    question. The membership returned is where an audit event is recorded.

    404 with no active membership at all (as `authorize_business_access`
    answers), 403 when none of them holds the permission.
    """
    accesses = await list_active_business_accesses(session, principal)
    if not accesses:
        raise no_membership()
    found = await _configuring_access_or_none(session, principal, settings, accesses)
    if found is not None:
        return found
    # The body every other refused write answers with, so the two cannot drift.
    raise permission_denied()


async def holds_configure_permission(
    session: AsyncSession,
    principal: Principal,
    settings: Settings,
) -> bool:
    """The non-raising twin of `configuring_access`.

    Read models use it to decide whether to offer the switch, so it must give
    the answer the write routes will: same memberships, same per-business
    check, whatever tenant context the caller has already set.
    """
    accesses = await list_active_business_accesses(session, principal)
    return (
        await _configuring_access_or_none(session, principal, settings, accesses)
    ) is not None
