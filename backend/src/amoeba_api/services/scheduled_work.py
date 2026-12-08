"""The work behind each scheduled route, in one place both callers reach.

Until now the only way to run Amoeba's scheduled work was to make an HTTP
request to it, which in production means a Cloud Scheduler job — and that
deployment never had one, so Gmail stopped pulling bills for forty days with
237 messages waiting. `services/in_app_scheduler.py` lets a deployment run the
same schedule in-process instead, and the one thing it must not do is grow a
second implementation of the four jobs: a sweep that behaves differently
depending on who started it is two sweeps to reason about, and the one that
gets tested is whichever one somebody remembered.

So each function here is the body of its route, moved. The routes call it and
wrap the result in their response model; the scheduler calls it and records a
heartbeat. Neither has any logic of its own left to drift.

**The return value is the route's payload**, exactly — the same keys the
response model carries. `scheduled_jobs.summarise` reads counts out of it, so
an in-app run's `summary` column comes out identical to the same job's summary
when a scheduler called the route. That is a contract, not a coincidence:
`tests/api/test_in_app_scheduler.py` compares the two rows.

Nothing here commits for the agent task runner and everything here commits for
the three Gmail jobs, which is how the routes already worked: the task runner
holds no transaction of its own because each business's sweep and each task is
its own, and reporting a failure beats raising one at a scheduler that would
retry work which had already succeeded.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from amoeba_api.api.dependencies import establish_worker_context
from amoeba_api.core.config import Settings
from amoeba_api.services import agent_tasks, gmail_auth, gmail_classifier, gmail_sender

logger = logging.getLogger(__name__)

#: Per invocation of the task runner. Defined here rather than in the route
#: because the in-app scheduler runs the same job and must not pick its own
#: numbers; the route's `Query` bounds (`MAX_*`) stay with the route, since
#: they are what it will accept from a caller rather than what it does by
#: default.
DEFAULT_TASK_LIMIT = 25
DEFAULT_TIME_BUDGET_SECONDS = 120


async def scan_all_gmail_inboxes(
    session: AsyncSession, settings: Settings
) -> dict[str, Any]:
    """Scan every connected mailbox from its own watermark.

    The polling half of Gmail sync. Push tells us about mail that arrives while
    a watch is alive; this catches everything else — the gap after a watch
    lapses, the backlog on a mailbox connected today, and every message that
    arrived while the service was down.
    """
    await establish_worker_context(session)
    outcome = await gmail_classifier.scan_all_connections(session, settings)
    await session.commit()
    if outcome.skipped:
        # Visible in logs as well as the response body: a scheduler records a
        # 200 and moves on, so a partial sweep that only reports itself in the
        # payload is a partial sweep nobody ever reads about.
        logger.warning(
            "gmail.scan-all.partial",
            extra={"scanned": outcome.scanned, "skipped": outcome.skipped},
        )
    return {
        "scanned": outcome.scanned,
        "found": outcome.found,
        "skipped": outcome.skipped,
        "remaining": outcome.remaining,
    }


async def send_gmail_reminders(
    session: AsyncSession, settings: Settings
) -> dict[str, Any]:
    """Email reminders for overdue invoices and overdue bills."""
    # Discovery as the worker, then each business under its own tenant
    # context. Run as the worker alone, RLS hid every invoice and no reminder
    # was ever sent. `send_all_reminders` commits business by business.
    ar, ap = await gmail_sender.send_all_reminders(session, settings)
    await session.commit()
    # `errors` used to be hard-coded empty, so a run in which every single send
    # failed was reported to the scheduler as a success and retried nothing.
    errors = [*ar.errors, *ap.errors]
    if errors:
        logger.warning(
            "gmail.reminders.completed-with-errors",
            extra={"ar_sent": ar.sent, "ap_sent": ap.sent, "failures": len(errors)},
        )
    return {"ar_sent": ar.sent, "ap_sent": ap.sent, "errors": errors}


async def renew_gmail_watches(
    session: AsyncSession, settings: Settings
) -> dict[str, Any]:
    """Re-register every Gmail push watch Google is about to drop."""
    await establish_worker_context(session)
    renewed, errors = await gmail_auth.renew_expiring_watches(session, settings)
    await session.commit()
    # `push_configured` distinguishes the two ways this returns zero: a
    # deployment with no Pub/Sub topic, where no watch can ever be registered,
    # from one where every watch is already current.
    return {
        "renewed": renewed,
        "errors": errors,
        "push_configured": await gmail_auth.push_configured(session, settings),
    }


async def run_agent_tasks(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    limit: int = DEFAULT_TASK_LIMIT,
    time_budget_seconds: int = DEFAULT_TIME_BUDGET_SECONDS,
) -> dict[str, Any]:
    """Run the event sweeps, then up to `limit` due tasks."""
    deadline = time.monotonic() + time_budget_seconds
    sweeps = await agent_tasks.run_sweeps(session_factory=session_factory, deadline=deadline)
    tasks = await agent_tasks.process_due_tasks(
        session_factory=session_factory, limit=limit, deadline=deadline
    )
    if sweeps["errors"] or tasks["errors"] or tasks["failed"]:
        logger.warning(
            "agent_tasks.scheduler.completed-with-errors",
            extra={
                "sweep_errors": len(sweeps["errors"]),
                "task_errors": len(tasks["errors"]),
                "failed": tasks["failed"],
            },
        )
    return {"sweeps": sweeps, "tasks": tasks}


#: The three jobs that run on one session, by registry key. The task runner is
#: not here because it wants the factory instead, which is the shape its route
#: has always had.
_GMAIL_JOBS = {
    "gmail_scan_all": scan_all_gmail_inboxes,
    "gmail_send_reminders": send_gmail_reminders,
    "gmail_renew_watches": renew_gmail_watches,
}


async def run(
    job_key: str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> dict[str, Any]:
    """Run one job by its registry key, on sessions of this call's own.

    The entry point the in-app scheduler uses. The three Gmail jobs want a
    session, which is what their routes are handed by `get_session`; the task
    runner wants the factory, because it opens one transaction per business.
    Both are the route's own shape, so nothing about how a job is wired changes
    when a loop drives it instead of a request.
    """
    if job_key == "agent_tasks_run":
        return await run_agent_tasks(session_factory=session_factory)
    gmail_job = _GMAIL_JOBS.get(job_key)
    if gmail_job is None:
        raise KeyError(f"no scheduled work is registered for {job_key!r}")
    async with session_factory() as session:
        try:
            return await gmail_job(session, settings)
        except Exception:
            # The route gets this for free from `get_session`; a loop has to do
            # it, or a failed sweep leaves its transaction open on a pooled
            # connection and the next job inherits it.
            await session.rollback()
            raise

