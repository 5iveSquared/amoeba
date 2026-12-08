"""Amoeba running its own schedule, in-process, when a deployment asks it to.

Everything scheduled in Amoeba is driven by an HTTP call from outside: Cloud
Scheduler in production, nothing at all in local development. This deployment
never had a single Cloud Scheduler job, so Gmail stopped pulling bills for
forty days and 237 messages piled up — and a self-hoster with no Google Cloud
gets the same silence with no way out of it. So the schedule can now live
inside the app as well.

It is **off by default**, and that is a cost decision rather than caution: on
Cloud Run an in-process loop means an instance that must never scale to zero
(and `cpu always allocated`, or the loop is throttled to nothing between
requests), where Cloud Scheduler costs a request. Production keeps Cloud
Scheduler. This is for a laptop and for a self-hoster.

## The loop

A plain `asyncio` task, no dependency added. APScheduler would bring a job
store, a wall-clock trigger model and a thread pool that this does not use:
what is actually needed is "every so often, ask what is due", and *due* is not
a thing the scheduler gets to decide — see below.

One tick every `TICK_SECONDS`. On each tick, every job in
`scheduled_jobs.SCHEDULED_JOBS` is considered in registry order and run
sequentially, so a tick never has two sweeps of its own in flight and the
connection pool sees one extra user, not five.

## Due, and exactly once

**Due is read from the heartbeat, not from a timer in memory.** A job is due
when `scheduled_job_runs` has no deployment-wide row for it, when its last run
finished longer ago than the job's `interval`, or when its last run failed — a
failure is not a run, so it is retried on the next tick rather than in fifteen
minutes. Three things fall out of reading the table, all of them things an
in-memory timer gets wrong:

* Restarting the app does not re-run anything. A loop that fired on start
  would send a day's payment reminders again on every deploy.
* A deployment with *both* mechanisms does not double up: a Cloud Scheduler
  call writes the same heartbeat, so the in-app loop sees the job as not due.
* A run that is genuinely 40 days late runs on the next tick, which is the
  whole point of the feature.

**Exactly once across instances** is a PostgreSQL advisory lock keyed per job,
taken with `pg_try_advisory_xact_lock` and held for the run. Two instances both
try; one gets `false` and skips the job entirely rather than waiting, because a
missed tick is cheaper than a double send — payment reminders go to real
customers. The due check is repeated *inside* the lock, which closes the window
where an instance decided a job was due just as another finished it.

The transaction-scoped variant is deliberate over `pg_try_advisory_lock`:
a session lock survives until it is explicitly unlocked or the connection
drops, so a process killed between `lock` and `unlock` — the ordinary
Cloud Run shutdown — could strand a job's lock in a pooled connection. An
`xact` lock is released by the rollback this code does, by a crash, and by
anything else that ends the transaction. It costs an open transaction for the
length of the run, which holds no row locks.

Claiming through `scheduled_job_runs` instead was the other option, and it
needs a uniqueness constraint that table does not have, plus an expiry rule for
a claim whose instance died — i.e. a migration and a second definition of
"stuck", when the read model already has one.

## The same heartbeat, and the same work

The scheduler does not re-implement the jobs: `services/scheduled_work.py` is
the body of each route, called by the route and by this. It does not
re-implement the heartbeat either —
`scheduled_jobs.record_in_own_transaction` is the same writer the HTTP
middleware uses, with the same `job_key`, the same `ok`, and a `summary`
computed by the same `summarise` from the same payload. A row written here is
distinguishable from an HTTP one by exactly one field, `request_id`, and only
so the Automations screen can say which mechanism is driving a job rather than
implying one.

## Shutdown

`stop()` cancels the tick and waits. A run in flight records a failed
heartbeat with the reason, under `asyncio.shield` so the cancellation cannot
interrupt the write, and then stops. Nothing writes an unfinished
(`ok IS NULL`) row at all, so there is no way for this to leave a job stuck in
`running` — and the read model's rule that a stuck `running` ages into `stale`
still holds for the HTTP path, which is the only thing that can produce one.
"""

from __future__ import annotations

import asyncio
import logging
import zlib
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import establish_worker_context
from amoeba_api.core.config import Settings
from amoeba_api.services import (
    deployment_settings,
    scheduled_job_settings,
    scheduled_jobs,
    scheduled_work,
)

