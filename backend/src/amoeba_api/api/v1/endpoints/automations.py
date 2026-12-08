"""Routes for the Amoeba automations domain.

One route, and it only reads. Automations is a report on machinery that already
exists — scheduled routes, event triggers, the agent task queue, promoted rules
— so there is nothing here to create, enable or run, and deliberately no
trigger/condition/action builder: Amoeba's automation is its agents, not a
workflow editor. (0018's `automations` scaffold is empty and unwritten; this
screen does not present it as anything.)

Membership is enough to see it. Everything it returns is a fact about the
business's own automation that a member can already reach some other way, one
screen at a time; the point is that nobody could see all of it at once, which
is how Gmail sync stopped for forty days unnoticed.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    get_tenant_business_access,
    holds_configure_permission,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services import automations

router = APIRouter()


@router.get(
    "/businesses/{business_id}/automations",
    responses=problem_responses([404]),
    tags=["automations"],
)
async def get_automations(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """What automation should be running for this business, and what it did.

    Scheduled jobs with their real last run (or the fact that there has never
    been one), the four event triggers with what they queued, the task queue by
    status with its failures, the standing permissions somebody granted, and
    how far behind the Gmail watermark is.
    """
    data = await automations.overview(
        session,
        business_id=access.business.id,
        settings=request.app.state.settings,
        can_control=await holds_configure_permission(
            session, principal, request.app.state.settings
        ),
    )
    return DataResponse(data=data)
