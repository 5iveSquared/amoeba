"""The controls for Amoeba's scheduled jobs: switch one on or off, or run it now.

Until these existed the Automations screen could only report. A job that had
never run — Gmail's inbox sweep, for forty days — could be seen not running and
nothing could be done about it from inside Amoeba, and payment reminders could
not be held back short of never creating their Cloud Scheduler job
(docs/features/scheduled-job-controls.md).

**Install-wide, so the permission is too.** One sweep scans every business's
mailbox, so a job's switch is one switch for the whole deployment, and these
paths carry no `business_id`. They take `deployment.configure` held in *any* of
the caller's memberships (`configuring_access`, shared with the Setup screen);
the membership that holds it is where the audit event is recorded.

**Run now is synchronous.** It runs the job's own body within the job's own
budget and answers with what it did, because a person who pressed a button
wants the result, and a background run would need a second way to find out
how it went. It is refused with 409 while the job is off or while any instance
holds the job's lock.

**Payment reminders preview first.** Without `confirm` the run route answers
with who would be emailed and does nothing — allowed while the job is off,
because that is when someone deciding to switch it on needs the list. Only
`confirm: true` with the preview's `preview_token` sends, and only if the
reminders due now are still the ones listed (409 `reminders-changed`
otherwise). An email to a customer cannot be unsent, and "Run now" must not be
the moment the person discovers who the job writes to.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import configuring_access, establish_tenant_context
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database, get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services import scheduled_job_settings

router = APIRouter()


class JobSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    #: The `version` the screen read. 0 for a job nobody has switched yet,
    #: which is what the overview reports for one still on its default.
    expected_version: int = Field(ge=0)


class JobControl(BaseModel):
    """One job's switch as it now stands."""

    job_key: str
    enabled: bool
    version: int
    changed_at: datetime | None
    #: The user who last moved it; null while it is on its default.
    changed_by: UUID | None


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Only payment reminders read this. Without it they answer with a preview
    #: of who would be emailed; with it, they send.
    confirm: bool = False
    #: The `preview_token` that preview answered with. Required with
    #: `confirm`: the send goes ahead only if the reminders due now are the
    #: ones the preview listed.
    preview_token: str | None = Field(default=None, min_length=1, max_length=128)


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


@router.patch(
    "/scheduled-jobs/{job_key}",
    response_model=DataResponse[JobControl],
    responses=problem_responses([403, 404, 409, 422]),
    tags=["automations"],
)
async def patch_scheduled_job(
    job_key: str,
    payload: JobSwitch,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[JobControl]:
    """Switch a job on or off, for every mechanism that drives it.

    Takes effect on the next call: a Cloud Scheduler request answers "paused",
    the in-app scheduler skips it, and Run now is refused. A run already in
    progress finishes.
    """
    access = await configuring_access(session, principal, request.app.state.settings)
    # The request role writes the switch (0063 admits `amoeba_app`, never the
    # worker), and the audit event lands in the configuring membership's books.
    await establish_tenant_context(session, access.business.id)
    setting = await scheduled_job_settings.switch(
        session,
        business_id=access.business.id,
        principal=principal,
        job_key=job_key,
        enabled=payload.enabled,
        expected_version=payload.expected_version,
        request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(
        data=JobControl(
            job_key=setting.job_key,
            enabled=setting.enabled,
            version=setting.version,
            changed_at=setting.changed_at,
            changed_by=setting.changed_by,
        )
    )


@router.post(
    "/scheduled-jobs/{job_key}/run",
    response_model=DataResponse[dict],
    responses=problem_responses([403, 404, 409, 422, 500]),
    tags=["automations"],
)
async def run_scheduled_job(
    job_key: str,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    database: Annotated[Database, Depends(get_database)],
    payload: RunRequest | None = None,
) -> DataResponse[dict]:
    """Run a job now and answer with what it did.

    `{"ran": true, "summary": {...}, "result": {...}}`, where `result` is the
    job's own payload — what its scheduled route answers — and `summary` the
    counts the heartbeat recorded. Payment reminders also carry `sent`, the
    reminders that went out; without `confirm` they answer
    `{"preview": true, "would_send": [...], "preview_token": "..."}` instead
    and send nothing, even while the job is off.
    """
    settings = request.app.state.settings
    await configuring_access(session, principal, settings)
    # Released before the run: the job opens its own sessions, and a run can
    # take minutes. Holding this one idle-in-transaction meanwhile would pin a
    # pooled connection to no purpose.
    await session.rollback()
    data = await scheduled_job_settings.run_now(
        job_key=job_key,
        actor_id=principal.profile_id,
        session_factory=database.session_factory,
        settings=settings,
        confirm=bool(payload and payload.confirm),
        preview_token=payload.preview_token if payload else None,
    )
    return DataResponse(data=data)