logger = logging.getLogger(__name__)

#: How often the loop asks what is due. Not the cadence of anything: the
#: shortest job cadence is fifteen minutes, so this is the resolution at which
#: a job starts late by, and the floor on how quickly turning the scheduler
#: *off* takes effect.
TICK_SECONDS = 30.0

#: Namespace half of the advisory lock key, so Amoeba's locks cannot collide
#: with another application's on a shared database. Arbitrary but fixed —
#: `0x414D4F42` is "AMOB".
ADVISORY_NAMESPACE = 0x414D4F42

#: How long to wait for the enabling setting at start-up. A database that is
#: not answering yet must not hold up the whole app; the scheduler simply does
#: not start, which is the same as the default.
SETTING_TIMEOUT_SECONDS = 5.0

#: How long shutdown waits for the cancelled tick to tidy up — long enough to
#: write the heartbeat that says the run was interrupted, short enough not to
#: hold a deploy open.
SHUTDOWN_TIMEOUT_SECONDS = 10.0

#: Recorded as the failure when a run is cut short by shutdown. A run that was
#: interrupted did not finish, and the next tick will find the job due again.
CANCELLED_AT_SHUTDOWN = "The run was cancelled while the application was shutting down."


def lock_key(job_key: str) -> int:
    """A stable 31-bit lock id for a job key.

    `zlib.crc32` rather than `hash()`: the two instances taking this lock are
    separate processes, and `hash()` of a string is salted per process, so it
    would hand them different keys and lock nothing.
    """
    return zlib.crc32(job_key.encode("utf-8")) & 0x7FFFFFFF


@asynccontextmanager
async def claim(
    session_factory: Any, job_key: str
) -> AsyncIterator[AsyncSession | None]:
    """Hold this job's advisory lock, or yield None if someone else has it.

    Module-level so that everything which runs a job takes the same lock: the
    in-app scheduler's tick, a person's Run now
    (`scheduled_job_settings.run_now`) and Cloud Scheduler's HTTP calls
    (`scheduled_job_settings.scheduled_route`). Two mechanisms with two locks
    would be the double send this exists to prevent.
    """
    async with session_factory() as session:
        # The same role the heartbeat is written as, so the due check reads
        # `scheduled_job_runs` under the policy that admits it rather than
        # through whatever role the pool happens to connect as.
        await establish_worker_context(session)
        locked = bool(
            (
                await session.execute(
                    text("SELECT pg_try_advisory_xact_lock(:ns, :key)"),
                    {"ns": ADVISORY_NAMESPACE, "key": lock_key(job_key)},
                )
            ).scalar_one()
        )
        try:
            yield session if locked else None
        finally:
            # Releases the lock, because it is transaction-scoped. A process
            # killed before this line releases it too, which is why it is
            # not the session-scoped variant.
            await session.rollback()


def _interval_overrides(settings: Settings) -> dict[str, timedelta]:
    """`AMOEBA_IN_APP_SCHEDULER_INTERVALS` as a map, ignoring what it cannot read.

    A malformed entry is logged and dropped rather than raising: this is a
    development convenience, and a typo in it must not stop the app booting or
    silently stop the other three jobs.
    """
    raw = str(getattr(settings, "in_app_scheduler_intervals", "") or "").strip()
    overrides: dict[str, timedelta] = {}
    for entry in raw.split(","):
        if not entry.strip():
            continue
        key, _, seconds = entry.partition("=")
        job = scheduled_jobs.job(key.strip())
        if job is None:
            logger.warning(
                "in_app_scheduler.unknown-job-in-interval-override",
                extra={"entry": entry.strip()},
            )
            continue
        try:
            parsed = int(seconds.strip())
        except ValueError:
            parsed = 0
        if parsed <= 0:
            logger.warning(
                "in_app_scheduler.bad-interval-override",
                extra={"job_key": job.key, "entry": entry.strip()},
            )
            continue
        overrides[job.key] = timedelta(seconds=parsed)
    return overrides


