"""The heartbeat for scheduled work: what should run, and what did.

Amoeba's Gmail sync stopped pulling bills for forty days and nothing said so.
237 messages were waiting. No Cloud Scheduler job had ever been created, no
Pub/Sub watch had ever been registered, and nothing runs periodically in local
development at all — so `POST /v1/connectors/gmail/scan-all` had never once
been called. The product could not tell anybody, because nothing anywhere
recorded that a scheduled route had been invoked. "Last run" was not a stale
number; it was not a number.

This module is the two halves of fixing that:

* **The registry.** Every scheduled route Amoeba serves, by key, with what it
  does, how often it is meant to run, and how late is too late. It is a
  constant rather than a table (`0057`'s note explains why): a job added in a
  release should be reportable on its first run, with no migration to forget.
* **`record`.** One row on `amoeba.scheduled_job_runs` per invocation, written on
  the success path and the failure path alike, and never allowed to turn a job
  that worked into a request that failed.

Nothing here calls the jobs. The routes stay exactly as they are; the
heartbeat is written around them by
`middleware/automation_heartbeat.py`, which is also why a route cannot be
written in a way that forgets to record itself.

Two things can now drive the work behind those routes: something outside
Amoeba calling them over HTTP, and `services/in_app_scheduler.py` running them
in-process for a deployment that has no external scheduler. Both write through
`record` here, so a run looks the same whichever drove it — and `mechanism_of`
is how a row still says which one did, because "the scheduler is switched on"
and "the job ran" are different claims.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import establish_worker_context
from amoeba_api.core.config import Settings

logger = logging.getLogger(__name__)

#: How many rows of history each (job_key, business_id) group keeps. At the
#: fifteen-minute cadence the two busiest jobs run on, this is about five days
#: — long enough to see a pattern of failures, short enough that the table
#: stays a diagnostic rather than an archive. The newest row of a group is
#: never pruned, whatever this number is: see `_prune`.
KEEP_PER_JOB = 500

#: `error` and `request_id` have check constraints at these lengths; truncate
#: rather than let a long traceback turn a recorded failure into no record.
_ERROR_MAX = 2000
_REQUEST_ID_MAX = 200

#: Counts kept from one response payload. A cap, because the summariser walks
#: whatever shape the route returns and a runaway payload must not become a
#: runaway row.
_SUMMARY_MAX_KEYS = 24
#: How deep the summariser looks for counts. `/scheduler/agent-tasks/run`
#: answers `{"sweeps": {...}, "tasks": {...}}`, so one level of nesting is the
#: difference between a useful summary and an empty one.
_SUMMARY_MAX_DEPTH = 2


@dataclass(frozen=True)
class ScheduledJob:
    """One route a scheduler is supposed to be calling.

    `overdue_after` is deliberately separate from `cadence` rather than derived
    from it. A fifteen-minute sweep that is twenty minutes late is a scheduler
    with a slow queue; a daily reminder send that is twenty minutes late is
    nothing at all. Each job says how much lateness is actually a problem, and
    the screen shows that number so a person can disagree with it.
    """

    key: str
    name: str
    #: What the job does, in the words the screen shows.
    description: str
    method: str
    #: The mounted path, `/v1` prefix included — what a Cloud Scheduler job
    #: would be pointed at, and what the middleware matches on.
    path: str
    #: The intended cadence, for display.
    cadence: str
    #: The same cadence as a number, for a scheduler that has to act on it.
    #: `cadence` stays prose because the screen says it to a person; this is
    #: what `services/in_app_scheduler.py` measures "due" against, and the two
    #: are asserted to agree in `tests/api/test_in_app_scheduler.py` so a
    #: reworded string cannot quietly disagree with the timer.
    interval: timedelta
    #: How long after a successful run the job counts as stale.
    overdue_after: timedelta
    #: Which screen to send someone to when this one is unhappy, as an app
    #: path. None when the answer is not a screen but a scheduler job.
    related_view: str | None = None


#: Every scheduled route Amoeba serves. The three Gmail jobs and the task
#: runner all authenticate with the same deployment-wide scheduler token
#: (`connectors._scheduler_auth`), so `configured` is one answer for all four.
SCHEDULED_JOBS: tuple[ScheduledJob, ...] = (
    ScheduledJob(
        key="gmail_scan_all",
        name="Gmail inbox sweep",
        description=(
            "Scans every connected mailbox from where the last scan finished, and "
            "classifies what has arrived since. The only thing that catches mail "
            "that came in while a push watch was lapsed or the service was down."
        ),
        method="POST",
        path="/v1/connectors/gmail/scan-all",
        cadence="Every 15 minutes",
        interval=timedelta(minutes=15),
        # Four missed sweeps. Shorter and a scheduler running on the hour looks
        # broken; longer and a day's bills can pile up unnoticed, which is the
        # incident.
        overdue_after=timedelta(hours=1),
        related_view="/agents/connections",
    ),
    ScheduledJob(
        key="agent_tasks_run",
        name="Agent task runner",
        description=(
            "Turns events into queued work — overdue invoices, imported bank "
            "lines, approved bills, month end — and then runs the tasks that are "
            "due. Without it, tasks queue up and nothing ever picks them up."
        ),
        method="POST",
        path="/v1/scheduler/agent-tasks/run",
        cadence="Every 15 minutes",
        interval=timedelta(minutes=15),
        overdue_after=timedelta(hours=1),
        related_view="/agents/tasks",
    ),
    ScheduledJob(
        key="gmail_send_reminders",
        name="Payment reminders",
        description=(
            "Emails reminders for overdue invoices the business is owed, and "
            "overdue bills it owes."
        ),
        method="POST",
        path="/v1/connectors/gmail/send-reminders",
        cadence="Once a day",
        interval=timedelta(days=1),
        # A day and a half: one missed day is a scheduler hiccup worth seeing,
        # and reminders are not urgent to the hour.
        overdue_after=timedelta(hours=36),
        related_view="/invoices",
    ),
    ScheduledJob(
        key="gmail_renew_watches",
        name="Gmail watch renewal",
        description=(
            "Re-registers the Gmail push subscription before Google expires it, "
            "and registers one for any connected mailbox that has none yet — "
            "which is how a mailbox connected before the push topic was entered "
            "comes to be watched at all. Google drops a watch after seven days, "
            "and a lapsed watch is silent: mail simply stops arriving."
        ),
        method="POST",
        path="/v1/connectors/gmail/renew-watches",
        cadence="Once a day",
        interval=timedelta(days=1),
        overdue_after=timedelta(hours=36),
        related_view="/agents/connections",
    ),
)

_BY_KEY: dict[str, ScheduledJob] = {job.key: job for job in SCHEDULED_JOBS}
_BY_ROUTE: dict[tuple[str, str], ScheduledJob] = {
    (job.method, job.path): job for job in SCHEDULED_JOBS
}


def job(key: str) -> ScheduledJob | None:
    return _BY_KEY.get(key)


def job_for_route(method: str, path: str) -> ScheduledJob | None:
    """The job a request is an invocation of, or None for everything else."""
    return _BY_ROUTE.get((method.upper(), path.rstrip("/") or "/"))


def scheduler_configured(settings: Settings) -> bool:
    """Whether this deployment can authenticate its own scheduled jobs.

    The same test `connectors._scheduler_auth` applies. The token is
    environment-only by `0055`'s check constraint — it authenticates Cloud
    Scheduler *into* Amoeba, before any database read — so there is nothing to
    look up and no session needed.
    """
    return bool(settings.google_scheduler_token.get_secret_value().strip())


#: What an in-app scheduler run writes into `request_id`, with the run's own
#: short id appended. The HTTP path writes the request's `req_…` id, so this
#: prefix is the only difference between two otherwise identical rows — which
#: is the point: the health of a job must not be computed one way for a route
#: and another way for a loop.
IN_APP_REQUEST_PREFIX = "in-app-scheduler"


#: What a Run now writes into `request_id`: `manual:<user id>:<run id>`. A
#: person pressing the button is a third mechanism, and the screen must not
#: show it as the scheduler working — "it ran this morning" because somebody
#: ran it by hand says nothing about whether anything will run it tomorrow.
MANUAL_REQUEST_PREFIX = "manual"


def mechanism_of(request_id: str | None) -> str:
    """What drove a recorded run: `in_app`, `manual`, `external`, or `unknown`.

    `unknown` is an answer rather than a guess. A row written with no request
    id — by a path that had none, or before this was recorded at all — says so
    instead of being reported as an external call that may never have happened.
    """
    if not request_id:
        return "unknown"
    if request_id.startswith(IN_APP_REQUEST_PREFIX):
        return "in_app"
    if request_id.startswith(f"{MANUAL_REQUEST_PREFIX}:"):
        return "manual"
    return "external"


#: The summary key of a "paused" answer: a scheduled route that found its job
#: switched off (`scheduled_job_settings`) and did nothing. It is recorded as a
#: successful call so the scheduler stays quiet, but it is not a run — the
#: Automations screen and the in-app scheduler both skip rows carrying it when
#: they ask when the job last *did* anything.
PAUSED_SUMMARY_KEY = "paused"

#: The summary key of an "already running" answer: a scheduled route that
#: found its job's advisory lock held (by Run now, the in-app scheduler or
#: another instance) and did nothing rather than run a second sweep beside the
#: first. The route answers `{"skipped": "already_running"}`; the summary key
#: is longer than that because the Gmail sweep already counts its own
#: `skipped` messages, and a real sweep must never read as one that did not run.
SKIPPED_SUMMARY_KEY = "skipped_already_running"

#: Summary keys that mark a recorded call as not a run. Every read of "when did
#: this job last do anything" filters on `IS_A_RUN_SQL` with these bound as
#: `:not_a_run`, so the paused and skipped rows are left out the same way
#: everywhere: the Automations screen, the in-app scheduler's due check, and
#: the Briefing and close checklist.
NOT_A_RUN_KEYS = [PAUSED_SUMMARY_KEY, SKIPPED_SUMMARY_KEY]
IS_A_RUN_SQL = "NOT (summary ?| CAST(:not_a_run AS text[]))"


def in_app_request_id(run_id: str) -> str:
    """The `request_id` for one in-app run, which also ties it to its logs."""
    return f"{IN_APP_REQUEST_PREFIX}:{run_id}"[:_REQUEST_ID_MAX]


def manual_request_id(actor_id: UUID, run_id: str) -> str:
    """The `request_id` for one Run now: who pressed it, and which press."""
    return f"{MANUAL_REQUEST_PREFIX}:{actor_id}:{run_id}"[:_REQUEST_ID_MAX]


def summarise(payload: Any) -> dict[str, int]:
    """Counts out of a route's response body, and only counts.

    Deliberately shape-agnostic. The alternative — a summariser per job, keyed
    to the fields each response happens to have today — breaks silently the
    first time a route grows a field, and the Gmail routes are being extended
    while this is written. So: integers kept as themselves, lists kept as their
    length, one level of nesting followed, everything else dropped.

    Dropping everything else is also the privacy rule. A `scheduled_job_runs` row
    is readable by every business in the deployment (`0057`), so a subject line
    or an email address that wandered into a response payload must not be able
    to wander into this table with it.
    """
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    # The one boolean worth keeping: a top-level `paused: true` is how a route
    # says "switched off, did nothing", and it has no other column to live in.
    if isinstance(data, dict) and data.get(PAUSED_SUMMARY_KEY) is True:
        return {PAUSED_SUMMARY_KEY: 1}
    # Likewise "already running": the one string worth keeping, as a count.
    if isinstance(data, dict) and data.get("skipped") == "already_running":
        return {SKIPPED_SUMMARY_KEY: 1}
    summary: dict[str, int] = {}

    def walk(value: Any, prefix: str, depth: int) -> None:
        if not isinstance(value, dict) or depth > _SUMMARY_MAX_DEPTH:
            return
        for key, item in value.items():
            if len(summary) >= _SUMMARY_MAX_KEYS:
                return
            name = f"{prefix}{key}" if not prefix else f"{prefix}.{key}"
            # bool is an int in Python, and `ok` is already a column of its own.
            if isinstance(item, bool):
                continue
            if isinstance(item, int):
                summary[name] = item
            elif isinstance(item, list):
                summary[name] = len(item)
            elif isinstance(item, dict):
                walk(item, name, depth + 1)

    walk(data, "", 1)
    return summary


async def _prune(session: AsyncSession, *, job_key: str, business_id: UUID | None) -> None:
    """Hold the group this run belongs to at `KEEP_PER_JOB` rows.

    Scoped to (job_key, business_id) so a job that runs every fifteen minutes
    cannot evict the history of one that runs daily. `ORDER BY started_at DESC`
    with the keep-count means the newest row survives by construction: a job's
    last run can never be pruned into looking like no run at all.
    """
    await session.execute(
        text(
            """
            DELETE FROM amoeba.scheduled_job_runs
            WHERE job_key = :job
              AND business_id IS NOT DISTINCT FROM :bid
              AND id NOT IN (
                  SELECT id FROM amoeba.scheduled_job_runs
                  WHERE job_key = :job
                    AND business_id IS NOT DISTINCT FROM :bid
                  ORDER BY started_at DESC, id DESC
                  LIMIT :keep
              )
            """
        ),
        {"job": job_key, "bid": business_id, "keep": KEEP_PER_JOB},
    )


async def record(
    session: AsyncSession,
    *,
    job_key: str,
    started_at: datetime,
    finished_at: datetime,
    ok: bool,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
    request_id: str | None = None,
    business_id: UUID | None = None,
) -> UUID | None:
    """Write one invocation. Never commits — the caller owns the transaction.

    Returns the row's id, or None when the write was refused (which is only
    ever a misconfiguration: the worker role is the writer, by `0057`'s policy).
    """
    row = (
        await session.execute(
            text(
                """
                INSERT INTO amoeba.scheduled_job_runs (
                    job_key, business_id, started_at, finished_at, ok, summary,
                    error, request_id
                ) VALUES (
                    :job, :bid, :started, :finished, :ok, CAST(:summary AS jsonb),
                    :error, :request_id
                )
                RETURNING id
                """
            ),
            {
                "job": job_key,
                "bid": business_id,
                "started": started_at,
                "finished": finished_at,
                "ok": ok,
                "summary": json.dumps(summary or {}),
                "error": error[:_ERROR_MAX] if error else None,
                "request_id": request_id[:_REQUEST_ID_MAX] if request_id else None,
            },
        )
    ).scalar_one_or_none()
    await _prune(session, job_key=job_key, business_id=business_id)
    return row


async def record_in_own_transaction(
    session_factory: Any,
    *,
    job_key: str,
    started_at: datetime,
    finished_at: datetime,
    ok: bool,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
    request_id: str | None = None,
) -> None:
    """Write a heartbeat on a session of its own, and swallow any failure.

    Two deliberate properties, both of them about not making things worse:

    * **Its own transaction.** The job's own session has usually just been
      committed or rolled back by the time the response is on the wire, and a
      heartbeat that lived on it would vanish with a rollback — so the one row
      that records "this failed" would be the row the failure deleted.
    * **Swallowed.** A monitoring write that can break the thing it monitors is
      worse than no monitoring. If this cannot be written, the job still
      succeeded, the response has already been sent, and the only correct
      outcome is a log line.
    """
    try:
        async with session_factory() as session:
            # The scheduler routes run as amoeba_worker across tenants, and
            # `0057`'s write policy is the worker's. Without this the INSERT is
            # refused by RLS.
            await establish_worker_context(session)
            await record(
                session,
                job_key=job_key,
                started_at=started_at,
                finished_at=finished_at,
                ok=ok,
                summary=summary,
                error=error,
                request_id=request_id,
            )
            await session.commit()
    except Exception:  # noqa: BLE001 - monitoring never breaks the monitored
        logger.exception(
            "scheduled_jobs.heartbeat-not-written",
            extra={"job_key": job_key, "ok": ok, "request_id": request_id},
        )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _as_aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def run_view(row: Any) -> dict[str, Any]:
    """One `scheduled_job_runs` row as the API returns it.

    `mechanism` is read off the row rather than off the deployment's
    configuration, because what a screen may say about a run is what was
    recorded about it. A query that does not select `request_id` gets
    `unknown`, never a default that would stand in for evidence.
    """
    started = _as_aware(row["started_at"])
    finished = _as_aware(row["finished_at"]) if row["finished_at"] is not None else None
    summary = row["summary"]
    return {
        "started_at": _iso(started),
        "finished_at": _iso(finished),
        "ok": row["ok"],
        "summary": json.loads(summary) if isinstance(summary, (str, bytes)) else (summary or {}),
        "error": row["error"],
        "duration_seconds": (finished - started).total_seconds() if finished else None,
        "mechanism": mechanism_of(row.get("request_id") if hasattr(row, "get") else None),
    }


def state_of(run: dict[str, Any] | None, scheduled: ScheduledJob, *, now: datetime) -> str:
    """What to say about a job, in one word.

    `never_run` is first and is not a kind of `stale`. "This has not run since
    Tuesday" and "this has never run in the life of this deployment, because
    nobody ever created the scheduler job" are different problems with
    different fixes, and collapsing them is how the original incident stayed
    invisible for forty days.
    """
    if run is None:
        return "never_run"
    if run["ok"] is False:
        return "failing"
    if run["ok"] is None:
        # Started and never finished: the process died mid-run, or it is still
        # going. Within the job's own window, assume it is still going.
        started = datetime.fromisoformat(run["started_at"])
        return "running" if now - started <= scheduled.overdue_after else "stale"
    finished = datetime.fromisoformat(run["finished_at"])
    return "stale" if now - finished > scheduled.overdue_after else "healthy"


def describe_overdue(scheduled: ScheduledJob) -> str:
    """The lateness threshold in words, so the screen can show its own rule."""
    hours = scheduled.overdue_after.total_seconds() / 3600
    if hours < 1:
        minutes = int(scheduled.overdue_after.total_seconds() // 60)
        return f"{minutes} minutes"
    whole = int(hours)
    return "1 hour" if whole == 1 else f"{whole} hours"
