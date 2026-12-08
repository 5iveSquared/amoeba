"""The agent task queue: work that arrives by itself.

Events — an invoice going overdue, a bank statement imported, a bill approved
out of the inbox, a month ending — put a row on `agent_tasks`. The scheduler
endpoint runs the due ones through the agent runtime (`runner.run_agent`), as
the agent, under the business's own tenant context.

Three rules shape everything here:

* **Enqueueing never hurts the thing that caused it.** It is one INSERT on the
  caller's transaction, inside a savepoint, with no model call. A failure is
  logged and swallowed by `enqueue_from_event`; the person's approval or import
  goes through regardless.
* **The same event is one task.** Every task carries a dedupe key, unique per
  (business, agent_key). Re-running a sweep is free.
* **One task never stops another.** Each task is claimed, run and recorded in
  its own transactions, so a failure is that task's `last_error` and nothing
  more.

Tasks name their agent by key, so events can queue work for agents that do not
exist yet (Wave 3's `ap_clerk`, `collections`, `month_end_close`). Such a task
is marked `skipped` with the reason, and revived the next time the same event is
enqueued once the agent is registered.

Statuses: `queued` → `running` → `completed` | `failed`, with `waiting` for a
paused agent or a spent AI budget (re-checked later, no attempt spent),
`skipped` for an unknown agent, and `cancelled` by a person.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from amoeba_api.api.dependencies import establish_tenant_context, establish_worker_context
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import business_automation
from amoeba_api.services.agent_runtime import store
from amoeba_api.services.agent_runtime.store import AgentUnavailable

logger = logging.getLogger(__name__)

STATUSES = ("queued", "running", "waiting", "completed", "failed", "skipped", "cancelled")
#: The statuses a person may cancel from. A running task is the runtime's.
CANCELLABLE = ("queued", "waiting")

#: A task is tried at most this many times before it is `failed`.
MAX_ATTEMPTS = 4
#: Retry delay after the n-th failed attempt: BASE * 2**(n-1), capped.
RETRY_BASE = timedelta(minutes=5)
RETRY_MAX = timedelta(hours=6)
#: A `waiting` task (paused agent, spent budget) is looked at again after this.
WAITING_RECHECK = timedelta(hours=1)
#: A `running` task not touched for this long belongs to a worker that died.
#: Longer than any run the iteration limit allows.
RUNNING_STALE_AFTER = timedelta(hours=1)

#: Agent keys the Wave 2 event sources queue for.
AP_CLERK = "ap_clerk"
COLLECTIONS = "collections"
MONTH_END_CLOSE = "month_end_close"

#: Email classifications that are bills to pay. Matches the inbox approve
#: path, which drafts a vendor bill for exactly these.
BILL_LIKE_CLASSIFICATIONS = ("bill", "receipt")

#: At most this many overdue invoices are queued per business per sweep, so
#: one business with a large backlog cannot use up the scheduler's time. The
#: rest are picked up by the next sweep.
OVERDUE_SWEEP_CAP = 200

_TITLE_MAX = 300
_ERROR_MAX = 1000


# ── Enqueueing ────────────────────────────────────────────────────────────────


def _registered_agent_keys() -> set[str]:
    from amoeba_api.services.agent_runtime.system_agents import system_agents

    return {definition.agent_key for definition in system_agents()}


async def _revivable(session: AsyncSession, *, business_id: UUID, agent_key: str) -> bool:
    """Whether a `skipped` task for this key should be queued again now."""
    if agent_key in _registered_agent_keys():
        return True
    return (await session.execute(text("""
        SELECT EXISTS (
            SELECT 1 FROM amoeba.agents
            WHERE business_id = :bid AND agent_key = :key AND archived_at IS NULL
        )
    """), {"bid": business_id, "key": agent_key})).scalar_one()


async def enqueue_task(
    session: AsyncSession,
    *,
    business_id: UUID,
    agent_key: str,
    title: str,
    input: dict,
    dedupe_key: str,
    scheduled_at: datetime | None = None,
) -> UUID | None:
    """Queue one piece of work. Returns its id, or None when it is already queued.

    Idempotent on `(business_id, agent_key, dedupe_key)`. The one exception is
    a task that was `skipped` because its agent did not exist: once that agent
    is registered, enqueueing the same event again puts it back in the queue.

    Written on the caller's transaction and never commits.
    """
    if not agent_key or len(agent_key) > 100:
        raise ValueError("agent_key must be 1-100 characters")
    if not dedupe_key or len(dedupe_key) > 300:
        raise ValueError("dedupe_key must be 1-300 characters")
    revivable = await _revivable(session, business_id=business_id, agent_key=agent_key)
    return (await session.execute(text("""
        INSERT INTO amoeba.agent_tasks (
            business_id, agent_key, title, input, dedupe_key, scheduled_at, status
        ) VALUES (
            :bid, :key, :title, CAST(:input AS jsonb), :dedupe, :scheduled_at, 'queued'
        )
        ON CONFLICT (business_id, agent_key, dedupe_key) DO UPDATE
        SET status = 'queued',
            title = EXCLUDED.title,
            input = EXCLUDED.input,
            scheduled_at = EXCLUDED.scheduled_at,
            attempts = 0,
            next_attempt_at = NULL,
            last_error = NULL,
            result = NULL,
            started_at = NULL,
            completed_at = NULL
        WHERE agent_tasks.status = 'skipped' AND CAST(:revivable AS boolean)
        RETURNING id
    """), {
        "bid": business_id,
        "key": agent_key,
        "title": title[:_TITLE_MAX],
        "input": store.dumps(input or {}),
        "dedupe": dedupe_key,
        "scheduled_at": scheduled_at,
        "revivable": revivable,
    })).scalar_one_or_none()


async def enqueue_from_event(session: AsyncSession, **kwargs: Any) -> UUID | None:
    """`enqueue_task` for event hooks: it can never break the caller.

    Runs in a savepoint so a failed insert does not abort the caller's
    transaction, and swallows (but logs) any error. The action that raised the
    event — approving a bill, importing a statement — matters more than the
    follow-up work it would have queued.
    """
    try:
        async with session.begin_nested():
            return await enqueue_task(session, **kwargs)
    except Exception:  # noqa: BLE001 - see docstring
        logger.warning(
            "agent_tasks.enqueue-failed",
            extra={
                "business_id": str(kwargs.get("business_id")),
                "agent_key": kwargs.get("agent_key"),
                "dedupe_key": kwargs.get("dedupe_key"),
            },
            exc_info=True,
        )
        return None


# ── Event sources ─────────────────────────────────────────────────────────────


async def enqueue_bill_approved(
    session: AsyncSession, *, business_id: UUID, item: dict[str, Any]
) -> UUID | None:
    """A bill-like email was approved into the inbox → the AP clerk."""
    if item.get("classification") not in BILL_LIKE_CLASSIFICATIONS:
        return None
    vendor = item.get("extracted_vendor") or item.get("sender_email") or "a vendor"
    return await enqueue_from_event(
        session,
        business_id=business_id,
        agent_key=AP_CLERK,
        title=f"Process approved {item['classification']} from {vendor}",
        input={
            "event": "inbox_item_approved",
            "email_inbox_item_id": item["id"],
            "classification": item["classification"],
            "vendor": item.get("extracted_vendor"),
            "sender_email": item.get("sender_email"),
            "amount": item.get("extracted_amount"),
            "currency": item.get("extracted_currency"),
            "due_date": item.get("extracted_due_date"),
        },
        dedupe_key=f"inbox-item:{item['id']}",
    )


def bank_import_batch_key(*, bank_account_id: UUID, identities: list[str]) -> str:
    """A stable name for one import: the account plus what it actually imported.

    Imports have no batch row of their own. The set of row identities (the
    bank's id, or the statement fingerprint) is what makes an import this
    import, so the same rows imported again — which the duplicate check
    already turns into zero new rows — name the same batch.
    """
    import hashlib

    digest = hashlib.sha256("\n".join(sorted(identities)).encode("utf-8")).hexdigest()[:32]
    return f"bank-import:{bank_account_id}:{digest}"


async def enqueue_bank_import(
    session: AsyncSession,
    *,
    business_id: UUID,
    bank_account_id: UUID,
    identities: list[str],
    dates: list[date],
) -> UUID | None:
    """Bank transactions were imported → the AP clerk, to match and reconcile."""
    if not identities:
        return None
    return await enqueue_from_event(
        session,
        business_id=business_id,
        agent_key=AP_CLERK,
        title=f"Match {len(identities)} imported bank transaction{'s' if len(identities) != 1 else ''}",
        input={
            "event": "bank_transactions_imported",
            "bank_account_id": bank_account_id,
            "imported": len(identities),
            "from_date": min(dates) if dates else None,
            "to_date": max(dates) if dates else None,
        },
        dedupe_key=bank_import_batch_key(bank_account_id=bank_account_id, identities=identities),
    )


def overdue_dedupe_key(invoice_id: UUID, due_date: date) -> str:
    # The due date is part of the event: an invoice whose due date is moved and
    # which then goes overdue again is a new piece of collections work.
    return f"invoice-overdue:{invoice_id}:{due_date.isoformat()}"


def month_end_dedupe_key(month_start: date) -> str:
    return f"month-end:{month_start:%Y-%m}"


async def sweep_overdue_invoices(session: AsyncSession, *, business_id: UUID) -> int:
    """Queue collections work for each unpaid invoice past its due date.

    "Past due" is by the business's own calendar. Invoices already queued are
    filtered out in the same query, so a sweep over a quiet business is one
    SELECT. Runs under that business's tenant context.
    """
    revivable = await _revivable(session, business_id=business_id, agent_key=COLLECTIONS)
    rows = (await session.execute(text("""
        SELECT i.id, i.invoice_number, i.due_date, i.amount_due, i.currency, i.customer_id
        FROM amoeba.invoices i
        WHERE i.business_id = :bid
          AND i.status = 'posted'
          AND i.amount_due > 0
          AND i.archived_at IS NULL
          AND i.due_date IS NOT NULL
          AND i.due_date < (
              SELECT (now() AT TIME ZONE b.timezone)::date
              FROM amoeba.businesses b WHERE b.id = :bid
          )
          AND NOT EXISTS (
              SELECT 1 FROM amoeba.agent_tasks t
              WHERE t.business_id = i.business_id
                AND t.agent_key = :key
                AND t.dedupe_key = 'invoice-overdue:' || i.id::text || ':' || to_char(i.due_date, 'YYYY-MM-DD')
                AND (t.status <> 'skipped' OR NOT CAST(:revivable AS boolean))
          )
        ORDER BY i.due_date, i.id
        LIMIT :cap
    """), {
        "bid": business_id, "key": COLLECTIONS, "revivable": revivable, "cap": OVERDUE_SWEEP_CAP,
    })).mappings().all()
    queued = 0
    for row in rows:
        task_id = await enqueue_task(
            session,
            business_id=business_id,
            agent_key=COLLECTIONS,
            title=f"Follow up overdue invoice {row['invoice_number']}",
            input={
                "event": "invoice_overdue",
                "invoice_id": row["id"],
                "invoice_number": row["invoice_number"],
                "customer_id": row["customer_id"],
                "due_date": row["due_date"],
                "amount_due": row["amount_due"],
                "currency": row["currency"],
            },
            dedupe_key=overdue_dedupe_key(row["id"], row["due_date"]),
        )
        queued += task_id is not None
    return queued


async def sweep_month_end(session: AsyncSession, *, business_id: UUID) -> int:
    """Queue the close for the month that just ended, by the business's calendar.

    Only for a business that existed before that month ended: a business set
    up on the 14th has no previous month to close.
    """
    row = (await session.execute(text("""
        SELECT
            (date_trunc('month', now() AT TIME ZONE timezone) - interval '1 month')::date AS month_start,
            (date_trunc('month', now() AT TIME ZONE timezone) - interval '1 day')::date AS month_end,
            created_at < (date_trunc('month', now() AT TIME ZONE timezone) AT TIME ZONE timezone) AS existed
        FROM amoeba.businesses WHERE id = :bid
    """), {"bid": business_id})).mappings().one_or_none()
    if row is None or not row["existed"]:
        return 0
    month_start: date = row["month_start"]
    task_id = await enqueue_task(
        session,
        business_id=business_id,
        agent_key=MONTH_END_CLOSE,
        title=f"Close the books for {month_start:%B %Y}",
        input={
            "event": "month_ended",
            "month": f"{month_start:%Y-%m}",
            "period_start": month_start,
            "period_end": row["month_end"],
        },
        dedupe_key=month_end_dedupe_key(month_start),
    )
    return int(task_id is not None)


async def run_sweeps(
    *, session_factory: async_sessionmaker[AsyncSession], deadline: float | None = None
) -> dict[str, Any]:
    """Run the overdue and month-end sweeps for every business.

    One transaction per business, under that business's tenant context; a
    business whose sweep fails is reported and the rest carry on.
    """
    async with session_factory() as session:
        await establish_worker_context(session)
        business_ids = list((await session.execute(text(
            "SELECT business_id FROM amoeba.agent_task_sweep_businesses()"
        ))).scalars().all())
        await session.commit()

    outcome: dict[str, Any] = {"businesses": 0, "overdue_invoices": 0, "month_end": 0, "errors": []}
    for business_id in business_ids:
        if deadline is not None and time.monotonic() >= deadline:
            outcome["errors"].append("time budget reached before every business was swept")
            break
        async with session_factory() as session:
            try:
                await establish_tenant_context(session, business_id)
                if not await business_automation.enabled(
                    session, business_id=business_id, key=business_automation.INHOUSE_AGENTS
                ):
                    # This business's agent work is done elsewhere (by Claude
                    # through the connector); queue nothing for its own agents.
                    await session.commit()
                    continue
                overdue = await sweep_overdue_invoices(session, business_id=business_id)
                month_end = await sweep_month_end(session, business_id=business_id)
                await session.commit()
            except Exception as exc:  # noqa: BLE001 - one business never stops the sweep
                await session.rollback()
                logger.warning(
                    "agent_tasks.sweep-failed",
                    extra={"business_id": str(business_id)},
                    exc_info=True,
                )
                outcome["errors"].append(f"{business_id}: {type(exc).__name__}")
                continue
        outcome["businesses"] += 1
        outcome["overdue_invoices"] += overdue
        outcome["month_end"] += month_end
    return outcome


# ── Claiming and running ──────────────────────────────────────────────────────


def retry_delay(attempts: int) -> timedelta:
    """Exponential backoff after the `attempts`-th failure."""
    return min(RETRY_BASE * (2 ** max(attempts - 1, 0)), RETRY_MAX)


async def claim_next(session: AsyncSession, *, business_id: UUID) -> dict[str, Any] | None:
    """Claim the business's most urgent due task, or None.

    `FOR UPDATE SKIP LOCKED`: two workers asking at once get different tasks,
    never the same one. The claim marks the task `running` and spends an
    attempt; the caller commits it before running anything, so a worker that
    dies mid-run leaves a `running` row that is reclaimed once stale rather
    than a lock held for the length of a model conversation.
    """
    stale_before = datetime.now(UTC) - RUNNING_STALE_AFTER
    row = (await session.execute(text("""
        SELECT id
        FROM amoeba.agent_tasks
        WHERE business_id = :bid
          AND (
                (status IN ('queued', 'waiting')
                 AND COALESCE(next_attempt_at, scheduled_at, created_at) <= now())
             OR (status = 'running' AND updated_at < :stale_before)
          )
        ORDER BY priority, COALESCE(next_attempt_at, scheduled_at, created_at), created_at, id
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    """), {"bid": business_id, "stale_before": stale_before})).scalar_one_or_none()
    if row is None:
        return None
    claimed = (await session.execute(text("""
        UPDATE amoeba.agent_tasks
        SET status = 'running', attempts = attempts + 1, started_at = now(),
            next_attempt_at = NULL
        WHERE business_id = :bid AND id = :id
        RETURNING id, agent_key, title, input, attempts
    """), {"bid": business_id, "id": row})).mappings().one()
    return {**dict(claimed), "input": store.from_json(claimed["input"]) or {}}


async def _finish(
    session: AsyncSession,
    *,
    business_id: UUID,
    task: dict[str, Any],
    status: str,
    run: dict[str, Any] | None = None,
    error: str | None = None,
    next_attempt_at: datetime | None = None,
    refund_attempt: bool = False,
) -> None:
    pending = ((run or {}).get("output") or {}).get("pending_approvals") or []
    await session.execute(text("""
        UPDATE amoeba.agent_tasks
        SET status = :status,
            agent_id = COALESCE(
                (SELECT a.id FROM amoeba.agents a
                  WHERE a.business_id = :bid AND a.agent_key = :key),
                agent_id),
            agent_run_id = COALESCE(CAST(:run_id AS uuid), agent_run_id),
            approval_request_id = COALESCE(CAST(:approval_id AS uuid), approval_request_id),
            result = COALESCE(CAST(:result AS jsonb), result),
            last_error = :error,
            next_attempt_at = :next_attempt_at,
            attempts = CASE WHEN CAST(:refund AS boolean) THEN greatest(attempts - 1, 0) ELSE attempts END,
            completed_at = CASE WHEN CAST(:status AS text) IN ('completed', 'failed', 'skipped')
                                THEN now() ELSE NULL END
        WHERE business_id = :bid AND id = :id AND status = 'running'
    """), {
        "bid": business_id,
        "id": task["id"],
        "key": task["agent_key"],
        "status": status,
        "run_id": (run or {}).get("run_id"),
        "approval_id": str(pending[0]) if pending else None,
        "result": store.dumps(run) if run is not None else None,
        "error": error[:_ERROR_MAX] if error else None,
        "next_attempt_at": next_attempt_at,
        "refund": refund_attempt,
    })


def _run_outcome(run: dict[str, Any]) -> str:
    status = run.get("status")
    if status in ("completed", "awaiting_approval"):
        # Awaiting approval is the agent's part done: what is left is a
        # person's decision, tracked in the Approval Center, not queue work.
        return "completed"
    if status == "budget_exceeded":
        return "waiting"
    return "error"


def _is_wait(exc: Exception) -> bool:
    """Errors that mean "not now" rather than "this task is broken".

    The agent was paused or the budget spent between the checks and the run
    (`AgentUnavailable`), or this deployment has no model key yet. Neither is
    fixed by retrying sooner, and neither should use up the task's attempts.
    """
    return isinstance(exc, AgentUnavailable) or (
        isinstance(exc, ApplicationError) and exc.problem_type == "agents-not-configured"
    )


def _run_error(run: dict[str, Any]) -> str:
    output = run.get("output") or {}
    return f"The run ended with status {run.get('status')}." + (
        f" {output.get('text')}" if isinstance(output, dict) and output.get("text") else ""
    )


async def _finalize_worker_run(
    session: AsyncSession, *, business_id: UUID, task: dict[str, Any], run: dict[str, Any]
) -> dict[str, Any]:
    """Let a worker agent shape its run's final output, if it defines how.

    A worker module may define `finalize_run(session, *, business_id, task,
    run) -> run` — the month-end close attaches its structured close report
    this way. It runs on the run's own transaction, so the report is stored on
    the run and as the task result together, or not at all.
    """
    import importlib

    from amoeba_api.services.agent_runtime import workers

    if task["agent_key"] not in workers.WORKER_MODULES:
        return run
    try:
        module = importlib.import_module(f"{workers.__name__}.{task['agent_key']}")
    except ModuleNotFoundError:
        return run
    finalize = getattr(module, "finalize_run", None)
    if finalize is None:
        return run
    try:
        # A savepoint: a report that cannot be built must not lose the run.
        async with session.begin_nested():
            return await finalize(session, business_id=business_id, task=task, run=run)
    except Exception:  # noqa: BLE001 - the run stands without its report
        logger.warning(
            "agent_tasks.finalize-failed",
            extra={"business_id": str(business_id), "task_id": str(task["id"])},
            exc_info=True,
        )
        return run


async def _attempt(
    session: AsyncSession, *, business_id: UUID, task: dict[str, Any], client: Any
) -> tuple[str, dict[str, Any] | None, str | None]:
    """Run one claimed task. Returns (outcome, run, reason); never commits."""
    from amoeba_api.services.agent_runtime import runner
    from amoeba_api.services.agent_runtime.system_agents import ensure_system_agents

    await ensure_system_agents(session, business_id=business_id)
    agent = await store.load_agent(session, business_id=business_id, agent_key=task["agent_key"])
    if agent is None or agent["archived_at"] is not None:
        return "skipped", None, f"No agent called {task['agent_key']} is registered in this business."
    if not store.is_runnable(agent):
        return "waiting", None, f"The {task['agent_key']} agent is {agent['status']}."
    budget = await store.budget_status(session, business_id=business_id)
    if budget["exceeded"]:
        return "waiting", None, (
            f"The AI budget is spent ({budget['spent']} of {budget['cap']} this month)."
        )

    run = await runner.run_agent(
        session,
        business_id=business_id,
        agent_key=task["agent_key"],
        trigger_type="task",
        input={**task["input"], "agent_task_id": task["id"], "title": task["title"]},
        acting_user_id=None,
        client=client,
    )
    run = await _finalize_worker_run(session, business_id=business_id, task=task, run=run)
    outcome = _run_outcome(run)
    if outcome == "waiting":
        return outcome, run, "The AI budget ran out during the run."
    if outcome == "error":
        return outcome, run, _run_error(run)
    return outcome, run, None


async def _process_one(
    session_factory: async_sessionmaker[AsyncSession], *, business_id: UUID, client: Any
) -> str | None:
    """Claim, run and record one task for a business. Returns its outcome."""
    async with session_factory() as session:
        await establish_tenant_context(session, business_id)
        if not await business_automation.enabled(
            session, business_id=business_id, key=business_automation.INHOUSE_AGENTS
        ):
            # Switched off: a queued task waits, unclaimed and with no attempt
            # spent, until the business turns its agents back on.
            await session.commit()
            return None
        task = await claim_next(session, business_id=business_id)
        await session.commit()
    if task is None:
        return None

    failure: str | None = None
    async with session_factory() as session:
        try:
            await establish_tenant_context(session, business_id)
            outcome, run, reason = await _attempt(
                session, business_id=business_id, task=task, client=client
            )
            if outcome == "error":
                # A run that ended badly is still recorded, then retried.
                failure = reason
                await session.commit()
            else:
                await _finish(
                    session,
                    business_id=business_id,
                    task=task,
                    status=outcome,
                    run=run,
                    error=reason,
                    next_attempt_at=(
                        datetime.now(UTC) + WAITING_RECHECK if outcome == "waiting" else None
                    ),
                    refund_attempt=outcome == "waiting" and run is None,
                )
                await session.commit()
                return outcome
        except Exception as exc:  # noqa: BLE001 - one task's failure is its own
            await session.rollback()
            if _is_wait(exc):
                async with session_factory() as retry:
                    await establish_tenant_context(retry, business_id)
                    await _finish(
                        retry, business_id=business_id, task=task, status="waiting",
                        error=exc.detail, next_attempt_at=datetime.now(UTC) + WAITING_RECHECK,
                        refund_attempt=True,
                    )
                    await retry.commit()
                return "waiting"
            logger.warning(
                "agent_tasks.run-failed",
                extra={"business_id": str(business_id), "task_id": str(task["id"])},
                exc_info=True,
            )
            failure = exc.detail if isinstance(exc, ApplicationError) else f"{type(exc).__name__}: {exc}"
            run = None

    exhausted = task["attempts"] >= MAX_ATTEMPTS
    async with session_factory() as session:
        await establish_tenant_context(session, business_id)
        await _finish(
            session,
            business_id=business_id,
            task=task,
            status="failed" if exhausted else "queued",
            run=run,
            error=failure,
            next_attempt_at=None if exhausted else datetime.now(UTC) + retry_delay(task["attempts"]),
        )
        await session.commit()
    return "failed" if exhausted else "retrying"


async def process_due_tasks(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    limit: int,
    deadline: float | None = None,
    client: Any = None,
) -> dict[str, Any]:
    """Run up to `limit` due tasks across every business, oldest first.

    Businesses take turns — one task each per round — so one business's
    backlog cannot starve the rest. `deadline` is a `time.monotonic()` value
    after which no new task is started. `client` is the Anthropic client (a
    fake in tests); None means the runtime's default.
    """
    async with session_factory() as session:
        await establish_worker_context(session)
        business_ids = list((await session.execute(text("""
            SELECT business_id FROM amoeba.agent_task_due_businesses(:stale_before, :limit)
        """), {
            "stale_before": datetime.now(UTC) - RUNNING_STALE_AFTER,
            "limit": max(limit, 0),
        })).scalars().all())
        await session.commit()

    counts: Counter[str] = Counter()
    errors: list[str] = []
    processed = 0
    stopped: str | None = None
    active = list(business_ids)
    while active and stopped is None:
        still_active: list[UUID] = []
        for business_id in active:
            if processed >= limit:
                stopped = "limit"
                break
            if deadline is not None and time.monotonic() >= deadline:
                stopped = "time"
                break
            try:
                outcome = await _process_one(session_factory, business_id=business_id, client=client)
            except Exception as exc:  # noqa: BLE001 - recording failed; move on
                logger.warning(
                    "agent_tasks.process-failed", extra={"business_id": str(business_id)}, exc_info=True
                )
                errors.append(f"{business_id}: {type(exc).__name__}")
                continue
            if outcome is None:
                continue
            processed += 1
            counts[outcome] += 1
            still_active.append(business_id)
        active = still_active

    return {
        "businesses": len(business_ids),
        "processed": processed,
        "completed": counts["completed"],
        "waiting": counts["waiting"],
        "skipped": counts["skipped"],
        "retrying": counts["retrying"],
        "failed": counts["failed"],
        "stopped": stopped,
        "errors": errors,
    }


# ── Reading and cancelling ────────────────────────────────────────────────────


_PAGE_DEFAULT = 50
_PAGE_MAX = 200


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _task_view(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "agent_key": row["agent_key"],
        "agent_name": row["agent_name"],
        "title": row["title"],
        "status": row["status"],
        "priority": row["priority"],
        "input": store.jsonable(store.from_json(row["input"]) or {}),
        "scheduled_at": _iso(row["scheduled_at"]),
        "next_attempt_at": _iso(row["next_attempt_at"]),
        "attempts": int(row["attempts"]),
        "max_attempts": MAX_ATTEMPTS,
        "last_error": row["last_error"],
        "agent_run_id": str(row["agent_run_id"]) if row["agent_run_id"] else None,
        "approval_request_id": str(row["approval_request_id"]) if row["approval_request_id"] else None,
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        "started_at": _iso(row["started_at"]),
        "completed_at": _iso(row["completed_at"]),
        "cancellable": row["status"] in CANCELLABLE,
    }


_TASK_COLUMNS = """
    t.id, t.agent_key, a.name AS agent_name, t.title, t.status, t.priority, t.input,
    t.scheduled_at, t.next_attempt_at, t.attempts, t.last_error, t.agent_run_id,
    t.approval_request_id, t.created_at, t.updated_at, t.started_at, t.completed_at
"""


async def list_tasks(
    session: AsyncSession,
    *,
    business_id: UUID,
    status: str | None,
    agent_key: str | None,
    before: datetime | None,
    limit: int | None,
) -> dict[str, Any]:
    page = max(1, min(limit or _PAGE_DEFAULT, _PAGE_MAX))
    rows = (await session.execute(text(f"""
        SELECT {_TASK_COLUMNS}
        FROM amoeba.agent_tasks t
        LEFT JOIN amoeba.agents a ON a.business_id = t.business_id AND a.agent_key = t.agent_key
        WHERE t.business_id = :bid
          AND t.archived_at IS NULL
          AND (CAST(:status AS text) IS NULL OR t.status = :status)
          AND (CAST(:key AS text) IS NULL OR t.agent_key = :key)
          AND (CAST(:before AS timestamptz) IS NULL OR t.created_at < :before)
        ORDER BY t.created_at DESC, t.id DESC
        LIMIT :limit
    """), {
        "bid": business_id, "status": status, "key": agent_key, "before": before, "limit": page + 1,
    })).mappings().all()
    items = [_task_view(row) for row in rows[:page]]
    return {"items": items, "next_before": items[-1]["created_at"] if len(rows) > page else None}


async def cancel_task(
    session: AsyncSession,
    *,
    business_id: UUID,
    task_id: UUID,
    principal: Any,
    request_id: str,
) -> dict[str, Any]:
    """Cancel a task that has not started. Audited; never commits."""
    from amoeba_api.services.audit import append_audit_event

    current = (await session.execute(text("""
        SELECT id, agent_key, status, title FROM amoeba.agent_tasks
        WHERE business_id = :bid AND id = :id AND archived_at IS NULL
        FOR UPDATE
    """), {"bid": business_id, "id": task_id})).mappings().one_or_none()
    if current is None:
        raise ApplicationError(
            status_code=404, problem_type="agent-task-not-found",
            title="Task not found", detail="There is no such task in this business.",
        )
    if current["status"] not in CANCELLABLE:
        raise ApplicationError(
            status_code=409, problem_type="agent-task-not-cancellable",
            title="Task cannot be cancelled",
            detail=f"This task is {current['status']}. Only queued or waiting tasks can be cancelled.",
        )
    await session.execute(text("""
        UPDATE amoeba.agent_tasks
        SET status = 'cancelled', next_attempt_at = NULL, completed_at = now()
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": task_id})
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="agent_task.cancelled",
        resource_type="agent_task",
        resource_id=task_id,
        before_state={"agent_key": current["agent_key"], "status": current["status"], "title": current["title"]},
        after_state={"agent_key": current["agent_key"], "status": "cancelled", "title": current["title"]},
        request_id=request_id,
    )
    row = (await session.execute(text(f"""
        SELECT {_TASK_COLUMNS}
        FROM amoeba.agent_tasks t
        LEFT JOIN amoeba.agents a ON a.business_id = t.business_id AND a.agent_key = t.agent_key
        WHERE t.business_id = :bid AND t.id = :id
    """), {"bid": business_id, "id": task_id})).mappings().one()
    return _task_view(row)
