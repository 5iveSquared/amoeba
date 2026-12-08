"""Routes for the agent task queue.

Reading the queue takes membership, like the rest of the agent area; cancelling
a task takes `agents.configure`, the permission for deciding what agents do.

`POST /scheduler/agent-tasks/run` is the machine half: Cloud Scheduler calls it
with the same shared scheduler token as the Gmail jobs (`connectors._scheduler_auth`
— fail closed when unset, constant-time compare when set). It runs the event
sweeps, then the due tasks, within a time and count budget per call.
"""

import logging
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    get_tenant_business_access,
    has_permission,
    require_permission,
)
from amoeba_api.api.v1.endpoints.connectors import _not_run, _scheduler_auth
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database, get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services import agent_tasks, scheduled_job_settings, scheduled_work

logger = logging.getLogger(__name__)
router = APIRouter()

CONFIGURE_PERMISSION = "agents.configure"

TaskStatus = Literal["queued", "running", "waiting", "completed", "failed", "skipped", "cancelled"]

#: Per scheduler call. The time budget is checked before each task starts, so a
#: call can run past it by one agent run; the scheduler job's attempt deadline
#: (and the service's request timeout) must allow for that.
#:
#: The two defaults live in `services/scheduled_work.py`, because the in-app
#: scheduler runs this same job and a loop picking its own numbers would make
#: "a task-runner invocation" mean two different things. The maximums stay
#: here: they are what this route will accept from a caller.
DEFAULT_TASK_LIMIT = scheduled_work.DEFAULT_TASK_LIMIT
MAX_TASK_LIMIT = 200
DEFAULT_TIME_BUDGET_SECONDS = scheduled_work.DEFAULT_TIME_BUDGET_SECONDS
MAX_TIME_BUDGET_SECONDS = 840


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


@router.get(
    "/businesses/{business_id}/agent-tasks",
    responses=problem_responses([422]),
    tags=["agents"],
)
async def list_agent_tasks(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    status: Annotated[TaskStatus | None, Query()] = None,
    agent_key: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    before: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int | None, Query(ge=1, le=200)] = None,
) -> DataResponse[dict]:
    """The business's agent tasks, newest first. Page with `before=<next_before>`."""
    data = await agent_tasks.list_tasks(
        session,
        business_id=access.business.id,
        status=status,
        agent_key=agent_key,
        before=before,
        limit=limit,
    )
    data["can_cancel"] = await has_permission(
        access, CONFIGURE_PERMISSION, session, request.app.state.settings
    )
    return DataResponse(data=data)


@router.post(
    "/businesses/{business_id}/agent-tasks/{task_id}/cancel",
    responses=problem_responses([403, 404, 409]),
    tags=["agents"],
)
async def cancel_agent_task(
    task_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Cancel a queued or waiting task. Audited."""
    await require_permission(access, CONFIGURE_PERMISSION, session, request.app.state.settings)
    data = await agent_tasks.cancel_task(
        session,
        business_id=access.business.id,
        task_id=task_id,
        principal=principal,
        request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(data=data)


@router.post(
    "/scheduler/agent-tasks/run",
    response_model=DataResponse[dict],
    tags=["agents"],
    include_in_schema=False,
)
async def run_agent_tasks(
    database: Annotated[Database, Depends(get_database)],
    _auth: None = Depends(_scheduler_auth),
    limit: Annotated[int, Query(ge=1, le=MAX_TASK_LIMIT)] = DEFAULT_TASK_LIMIT,
    time_budget_seconds: Annotated[
        int, Query(ge=1, le=MAX_TIME_BUDGET_SECONDS)
    ] = DEFAULT_TIME_BUDGET_SECONDS,
) -> DataResponse[dict] | JSONResponse:
    """Run the event sweeps, then up to `limit` due tasks.

    Each business's sweep and each task is its own transaction, so this route
    holds no transaction of its own and a failure anywhere is reported, not
    raised: a scheduler that sees a 500 retries the whole call, which would
    re-run work that had already succeeded.
    """
    async with scheduled_job_settings.scheduled_route(
        database.session_factory, "agent_tasks_run"
    ) as not_run:
        if not_run is not None:
            return _not_run(not_run)
        data = await scheduled_work.run_agent_tasks(
            session_factory=database.session_factory,
            limit=limit,
            time_budget_seconds=time_budget_seconds,
        )
    return DataResponse(data=data)