class InAppScheduler:
    """The in-process schedule for one application instance."""

    def __init__(self, *, database: Any, settings: Settings) -> None:
        self._database = database
        self._settings = settings
        self._overrides = _interval_overrides(settings)
        self._task: asyncio.Task[None] | None = None
        # Ticking faster than the shortest cadence, so an override of a minute
        # means a minute rather than a minute-and-a-tick.
        self._tick_seconds = min(
            [TICK_SECONDS, *(value.total_seconds() for value in self._overrides.values())]
        )

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> bool:
        """Start ticking if this deployment asked for it. Returns whether it did."""
        if self.running:
            return True
        if not await self.enabled():
            # Said at debug, not warning: off is the default and the normal
            # state of the deployment this was written for.
            logger.debug("in_app_scheduler.not-enabled")
            return False
        self._task = asyncio.create_task(self._supervise(), name="amoeba-in-app-scheduler")
        # Logged on the way up, and named in the Automations screen's advice:
        # "the switch is on but nothing has run" is answered by whether this
        # line is in the API's logs.
        logger.info(
            "in_app_scheduler.started",
            extra={
                "tick_seconds": self._tick_seconds,
                "jobs": [job.key for job in scheduled_jobs.SCHEDULED_JOBS],
                "interval_overrides": {
                    key: value.total_seconds() for key, value in self._overrides.items()
                },
            },
        )
        return True

    async def stop(self) -> None:
        """Cancel the loop and wait for a run in flight to record itself."""
        task, self._task = self._task, None
        if task is None or task.done():
            return
        task.cancel()
        try:
            # Shielded so the timeout cancels the wait rather than the tidying
            # up; `_run` writes its heartbeat on the way out.
            await asyncio.wait_for(asyncio.shield(task), timeout=SHUTDOWN_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            pass
        except TimeoutError:
            logger.warning("in_app_scheduler.shutdown-timed-out")
        logger.info("in_app_scheduler.stopped")

    async def enabled(self) -> bool:
        """Whether the schedule should be running here, env first then database.

        An environment variable needs no query at all, which is also what keeps
        a deployment that has never heard of this feature from touching the
        database on every start-up to be told "off".
        """
        if self._settings.in_app_scheduler is not None:
            return bool(self._settings.in_app_scheduler)
        try:
            async with asyncio.timeout(SETTING_TIMEOUT_SECONDS):
                async with self._database.session_factory() as session:
                    await establish_worker_context(session)
                    return await deployment_settings.effective_bool(
                        session,
                        deployment_settings.IN_APP_SCHEDULER,
                        settings=self._settings,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - unreadable means off, see below
            # Off, and logged. The alternative — assuming the last known answer
            # — would have an instance that cannot reach the database sending
            # payment reminders on a schedule nobody can switch off.
            logger.warning("in_app_scheduler.setting-unreadable: %s", exc)
            return False

    # ── The loop ──────────────────────────────────────────────────────────────

    async def _supervise(self) -> None:
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad tick never ends the loop
                logger.exception("in_app_scheduler.tick-failed")
            await asyncio.sleep(self._tick_seconds)

    async def _tick(self) -> None:
        """Run everything due, one job at a time."""
        if not await self.enabled():
            # Turning the switch off in the app stops the work within a tick,
            # without a restart. Turning it on still needs one, which the Setup
            # screen says.
            logger.info("in_app_scheduler.disabled-skipping-tick")
            return
        for job in scheduled_jobs.SCHEDULED_JOBS:
            try:
                await self._run_if_due(job)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one job never stops the others
                logger.exception(
                    "in_app_scheduler.job-dispatch-failed", extra={"job_key": job.key}
                )

    def _interval(self, job: scheduled_jobs.ScheduledJob) -> timedelta:
        return self._overrides.get(job.key, job.interval)

    async def _run_if_due(self, job: scheduled_jobs.ScheduledJob) -> None:
        async with self._claim(job) as session:
            if session is None:
                # Another instance holds this job. Skipped rather than queued:
                # the work is being done, and the next tick will ask again.
                logger.debug("in_app_scheduler.claimed-elsewhere", extra={"job_key": job.key})
                return
            # A job that is off is skipped without a trace: no run, and no
            # "paused" row either, because nothing was asked of it. Read inside
            # the lock so a switch flipped during the wait is honoured.
            if not await scheduled_job_settings.is_enabled(session, job.key):
                logger.debug("in_app_scheduler.job-off", extra={"job_key": job.key})
                return
            if not await self._due(session, job):
                return
            await self._run(job)

    def _claim(
        self, job: scheduled_jobs.ScheduledJob
    ) -> AbstractAsyncContextManager[AsyncSession | None]:
        return claim(self._database.session_factory, job.key)

    async def _due(self, session: AsyncSession, job: scheduled_jobs.ScheduledJob) -> bool:
        """Whether this job's last recorded run is old enough to run again.

        Deployment-wide rows only (`business_id IS NULL`), which is what both
        this and the HTTP path write: a future per-business heartbeat would be
        a record of part of a sweep, not of the sweep.

        "Paused" answers (a route that found its job switched off) are not
        runs and are ignored here. Otherwise switching a job back on would wait
        out a whole interval behind the paused row that said it did nothing.
        """
        row = (
            await session.execute(
                text(
                    f"""
                    SELECT started_at, finished_at, ok
                    FROM amoeba.scheduled_job_runs
                    WHERE job_key = :job AND business_id IS NULL
                      AND {scheduled_jobs.IS_A_RUN_SQL}
                    ORDER BY started_at DESC, id DESC
                    LIMIT 1
                    """
                ),
                {"job": job.key, "not_a_run": scheduled_jobs.NOT_A_RUN_KEYS},
            )
        ).mappings().one_or_none()
        if row is None:
            return True
        now = datetime.now(UTC)
        if row["ok"] is False:
            # A failure does not satisfy the cadence: the sweep did not happen,
            # so it is due again on the next tick rather than in fifteen
            # minutes. The tick is the real floor on how often that is, and a
            # job that keeps failing therefore keeps retrying and keeps saying
            # so — which is the behaviour the forty-day silence needed. The
            # heartbeat's own pruning bounds what that costs the table.
            return True
        if row["finished_at"] is None:
            # Started and never finished: either still running somewhere, or
            # the process died mid-run. The same threshold the read model uses
            # to stop calling it running, so the two cannot disagree about
            # whether a stuck job is worth starting again.
            return now - _aware(row["started_at"]) > job.overdue_after
        return now - _aware(row["finished_at"]) >= self._interval(job)

    async def _run(self, job: scheduled_jobs.ScheduledJob) -> None:
        """Run one job and record it, whatever happens to it."""
        run_id = uuid4().hex[:12]
        request_id = scheduled_jobs.in_app_request_id(run_id)
        started_at = datetime.now(UTC)
        logger.info(
            "in_app_scheduler.running", extra={"job_key": job.key, "request_id": request_id}
        )
        try:
            payload = await scheduled_work.run(
                job.key,
                session_factory=self._database.session_factory,
                settings=self._settings,
            )
        except asyncio.CancelledError:
            # Shielded: the heartbeat is the only record that this run happened
            # and stopped, and losing it to the cancellation that caused it
            # would leave the screen reporting the previous run as the latest.
            await asyncio.shield(
                self._record(
                    job,
                    started_at=started_at,
                    request_id=request_id,
                    ok=False,
                    error=CANCELLED_AT_SHUTDOWN,
                )
            )
            logger.warning(
                "in_app_scheduler.run-cancelled",
                extra={"job_key": job.key, "request_id": request_id},
            )
            raise
        except Exception as exc:  # noqa: BLE001 - recorded, then the loop goes on
            logger.exception(
                "in_app_scheduler.run-failed",
                extra={"job_key": job.key, "request_id": request_id},
            )
            await self._record(
                job,
                started_at=started_at,
                request_id=request_id,
                ok=False,
                # The words the HTTP path records for a raised failure, so the
                # same break reads the same way whichever drove the job.
                error=f"{type(exc).__name__}: {exc}",
            )
            return
        await self._record(
            job,
            started_at=started_at,
            request_id=request_id,
            ok=True,
            summary=scheduled_jobs.summarise(payload),
        )

    async def _record(
        self,
        job: scheduled_jobs.ScheduledJob,
        *,
        started_at: datetime,
        request_id: str,
        ok: bool,
        summary: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        await scheduled_jobs.record_in_own_transaction(
            self._database.session_factory,
            job_key=job.key,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            ok=ok,
            summary=summary or {},
            error=error,
            request_id=request_id,
        )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
