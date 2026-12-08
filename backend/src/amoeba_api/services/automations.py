"""The read model behind the Automations screen.

One question, asked five ways: **what automation should be running, is it
running, and what failed?**

The screen exists because the answer used to be unobtainable. Gmail stopped
pulling bills forty days before anybody noticed, with 237 messages waiting,
because no Cloud Scheduler job had ever been created and nothing in Amoeba
distinguished "ran and found nothing" from "has never run". So the governing
rule here is the same one the agent roster follows: **nothing is computed that
was not recorded.** A job with no `scheduled_job_runs` row reports `never_run`,
not a comfortable blank; a mailbox with no watermark reports that it has never
synced.

The five sections:

* **Scheduled jobs** — the `scheduled_job_runs` heartbeat, one row per job, plus
  whether this deployment can authenticate a scheduler at all, and which
  mechanism each job's last run actually came from: an external call, or the
  in-app scheduler in `services/in_app_scheduler.py`.
* **Event triggers** — the four sources in `services/agent_tasks.py`, measured
  by the tasks they actually queued.
* **Agent task health** — the queue by status, and the failures with reasons.
* **Promoted rules** — the standing permissions in `accounting_rules`: what an
  agent may now do without asking, who allowed it, and when it last applied.
* **Connection health** — the Gmail watermark, read from `gmail_connections`
  directly rather than through the connector's own status route, so this screen
  does not move when that response shape does.

Everything runs under the caller's tenant context as `amoeba_app`, except the
`scheduled_job_runs` read, which also sees the deployment-wide rows `0057`'s policy
admits to every business.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.config import Settings
from amoeba_api.services import (
    deployment_settings,
    gmail_auth,
    scheduled_job_settings,
    scheduled_jobs,
)

#: How long a mailbox's `inbox_synced_through` may sit still before the screen
#: calls it stale. The sweep runs every fifteen minutes and advances this on
#: every mailbox it reaches, so six hours of no movement is twenty-four
#: consecutive attempts that did not happen or did not get here — a stopped
#: sweep, not a hiccup.
CONNECTION_STALE_AFTER = timedelta(hours=6)

#: Failures shown per section. Enough to see a pattern, few enough that the
#: screen stays readable and the response stays small.
_FAILURES_PER_JOB = 3
_TASK_FAILURES = 5
#: Standing permissions are rare by design; a business with more than this has
#: a different problem and the Agent Rules screen is where to look at it.
_RULES_LIMIT = 50

#: The statuses the screen calls out by name. `completed` and `running` are
#: returned too, in `counts`, but these four are the ones that mean something
#: is waiting on a person or on a scheduler.
TASK_STATUSES_OF_INTEREST = ("queued", "waiting", "failed", "skipped")


@dataclass(frozen=True)
class EventTrigger:
    """One of the four things that puts work in front of an agent by itself."""

    key: str
    name: str
    description: str
    #: The agent the source queues for. May not be registered yet, in which
    #: case its tasks are `skipped` with that reason — which is a fact about
    #: the roster, not a failure of the trigger.
    agent_key: str
    #: The `dedupe_key` prefix `services/agent_tasks.py` writes for this
    #: source. Used in preference to `input->>'event'` because the dedupe key
    #: is the source's identity — `overdue_dedupe_key` and friends exist for
    #: exactly this — and it is indexed as part of the uniqueness constraint.
    dedupe_prefix: str
    #: Where to go to see what it queued.
    related_view: str | None = None


EVENT_TRIGGERS: tuple[EventTrigger, ...] = (
    EventTrigger(
        key="invoice_overdue",
        name="An invoice goes overdue",
        description=(
            "The daily sweep finds posted invoices past their due date by the "
            "business's own calendar and queues collections follow-up for each."
        ),
        agent_key="collections",
        dedupe_prefix="invoice-overdue:",
        related_view="/invoices",
    ),
    EventTrigger(
        key="bank_transactions_imported",
        name="Bank transactions are imported",
        description=(
            "Importing a statement queues one task to match and reconcile that "
            "batch of lines."
        ),
        agent_key="ap_clerk",
        dedupe_prefix="bank-import:",
        related_view="/reconciliation",
    ),
    EventTrigger(
        key="bill_email_approved",
        name="A bill email is approved",
        description=(
            "Approving a bill or receipt out of the Gmail inbox queues the AP "
            "clerk to draft the vendor bill behind it."
        ),
        agent_key="ap_clerk",
        dedupe_prefix="inbox-item:",
        related_view="/bills",
    ),
    EventTrigger(
        key="month_end",
        name="A month ends",
        description=(
            "The first sweep after a month closes queues the month-end close for "
            "the month that just ended."
        ),
        agent_key="month_end_close",
        dedupe_prefix="month-end:",
        related_view="/agents/tasks",
    ),
)


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _age_seconds(value: datetime | None, *, now: datetime) -> float | None:
    return None if value is None else (now - _aware(value)).total_seconds()


# ── Scheduled jobs ────────────────────────────────────────────────────────────


async def _scheduled_jobs(
    session: AsyncSession,
    *,
    business_id: UUID,
    settings: Settings,
    now: datetime,
    in_app_scheduler: bool,
) -> list[dict[str, Any]]:
    """Every known job with its real last run, or the fact that it has none.

    The job list comes from the code (`scheduled_jobs.SCHEDULED_JOBS`), not
    from the rows — a job that has never run has no rows to be found by, and it
    is the most important thing on this screen.

    `in_app_scheduler` says whether this deployment runs the schedule itself.
    It is reported beside each job and never folded into `state`: a switch
    being on is a configuration, and `state` is only ever what was recorded.
    A job whose scheduler is enabled and which has still never run says exactly
    that, because that combination is a broken scheduler, not a healthy one.

    A job that is switched off reports `enabled: false` and `state: "paused"`.
    The "paused" answers a switched-off route records are not runs, so every
    read of the heartbeat here skips them: switching a job back on shows its
    last real run again, not the paused call that sat on top of it.
    """
    settings_by_job = await scheduled_job_settings.all_settings(session)
    latest = {
        row["job_key"]: scheduled_jobs.run_view(row)
        for row in (
            await session.execute(
                text(
                    f"""
                    SELECT DISTINCT ON (job_key)
                        job_key, started_at, finished_at, ok, summary, error, request_id
                    FROM amoeba.scheduled_job_runs
                    WHERE (business_id IS NULL OR business_id = :bid)
                      AND {scheduled_jobs.IS_A_RUN_SQL}
                    ORDER BY job_key, started_at DESC, id DESC
                    """
                ),
                {"bid": business_id, "not_a_run": scheduled_jobs.NOT_A_RUN_KEYS},
            )
        )
        .mappings()
        .all()
    }
    tallies = {
        row["job_key"]: row
        for row in (
            await session.execute(
                text(
                    f"""
                    SELECT
                        job_key,
                        count(*) AS runs_30d,
                        count(*) FILTER (WHERE ok IS FALSE) AS failed_30d
                    FROM amoeba.scheduled_job_runs
                    WHERE started_at >= now() - interval '30 days'
                      AND (business_id IS NULL OR business_id = :bid)
                      AND {scheduled_jobs.IS_A_RUN_SQL}
                    GROUP BY job_key
                    """
                ),
                {"bid": business_id, "not_a_run": scheduled_jobs.NOT_A_RUN_KEYS},
            )
        )
        .mappings()
        .all()
    }
    failures: dict[str, list[dict[str, Any]]] = {}
    for row in (
        (
            await session.execute(
                text(
                    """
                    SELECT job_key, started_at, finished_at, ok, summary, error, request_id
                    FROM (
                        SELECT
                            job_key, started_at, finished_at, ok, summary, error, request_id,
                            row_number() OVER (
                                PARTITION BY job_key ORDER BY started_at DESC, id DESC
                            ) AS rank
                        FROM amoeba.scheduled_job_runs
                        WHERE ok IS FALSE
                          AND (business_id IS NULL OR business_id = :bid)
                    ) ranked
                    WHERE rank <= :per_job
                    ORDER BY job_key, started_at DESC
                    """
                ),
                {"bid": business_id, "per_job": _FAILURES_PER_JOB},
            )
        )
        .mappings()
        .all()
    ):
        failures.setdefault(row["job_key"], []).append(scheduled_jobs.run_view(row))

    # Who moved each switch, by name. Same join the promoted rules use; a
    # changer the tenant context cannot see simply has no name.
    changer_ids = {st.changed_by for st in settings_by_job.values() if st.changed_by}
    changer_names: dict[UUID, str | None] = {}
    if changer_ids:
        changer_names = {
            row["id"]: row["display_name"]
            for row in (
                await session.execute(
                    text(
                        "SELECT id, display_name FROM amoeba.user_profiles "
                        "WHERE id = ANY(:ids)"
                    ),
                    {"ids": list(changer_ids)},
                )
            )
            .mappings()
            .all()
        }
    configured = scheduled_jobs.scheduler_configured(settings)
    jobs: list[dict[str, Any]] = []
    for scheduled in scheduled_jobs.SCHEDULED_JOBS:
        last_run = latest.get(scheduled.key)
        setting = settings_by_job[scheduled.key]
        state = (
            scheduled_jobs.state_of(last_run, scheduled, now=now)
            if setting.enabled
            else "paused"
        )
        tally = tallies.get(scheduled.key)
        jobs.append(
            {
                "key": scheduled.key,
                "name": scheduled.name,
                "description": scheduled.description,
                "method": scheduled.method,
                "path": scheduled.path,
                "cadence": scheduled.cadence,
                # Deployment-wide: all four scheduled routes authenticate with
                # the one scheduler token, so this is the same answer for each.
                "configured": configured,
                # What actually drove the last run, read off the row rather
                # than inferred from what is switched on. `none` when there has
                # never been a run: nothing drove it, which is not the same as
                # not knowing what did.
                "mechanism": last_run["mechanism"] if last_run else "none",
                # And what is switched on, said separately so the screen can
                # report an enabled scheduler that is not producing runs.
                "in_app_scheduler": in_app_scheduler,
                "last_run": last_run,
                # The install-wide switch, with the version the next change has
                # to quote and who last moved it (a user id; null for a default).
                "enabled": setting.enabled,
                "version": setting.version,
                "changed_at": _iso(setting.changed_at),
                "changed_by": str(setting.changed_by) if setting.changed_by else None,
                # The name to show: the id above is for the machine.
                "changed_by_name": changer_names.get(setting.changed_by)
                if setting.changed_by
                else None,
                "state": state,
                # `never_run` is not a kind of overdue. A job that has never run
                # needs a scheduler job created; a stale one needs the scheduler
                # it already has looked at.
                "never_run": state == "never_run",
                "overdue": state == "stale",
                "overdue_after": scheduled_jobs.describe_overdue(scheduled),
                "runs_30d": int(tally["runs_30d"]) if tally else 0,
                "failed_30d": int(tally["failed_30d"]) if tally else 0,
                "recent_failures": failures.get(scheduled.key, []),
                "related_view": scheduled.related_view,
            }
        )
    return jobs


# ── Event triggers ────────────────────────────────────────────────────────────


async def _event_triggers(
    session: AsyncSession, *, business_id: UUID
) -> list[dict[str, Any]]:
    """Each source, with the last task it queued and how many in 30 days.

    Counted from `agent_tasks` rather than from a log of events, because a
    queued task *is* the record of the event — `enqueue_from_event` writes one
    inside the caller's transaction, and the dedupe key says which source wrote
    it.
    """
    rows = (
        await session.execute(
            text(
                """
                SELECT
                    split_part(dedupe_key, ':', 1) AS prefix,
                    max(created_at) AS last_queued_at,
                    count(*) FILTER (
                        WHERE created_at >= now() - interval '30 days'
                    ) AS queued_30d,
                    count(*) AS queued_total
                FROM amoeba.agent_tasks
                WHERE business_id = :bid
                  AND archived_at IS NULL
                GROUP BY 1
                """
            ),
            {"bid": business_id},
        )
    ).mappings().all()
    by_prefix = {row["prefix"]: row for row in rows}

    triggers = []
    for trigger in EVENT_TRIGGERS:
        row = by_prefix.get(trigger.dedupe_prefix.rstrip(":"))
        triggers.append(
            {
                "key": trigger.key,
                "name": trigger.name,
                "description": trigger.description,
                "agent_key": trigger.agent_key,
                "last_queued_at": _iso(row["last_queued_at"]) if row else None,
                "queued_30d": int(row["queued_30d"]) if row else 0,
                "queued_total": int(row["queued_total"]) if row else 0,
                "never_fired": row is None,
                "related_view": trigger.related_view,
            }
        )
    return triggers


# ── Agent task health ─────────────────────────────────────────────────────────


#: Every status `agent_tasks` may hold, so the response always carries all of
#: them and the screen never has to decide whether a missing key means zero or
#: means "not loaded".
_ALL_TASK_STATUSES = (
    "queued",
    "running",
    "waiting",
    "completed",
    "failed",
    "skipped",
    "cancelled",
)


async def _task_health(session: AsyncSession, *, business_id: UUID) -> dict[str, Any]:
    counts = {
        row["status"]: int(row["count"])
        for row in (
            await session.execute(
                text(
                    """
                    SELECT status, count(*) AS count
                    FROM amoeba.agent_tasks
                    WHERE business_id = :bid AND archived_at IS NULL
                    GROUP BY status
                    """
                ),
                {"bid": business_id},
            )
        )
        .mappings()
        .all()
    }
    # Every status present, so the screen never has to decide whether a missing
    # key means zero or means "not loaded".
    counts = {status: counts.get(status, 0) for status in _ALL_TASK_STATUSES} | {
        status: value for status, value in counts.items() if status not in _ALL_TASK_STATUSES
    }
    failures = [
        {
            "id": str(row["id"]),
            "agent_key": row["agent_key"],
            "agent_name": row["agent_name"],
            "title": row["title"],
            "status": row["status"],
            "attempts": int(row["attempts"]),
            # A skipped task's reason is in the same column as a failed one's:
            # "no agent is registered for this key" is a reason, not an error.
            "reason": row["last_error"],
            "at": _iso(row["failed_at"]),
        }
        for row in (
            await session.execute(
                text(
                    """
                    SELECT
                        t.id, t.agent_key, a.name AS agent_name, t.title, t.status,
                        t.attempts, t.last_error,
                        COALESCE(t.completed_at, t.updated_at) AS failed_at
                    FROM amoeba.agent_tasks t
                    LEFT JOIN amoeba.agents a
                        ON a.business_id = t.business_id AND a.agent_key = t.agent_key
                    WHERE t.business_id = :bid
                      AND t.archived_at IS NULL
                      AND t.status IN ('failed', 'skipped')
                    ORDER BY COALESCE(t.completed_at, t.updated_at) DESC, t.id DESC
                    LIMIT :limit
                    """
                ),
                {"bid": business_id, "limit": _TASK_FAILURES},
            )
        )
        .mappings()
        .all()
    ]
    return {"counts": counts, "recent_failures": failures}


# ── Promoted rules ────────────────────────────────────────────────────────────


async def _promoted_rules(session: AsyncSession, *, business_id: UUID) -> list[dict[str, Any]]:
    """Standing permissions: what an agent may now do without asking.

    These are the quietest automation in the product — a person approved the
    same decision enough times that it was promoted to a rule, and from then on
    nobody is asked again. So the screen shows who authorised each one and when
    it last applied; a rule that has never applied is as interesting as a job
    that has never run.
    """
    rows = (
        await session.execute(
            text(
                """
                SELECT
                    r.id, r.pattern_key, r.reason_code, r.action, r.active,
                    r.approvals_observed, r.applications_count, r.last_applied_at,
                    r.promoted_at, r.revoked_at,
                    promoter.display_name AS promoted_by,
                    revoker.display_name AS revoked_by
                FROM amoeba.accounting_rules r
                LEFT JOIN amoeba.user_profiles promoter ON promoter.id = r.promoted_by_user_id
                LEFT JOIN amoeba.user_profiles revoker ON revoker.id = r.revoked_by_user_id
                WHERE r.business_id = :bid
                ORDER BY r.active DESC, r.promoted_at DESC, r.id
                LIMIT :limit
                """
            ),
            {"bid": business_id, "limit": _RULES_LIMIT},
        )
    ).mappings().all()
    return [
        {
            "id": str(row["id"]),
            "pattern_key": row["pattern_key"],
            "reason_code": row["reason_code"],
            "action": row["action"],
            "active": row["active"],
            "approvals_observed": int(row["approvals_observed"]),
            "applications_count": int(row["applications_count"]),
            "last_applied_at": _iso(row["last_applied_at"]),
            "promoted_at": _iso(row["promoted_at"]),
            "promoted_by": row["promoted_by"],
            "revoked_at": _iso(row["revoked_at"]),
            "revoked_by": row["revoked_by"],
        }
        for row in rows
    ]


# ── Connection health ─────────────────────────────────────────────────────────


async def _connection(
    session: AsyncSession,
    *,
    business_id: UUID,
    now: datetime,
    push_configured: bool,
) -> dict[str, Any] | None:
    """The Gmail connection's watermark and how far behind it is.

    Read straight off `gmail_connections`. The Gmail connector's own status
    route is being extended at the same time as this screen, and a dashboard
    that reports on sync must not break when the thing it reports on changes
    the shape of its response — the columns are the contract.
    """
    row = (
        await session.execute(
            text(
                """
                SELECT
                    gmail_address, is_active, inbox_synced_through,
                    pubsub_watch_expiry, created_at
                FROM amoeba.gmail_connections
                WHERE business_id = :bid
                """
            ),
            {"bid": business_id},
        )
    ).mappings().one_or_none()
    if row is None:
        return None

    synced_through = row["inbox_synced_through"]
    stale_seconds = _age_seconds(synced_through, now=now)
    watch_expiry = row["pubsub_watch_expiry"]
    if synced_through is None:
        state = "never_synced"
    elif stale_seconds is not None and stale_seconds > CONNECTION_STALE_AFTER.total_seconds():
        state = "stale"
    else:
        state = "synced"
    return {
        "gmail_address": row["gmail_address"],
        "is_active": row["is_active"],
        "connected_at": _iso(row["created_at"]),
        "inbox_synced_through": _iso(synced_through),
        "stale_seconds": stale_seconds,
        "state": state,
        "stale_after_hours": int(CONNECTION_STALE_AFTER.total_seconds() // 3600),
        "watch_expires_at": _iso(watch_expiry),
        # A watch Google has already dropped is silent: mail simply stops
        # arriving, which is half of the incident this screen exists for.
        "watch_expired": bool(watch_expiry is not None and _aware(watch_expiry) <= now),
        "watch_registered": watch_expiry is not None,
        # Whether a watch could exist at all. Without it, a mailbox that was
        # never armed and a deployment that has no Pub/Sub topic read the same
        # on this screen, and they are fixed in different places: the first by
        # the renewal job, the second under Settings → Setup.
        "push_configured": push_configured,
    }


# ── The screen ────────────────────────────────────────────────────────────────


async def overview(
    session: AsyncSession,
    *,
    business_id: UUID,
    settings: Settings,
    can_control: bool = False,
) -> dict[str, Any]:
    """Everything the Automations screen shows, for one business.

    `can_control` is decided by the route, which knows the caller: whether they
    may flip a job's switch. It defaults to False so a caller that has not
    asked the question is never told the answer is yes.
    """
    now = datetime.now(UTC)
    # Which mechanism this deployment has been told to use. Read here and
    # passed down, rather than asked once per job: it is one setting, and the
    # answer must not be able to differ between two rows of the same screen.
    in_app_scheduler = await deployment_settings.effective_bool(
        session, deployment_settings.IN_APP_SCHEDULER, settings=settings
    )
    # The other half of "is anything running at all": whether this deployment
    # can be pushed to. Read here for the same reason, since the connection
    # section and the watch-renewal job must not disagree about it.
    push_configured = await gmail_auth.push_configured(session, settings)
    return {
        "generated_at": now.isoformat(),
        "can_control": can_control,
        "scheduler_configured": scheduled_jobs.scheduler_configured(settings),
        # Enabled, which is all this says. Whether it has run anything is per
        # job, and recorded.
        "in_app_scheduler": in_app_scheduler,
        "scheduled_jobs": await _scheduled_jobs(
            session,
            business_id=business_id,
            settings=settings,
            now=now,
            in_app_scheduler=in_app_scheduler,
        ),
        "event_triggers": await _event_triggers(session, business_id=business_id),
        "task_health": await _task_health(session, business_id=business_id),
        "promoted_rules": await _promoted_rules(session, business_id=business_id),
        "connection": await _connection(
            session,
            business_id=business_id,
            now=now,
            push_configured=push_configured,
        ),
    }
