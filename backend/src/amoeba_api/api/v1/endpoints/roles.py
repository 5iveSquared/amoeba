"""Administering what each role in a business may do.

Guarded by `memberships.manage` rather than a permission of its own. That is the
existing high-risk "decide who may do what here" grant, and splitting hairs
between administering members and administering their roles would mean inventing
a permission nobody holds in order to protect a screen that already requires one
nobody holds.

Which is a real bootstrap problem, not a hypothetical: on a business where no
role has been granted `memberships.manage`, nobody can open this screen. Breaking
that circle needs a grant made from outside the API — `amoeba-api
grant-role-permission` — deliberately a command run by whoever has database
access rather than a back door in the application.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    get_tenant_business_access,
    require_permission,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services import memberships as membership_service
from amoeba_api.services import role_permissions as service

router = APIRouter()

#: The permission that gates this screen. Named once so the two routes cannot
#: drift apart, which is the kind of divergence that turns a read-only view into
#: an unguarded editor.
MANAGE_PERMISSION = "memberships.manage"


class RolePermissionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The complete set the role should end up with. Anything currently granted
    #: and absent here is revoked — which is why this is a PUT. A caller that
    #: sends a partial list removes the rest, and that is the documented
    #: behaviour rather than a trap, because the alternative is an API where
    #: revoking requires a second call nobody remembers to make.
    permission_keys: list[str]


@router.get(
    "/businesses/{business_id}/roles",
    responses=problem_responses([403]),
    tags=["roles"],
)
async def get_role_matrix(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Every role, every permission, and which of them are granted."""
    await require_permission(
        access, MANAGE_PERMISSION, session, request.app.state.settings
    )
    return DataResponse(
        data=await service.get_role_matrix(session, business_id=access.business.id)
    )


@router.put(
    "/businesses/{business_id}/roles/{role_id}/permissions",
    responses=problem_responses([403, 404, 422]),
    tags=["roles"],
)
async def put_role_permissions(
    role_id: UUID,
    payload: RolePermissionUpdate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Replace a role's permissions with exactly the set given."""
    await require_permission(
        access, MANAGE_PERMISSION, session, request.app.state.settings
    )
    result = await service.set_role_permissions(
        session,
        business_id=access.business.id,
        role_id=role_id,
        permission_keys=payload.permission_keys,
    )
    await session.commit()
    return DataResponse(data={**result, "role_id": str(result["role_id"])})


# ── Members ───────────────────────────────────────────────────────────────────
#
# The other half of the same job, behind the same permission: role permissions
# decide what a role may do, these decide who holds one.


class MemberInvite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    display_name: str = ""
    role_id: UUID


class MemberRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role_id: UUID


class MemberStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: `active` reinstates, `suspended` pauses, `removed` retires. Removal keeps
    #: the row so the history of who could do what survives.
    status: str


@router.get(
    "/businesses/{business_id}/members",
    responses=problem_responses([403]),
    tags=["roles"],
)
async def list_members(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[dict]]:
    """Everyone attached to this business, in any state."""
    await require_permission(
        access, MANAGE_PERMISSION, session, request.app.state.settings
    )
    return DataResponse(
        data=await membership_service.list_members(session, business_id=access.business.id)
    )


@router.post(
    "/businesses/{business_id}/members",
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([403, 404, 409, 422]),
    tags=["roles"],
)
async def invite_member(
    payload: MemberInvite,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Invite someone by email, with the role they will hold.

    This creates nothing anyone can sign in with. Amoeba does not own login
    credentials — the invitation becomes an account the first time a Supabase
    identity with a matching *verified* address signs in.
    """
    await require_permission(
        access, MANAGE_PERMISSION, session, request.app.state.settings
    )
    result = await membership_service.invite_member(
        session,
        business_id=access.business.id,
        email=payload.email,
        display_name=payload.display_name,
        role_id=payload.role_id,
        invited_by_user_id=principal.profile_id,
    )
    await session.commit()
    return DataResponse(data={k: str(v) for k, v in result.items()})


@router.put(
    "/businesses/{business_id}/members/{membership_id}/role",
    responses=problem_responses([403, 404, 409]),
    tags=["roles"],
)
async def set_member_role(
    membership_id: UUID,
    payload: MemberRoleUpdate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Give a membership exactly one role, replacing whatever it had."""
    await require_permission(
        access, MANAGE_PERMISSION, session, request.app.state.settings
    )
    result = await membership_service.set_member_role(
        session,
        business_id=access.business.id,
        membership_id=membership_id,
        role_id=payload.role_id,
    )
    await session.commit()
    return DataResponse(data={k: str(v) for k, v in result.items()})


@router.put(
    "/businesses/{business_id}/members/{membership_id}/status",
    responses=problem_responses([403, 404, 409, 422]),
    tags=["roles"],
)
async def set_member_status(
    membership_id: UUID,
    payload: MemberStatusUpdate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Suspend, reinstate or remove a membership."""
    await require_permission(
        access, MANAGE_PERMISSION, session, request.app.state.settings
    )
    result = await membership_service.set_member_status(
        session,
        business_id=access.business.id,
        membership_id=membership_id,
        status=payload.status,
    )
    await session.commit()
    return DataResponse(data={k: str(v) for k, v in result.items()})
