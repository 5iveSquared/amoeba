"""Routes for the Amoeba agents domain.

Reading an agent, its runs and the AI budget takes membership, like any other
read here. Changing what an agent may do — grants, status, risk ceiling — or
how much the business will spend takes `agents.configure`, the existing
high-risk permission for exactly this.

System agents are created lazily: the roster and detail routes call
`ensure_system_agents` first, so a business sees its agents the first time it
looks, with no setup step.

Every response is built *before* the commit. The tenant context (`SET LOCAL
ROLE amoeba_app`, `app.business_id`) is transaction-scoped, so a read after
commit would run outside it.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    get_tenant_business_access,
    has_permission,
    require_permission,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services.agent_runtime import admin
from amoeba_api.services.agent_runtime.system_agents import ensure_system_agents

router = APIRouter()

#: Named once so the write routes cannot drift apart.
CONFIGURE_PERMISSION = "agents.configure"


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


class GrantInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_key: str
    max_risk_level: Literal["low", "medium", "high"]


class GrantsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The complete set the agent should end up with. Anything currently
    #: granted and absent here is revoked — the same declarative PUT as role
    #: permissions, for the same reason.
    grants: list[GrantInput]


class AgentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "paused"] | None = None
    risk_ceiling: Literal["low", "medium", "high"] | None = None


class BudgetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Dollars, sent as a string ("75.00"). Never a float.
    monthly_cap: Decimal = Field(ge=0, max_digits=14, decimal_places=2)


async def _can_configure(access: BusinessAccess, session: AsyncSession, request: Request) -> bool:
    return await has_permission(access, CONFIGURE_PERMISSION, session, request.app.state.settings)


async def _detail(
    request: Request, access: BusinessAccess, session: AsyncSession, agent_key: str
) -> dict:
    return await admin.agent_detail(
        session,
        business_id=access.business.id,
        agent_key=agent_key,
        can_configure=await _can_configure(access, session, request),
    )


@router.get("/businesses/{business_id}/agents", tags=["agents"])
async def list_agents(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[dict]]:
    """Every agent in this business, with 30-day activity and spend."""
    await ensure_system_agents(session, business_id=access.business.id)
    data = await admin.list_agents(session, business_id=access.business.id)
    await session.commit()
    return DataResponse(data=data)


@router.get(
    "/businesses/{business_id}/agents/{agent_key}",
    responses=problem_responses([404]),
    tags=["agents"],
)
async def get_agent(
    agent_key: str,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """One agent: its active version, grants, and the tools it could be given."""
    await ensure_system_agents(session, business_id=access.business.id)
    data = await _detail(request, access, session, agent_key)
    await session.commit()
    return DataResponse(data=data)


@router.patch(
    "/businesses/{business_id}/agents/{agent_key}",
    responses=problem_responses([403, 404, 422]),
    tags=["agents"],
)
async def patch_agent(
    agent_key: str,
    payload: AgentUpdate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Pause or resume an agent, or change its risk ceiling."""
    await require_permission(access, CONFIGURE_PERMISSION, session, request.app.state.settings)
    await admin.update_agent(
        session,
        business_id=access.business.id,
        agent_key=agent_key,
        status=payload.status,
        risk_ceiling=payload.risk_ceiling,
        principal=principal,
        request_id=_request_id(request),
    )
    data = await _detail(request, access, session, agent_key)
    await session.commit()
    return DataResponse(data=data)


@router.put(
    "/businesses/{business_id}/agents/{agent_key}/grants",
    responses=problem_responses([403, 404, 422]),
    tags=["agents"],
)
async def put_agent_grants(
    agent_key: str,
    payload: GrantsUpdate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Replace an agent's tool grants with exactly the set given."""
    await require_permission(access, CONFIGURE_PERMISSION, session, request.app.state.settings)
    await admin.set_grants(
        session,
        business_id=access.business.id,
        agent_key=agent_key,
        grants=[grant.model_dump() for grant in payload.grants],
        principal=principal,
        request_id=_request_id(request),
    )
    data = await _detail(request, access, session, agent_key)
    await session.commit()
    return DataResponse(data=data)


@router.get(
    "/businesses/{business_id}/agents/{agent_key}/runs",
    responses=problem_responses([404]),
    tags=["agents"],
)
async def list_agent_runs(
    agent_key: str,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    before: Annotated[datetime | None, Query()] = None,
) -> DataResponse[dict]:
    """This agent's runs, newest first. Page with `before=<next_before>`."""
    return DataResponse(
        data=await admin.list_runs(
            session,
            business_id=access.business.id,
            agent_key=agent_key,
            limit=limit,
            before=before,
        )
    )


@router.get(
    "/businesses/{business_id}/agent-runs/{run_id}",
    responses=problem_responses([404]),
    tags=["agents"],
)
async def get_agent_run(
    run_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """One run and every step it took, in order. A run made on someone's behalf is theirs alone."""
    return DataResponse(
        data=await admin.run_detail(
            session,
            business_id=access.business.id,
            run_id=run_id,
            viewer_user_id=principal.profile_id,
        )
    )


@router.get("/businesses/{business_id}/ai-budget", tags=["agents"])
async def get_ai_budget(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """The monthly AI spend cap and what has been spent against it."""
    return DataResponse(
        data=await admin.budget_view(
            session,
            business_id=access.business.id,
            can_configure=await _can_configure(access, session, request),
        )
    )


@router.put(
    "/businesses/{business_id}/ai-budget",
    responses=problem_responses([403, 422]),
    tags=["agents"],
)
async def put_ai_budget(
    payload: BudgetUpdate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Set the monthly AI spend cap."""
    await require_permission(access, CONFIGURE_PERMISSION, session, request.app.state.settings)
    await admin.set_budget(
        session,
        business_id=access.business.id,
        monthly_cap=payload.monthly_cap,
        principal=principal,
        request_id=_request_id(request),
    )
    data = await admin.budget_view(session, business_id=access.business.id, can_configure=True)
    await session.commit()
    return DataResponse(data=data)
