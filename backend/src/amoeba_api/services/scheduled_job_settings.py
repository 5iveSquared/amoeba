"""Install-wide on/off switches for the scheduled jobs.

One switch per job in `scheduled_jobs.SCHEDULED_JOBS`, stored on
`amoeba.scheduled_job_settings`. A job with no row takes its default from
`DEFAULT_ENABLED`; version 0 means "no row yet", and the first write inserts
version 1.

Nothing here commits except `run_now`, which runs a job on sessions of its
own. Everything else leaves the transaction to the caller.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal
from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import scheduled_jobs
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.scheduled_jobs import SCHEDULED_JOBS

logger = logging.getLogger(__name__)

#: The one job whose Run now previews before it acts: it emails customers.
REMINDERS_JOB = "gmail_send_reminders"

#: What a job does when nobody has decided. Payment reminders go to real
#: customers, so they are opt-in; the other three are plumbing that has to run
#: for the product to work.
DEFAULT_ENABLED: dict[str, bool] = {
    "gmail_scan_all": True,
    "agent_tasks_run": True,
    "gmail_renew_watches": True,
    "gmail_send_reminders": False,
}


@dataclass(frozen=True)
class JobSetting:
    job_key: str
    enabled: bool
    #: 0 when there is no row and `enabled` is the default.
    version: int
    changed_at: datetime | None
    changed_by: UUID | None


def _default(job_key: str) -> JobSetting:
    return JobSetting(
        job_key=job_key,
        enabled=DEFAULT_ENABLED.get(job_key, True),
        version=0,
        changed_at=None,
        changed_by=None,
    )


def _from_row(row) -> JobSetting:  # noqa: ANN001 - SQLAlchemy Row
    return JobSetting(
        job_key=row.job_key,
        enabled=row.enabled,
        version=row.version,
        changed_at=row.updated_at,
        changed_by=row.updated_by,
    )


async def all_settings(session: AsyncSession) -> dict[str, JobSetting]:
    """One entry per registry job, defaults filled in where there is no row."""
    rows = await session.execute(
        text(
            "SELECT job_key, enabled, version, updated_at, updated_by "
            "FROM amoeba.scheduled_job_settings"
        )
    )
    stored = {row.job_key: _from_row(row) for row in rows}
    return {job.key: stored.get(job.key) or _default(job.key) for job in SCHEDULED_JOBS}


async def is_enabled(session: AsyncSession, job_key: str) -> bool:
    row = (
        await session.execute(
            text("SELECT enabled FROM amoeba.scheduled_job_settings WHERE job_key = :key"),
            {"key": job_key},
        )
    ).first()
    return row.enabled if row is not None else DEFAULT_ENABLED.get(job_key, True)


def _conflict() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        problem_type="version-conflict",
        title="Changed since you read it",
        detail="This setting changed since it was read. Read it again and retry.",
    )


def _require_known(job_key: str) -> None:
    if scheduled_jobs.job(job_key) is None:
        raise ApplicationError(
            status_code=404,
            problem_type="scheduled-job-not-found",
            title="No such scheduled job",
            detail=f"There is no scheduled job called {job_key!r}.",
        )


async def set_enabled(
    session: AsyncSession,
    *,
    job_key: str,
    enabled: bool,
    expected_version: int,
    actor_id: UUID,
) -> JobSetting:
    _require_known(job_key)
    params = {"key": job_key, "enabled": enabled, "actor": actor_id}
    if expected_version == 0:
        statement = text(
            "INSERT INTO amoeba.scheduled_job_settings (job_key, enabled, updated_by) "
            "VALUES (:key, :enabled, :actor) ON CONFLICT (job_key) DO NOTHING "
            "RETURNING job_key, enabled, version, updated_at, updated_by"
        )
    else:
        params["expected"] = expected_version
        statement = text(
            "UPDATE amoeba.scheduled_job_settings "
            "SET enabled = :enabled, version = version + 1, updated_at = now(), "
            "updated_by = :actor "
            "WHERE job_key = :key AND version = :expected "
            "RETURNING job_key, enabled, version, updated_at, updated_by"
        )
    row = (await session.execute(statement, params)).first()
    if row is None:
        raise _conflict()
    return _from_row(row)


async def switch(
    session: AsyncSession,
    *,
    business_id: UUID,
    principal: Principal,
    job_key: str,
    enabled: bool,
    expected_version: int,
    request_id: str,
) -> JobSetting:
    """`set_enabled` plus its audit event: the one way a person flips a switch.

    The Automations route and the connector's tool both come through here, so a
    switch is audited the same way whichever of them made it. The event lands
    in `business_id`'s books; the caller commits.
    """
    setting = await set_enabled(
        session,
        job_key=job_key,
        enabled=enabled,
        expected_version=expected_version,
        actor_id=principal.profile_id,
    )
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="scheduled_job.switched",
        resource_type="scheduled_job",
        # A job has no uuid of its own; like a deployment setting, the event is
        # filed against the business it was recorded in, and the key says which.
        resource_id=business_id,
        before_state={"job_key": job_key, "version": expected_version},
        after_state={
            "job_key": job_key,
            "enabled": setting.enabled,
            "version": setting.version,
        },
        request_id=request_id,
    )
    return setting


@asynccontextmanager
async def scheduled_route(session_factory: Any, job_key: str) -> AsyncIterator[dict | None]:
    """What a scheduled HTTP route answers instead of running, or None to run.

    All four routes come through here, so each decides the same way and under
    the same lock as Run now and the in-app scheduler (`in_app_scheduler.claim`)
    — held for the whole of the route's work, so a Cloud Scheduler call cannot
    start a second sweep beside one already running, wherever that one started:

    * the lock is taken → `{"skipped": "already_running", "job_key": ...}`;
    * the job is off → `{"paused": True, "job_key": ...}`, read inside the lock
      (as the worker, which may read the switch and nothing more) so a switch
      flipped while waiting is honoured.

    Either body is the whole answer, sent with a 200 so no scheduler retries.
    The heartbeat middleware records it with a summary that says which
    (`scheduled_jobs.summarise`), and every read of "when did this job last
    run" leaves those rows out (`scheduled_jobs.IS_A_RUN_SQL`).
    """
    # Imported here: `in_app_scheduler` imports this module for `is_enabled`.
    from amoeba_api.services import in_app_scheduler

    async with in_app_scheduler.claim(session_factory, job_key) as lock_session:
        if lock_session is None:
            yield {"skipped": "already_running", "job_key": job_key}
        elif not await is_enabled(lock_session, job_key):
            yield {"paused": True, "job_key": job_key}
        else:
            yield None


# ── Run now ───────────────────────────────────────────────────────────────────


def _off() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        problem_type="scheduled-job-off",
        title="This job is switched off",
        detail="Switch this job on before running it.",
    )


def _running() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        problem_type="scheduled-job-running",
        title="Already running",
        detail="This job is already running.",
    )


def _token_required() -> ApplicationError:
    return ApplicationError(
        status_code=422,
        problem_type="preview-token-required",
        title="Preview first",
        detail=(
            "Sending payment reminders needs the preview_token from a preview. "
            "Run it without confirm first, show the list, then confirm with that token."
        ),
    )


def _reminders_changed() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        problem_type="reminders-changed",
        title="The reminders changed",
        detail="The list of reminders changed since you previewed it. Preview again.",
    )


async def _preview_reminders(session_factory: Any, settings: Settings) -> dict[str, Any]:
    """Who payment reminders would email now, read on a session of its own."""
    from amoeba_api.services import gmail_sender

    async with session_factory() as preview_session:
        try:
            would_send = await gmail_sender.preview_all_reminders(preview_session, settings)
        finally:
            # Nothing to keep: the preview only read.
            await preview_session.rollback()
    return {
        "preview": True,
        "would_send": would_send,
        "preview_token": gmail_sender.preview_token(item["item_id"] for item in would_send),
    }


def _failed() -> ApplicationError:
    # The reason is on the Automations screen (the heartbeat records it, as for
    # any failed run); it is not repeated here because a raised exception's
    # text is whatever a library put in it.
    return ApplicationError(
        status_code=500,
        problem_type="scheduled-job-failed",
        title="The run failed",
        detail=(
            "The job ran and failed. Its error is recorded on the Automations "
            "screen as its last run."
        ),
    )


async def run_now(
    *,
    job_key: str,
    actor_id: UUID,
    session_factory: Any,
    settings: Settings,
    confirm: bool,
    preview_token: str | None = None,
) -> dict[str, Any]:
    """Run one scheduled job now, for a person, and say what it did.

    The same body every other mechanism runs (`scheduled_work.run`), under the
    same per-job advisory lock as the in-app scheduler
    (`in_app_scheduler.claim`), so a Run now cannot overlap a scheduled run on
    any instance: if the lock is taken the answer is 409 "already running"
    rather than a wait, for the scheduler's reason — a second sweep queued
    behind the first is a second sweep. It runs synchronously, within the job's
    own count and time budget, and is recorded through
    `scheduled_jobs.record_in_own_transaction` exactly as an in-app run is,
    with a `manual:<user>:<run>` request id so the screen can say a person ran
    it.

    A job that is off is refused (409), read inside the lock so a switch
    flipped while waiting is honoured. Switching a job off while this is
    running does not stop it — nothing re-reads the switch mid-run — because a
    sweep abandoned half way is worse than one that finishes: the next run is
    what "off" stops.

    Payment reminders without `confirm` do not run at all. The answer is
    `{"preview": True, "would_send": [...], "preview_token": ...}`, read on a
    session of its own and rolled back, and it is not recorded as a run:
    nothing was done. Because it only reads, it is allowed while the job is
    off — that is when someone deciding whether to switch reminders on needs
    to see who they would email.

    With `confirm` they must quote that `preview_token` (422 without one). The
    list is read again inside the lock, and if it no longer digests to the
    token — an invoice fell due or was paid since — nothing is sent and the
    answer is 409 `reminders-changed`: the person confirmed a list, not
    whatever happens to be due by the time they clicked. The answer then
    carries `sent`, the reminders that actually went out.
    """
    # Imported here: `in_app_scheduler` imports this module for `is_enabled`.
    from amoeba_api.services import gmail_sender, in_app_scheduler, scheduled_work

    _require_known(job_key)
    reminders = job_key == REMINDERS_JOB
    if reminders and confirm and not preview_token:
        raise _token_required()
    async with in_app_scheduler.claim(session_factory, job_key) as lock_session:
        if lock_session is None:
            raise _running()
        if reminders and not confirm:
            return await _preview_reminders(session_factory, settings)
        if not await is_enabled(lock_session, job_key):
            raise _off()
        if reminders:
            # Re-read under the lock, so nothing else can send between this
            # check and the run below.
            current = await _preview_reminders(session_factory, settings)
            if current["preview_token"] != preview_token:
                raise _reminders_changed()

        run_id = uuid4().hex[:12]
        request_id = scheduled_jobs.manual_request_id(actor_id, run_id)
        started_at = datetime.now(UTC)
        logger.info(
            "scheduled_job.run-now",
            extra={"job_key": job_key, "request_id": request_id},
        )

        async def record(**outcome: Any) -> None:
            await scheduled_jobs.record_in_own_transaction(
                session_factory,
                job_key=job_key,
                started_at=started_at,
                finished_at=datetime.now(UTC),
                request_id=request_id,
                **outcome,
            )

        with gmail_sender.recording_sent() as sent:
            try:
                payload = await scheduled_work.run(
                    job_key, session_factory=session_factory, settings=settings
                )
            except asyncio.CancelledError:
                # The request went away mid-run. Shielded, as the in-app
                # scheduler does, so the record of the interrupted run is not
                # lost to the cancellation that interrupted it.
                await asyncio.shield(
                    record(ok=False, error="The run was cancelled before it finished.")
                )
                raise
            except Exception as exc:  # noqa: BLE001 - recorded, then refused
                logger.exception(
                    "scheduled_job.run-now-failed",
                    extra={"job_key": job_key, "request_id": request_id},
                )
                # The words the HTTP path and the in-app scheduler record.
                await record(ok=False, error=f"{type(exc).__name__}: {exc}")
                raise _failed() from exc

        summary = scheduled_jobs.summarise(payload)
        await record(ok=True, summary=summary)
        outcome: dict[str, Any] = {"ran": True, "summary": summary, "result": payload}
        if job_key == REMINDERS_JOB:
            outcome["sent"] = sent
        return outcome
