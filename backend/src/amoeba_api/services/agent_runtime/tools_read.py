"""Read tools for the questions a person opens Amoeba to answer.

Same rule as `tools_builtin`: each handler calls the function a screen already
calls and returns what it returned. Nothing here writes. In particular
`briefing.get` never advances the person's "since you last looked" watermark —
asking Claude about the business must not use up the window their home screen
is about to show them.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import store
from amoeba_api.services.agent_runtime.registry import Actor, ToolSpec, register
from amoeba_api.services.agent_runtime.tools_builtin import (
    _business_access,
    _date,
    _limit,
    _schema,
)

_MAX_ROWS = 50
_DEFAULT_ROWS = 25
_MAX_SINCE_DAYS = 31
_DEFAULT_SINCE_DAYS = 7


def _require_person(actor: Actor) -> None:
    """The briefing and tax prep depend on who is asking.

    What "needs you" and what a person may act on come from their membership,
    and an agent has none. Answering anyway would show an agent a stranger's-eye
    view that no person sees.
    """
    if actor.principal is None or actor.access is None or actor.access.membership_id is None:
        raise ApplicationError(
            status_code=403,
            problem_type="person-required",
            title="Needs a person",
            detail=(
                "This tool reads what a specific person may see, so it only runs "
                "on a person's behalf."
            ),
        )


def _uuid(value: Any, field: str) -> UUID:
    try:
        return UUID(str(value))
    except ValueError:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-tool-input",
            title=f"Invalid {field}",
            detail=f"{field} must be an id as returned by another tool.",
        ) from None


def _rows(value: Any) -> int:
    return min(_limit(value), _MAX_ROWS)


async def _briefing_get(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    since_days: int = _DEFAULT_SINCE_DAYS,
) -> dict:
    from amoeba_api.core.config import get_settings
    from amoeba_api.services import briefing

    _require_person(actor)
    now = datetime.now(UTC)
    since = now - timedelta(days=since_days)
    # `record_read` is deliberately not called: the window is the caller's
    # choice here, and the watermark belongs to the home screen.
    result = await briefing.for_business(
        session,
        access=actor.access,  # type: ignore[arg-type]
        principal=actor.principal,  # type: ignore[arg-type]
        settings=get_settings(),
        now=now,
        since=since,
    )
    parts = dataclasses.asdict(result)
    return store.jsonable({
        "needs_you": briefing.rank(parts["needs_you"]),
        "approvals": parts["approvals"],
        "since": parts["since"],
        "money": parts["money"],
        "window": {"from": since, "to": now},
    })


async def _tax_prep_get(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    period_id: str | None = None,
) -> dict:
    # The route holds the one definition of which period tax prep lands on and
    # what "ready" means; calling it keeps this tool from drifting from the page.
    from amoeba_api.api.v1.endpoints.tax import get_tax_prep

    _require_person(actor)
    response = await get_tax_prep(
        access=actor.access,  # type: ignore[arg-type]
        _principal=actor.principal,  # type: ignore[arg-type]
        session=session,
        period_id=_uuid(period_id, "period_id") if period_id else None,
    )
    return store.jsonable(response.data)


async def _reconciliation_status(
    session: AsyncSession, *, business_id: UUID, actor: Actor
) -> dict:
    from amoeba_api.services.reconciliation import reconciliation_status

    accounts = await reconciliation_status(session, business_id=business_id)
    return store.jsonable({"accounts": accounts})


async def _reconciliations_list(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    bank_account_id: str | None = None,
    open_only: bool = False,
) -> dict:
    """Every reconciliation with its id, so a later call can work on one.

    Only the call that started a reconciliation used to learn its id, so a new
    conversation could see that one was open but not reach it.
    """
    from amoeba_api.api.v1.endpoints.accounting import ReconciliationSummary
    from amoeba_api.services.reconciliation import list_bank_accounts, list_reconciliations

    accounts = await list_bank_accounts(session, business_id=business_id, include_archived=True)
    if bank_account_id:
        wanted = _uuid(bank_account_id, "bank_account_id")
        accounts = [account for account in accounts if account["id"] == wanted]
    rows: list[dict[str, Any]] = []
    for account in accounts:
        for row in await list_reconciliations(
            session, business_id=business_id, bank_account_id=account["id"]
        ):
            if open_only and row["status"] not in ("draft", "reopened"):
                continue
            summary = ReconciliationSummary.model_validate(row).model_dump(mode="json")
            rows.append({**summary, "bank_account_name": account["account_name"]})
    return store.jsonable({"reconciliations": rows})


async def _reconciliation_get(
    session: AsyncSession, *, business_id: UUID, actor: Actor, reconciliation_id: str
) -> dict:
    """Where one reconciliation stands, and what is still unmatched on each side.

    Matched pairs are counted, not listed: a long history has hundreds of them,
    and what a person works on is the remainder.
    """
    from amoeba_api.api.v1.endpoints.accounting import ReconciliationView
    from amoeba_api.services.reconciliation import reconciliation_view

    view = ReconciliationView.model_validate(await reconciliation_view(
        session,
        business_id=business_id,
        reconciliation_id=_uuid(reconciliation_id, "reconciliation_id"),
    )).model_dump(mode="json")
    matched = view.pop("matched")
    return store.jsonable({
        **view,
        "matched_count": len(matched),
        "unmatched_bank_count": len(view["unmatched_bank_lines"]),
        "unmatched_book_count": len(view["unmatched_book_lines"]),
    })


async def _approvals_list(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    status: str = "pending",
    limit: int = _DEFAULT_ROWS,
    before: str | None = None,
) -> dict:
    # The cursor is the route's own, so a page Claude reads and a page the
    # Approval Center reads are the same page.
    from amoeba_api.api.v1.endpoints.approvals import _cursor, _decode_cursor
    from amoeba_api.services.approvals import list_approvals

    page = await list_approvals(
        session,
        business_id=business_id,
        status=status,
        limit=_rows(limit),
        before=_decode_cursor(before or None),
    )
    items = page["items"]
    return store.jsonable({
        **page,
        "next_cursor": _cursor(items[-1]) if items and page["has_more"] else None,
    })


async def _ledger_general_ledger(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    account_id: str,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = _MAX_ROWS,
) -> dict:
    from amoeba_api.services import journals

    ledger = await journals.general_ledger(
        session,
        business_id=business_id,
        account_id=_uuid(account_id, "account_id"),
        date_from=_date(date_from, "date_from"),
        date_to=_date(date_to, "date_to"),
    )
    # A busy account's full history would pass the runner's size bound and
    # reach Claude cut off mid-list. Keep the most recent lines; the totals,
    # closing balance and each line's running balance still cover the whole
    # window, because the service computed them before this slice.
    lines = ledger["lines"]
    kept = lines[-_rows(limit):]
    return store.jsonable({
        **ledger,
        "lines": kept,
        "line_count": len(lines),
        "returned": len(kept),
        "complete": len(kept) == len(lines),
    })


async def _audit_recent(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    limit: int = _DEFAULT_ROWS,
    action: str | None = None,
    before: str | None = None,
) -> dict:
    from amoeba_api.services.audit_browse import AuditFilters, list_audit_events

    # Any member may read the audit trail on screen (the route asks only for
    # tenant access), so the tool asks nothing more of its caller either.
    await _business_access(session, business_id=business_id, actor=actor)
    return store.jsonable(
        await list_audit_events(
            session,
            business_id=business_id,
            filters=AuditFilters(action=action or None),
            before=_audit_cursor(before),
            limit=_rows(limit),
        )
    )


def _audit_cursor(value: str | None) -> int | None:
    """The audit list's `next_cursor`, an append sequence, back into a number."""
    if not value:
        return None
    try:
        sequence = int(value)
    except ValueError:
        sequence = 0
    if sequence < 1:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-cursor",
            title="Invalid cursor",
            detail="before must be a next_cursor returned by this tool.",
        )
    return sequence


async def _scheduled_jobs_list(session: AsyncSession, *, business_id: UUID, actor: Actor) -> dict:
    from amoeba_api.core.config import get_settings
    from amoeba_api.services import automations

    overview = await automations.overview(
        session, business_id=business_id, settings=get_settings()
    )
    keep = ("key", "name", "cadence", "enabled", "version", "state", "last_run")
    return store.jsonable({
        "scheduled_jobs": [{k: job[k] for k in keep} for job in overview["scheduled_jobs"]]
    })


READ_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="briefing.get",
        name="Briefing",
        description=(
            "What needs the person asking, what happened in the last few days, "
            "and where the money stands. Returns needs_you (ranked by "
            "consequence), pending approvals, recent activity, and cash, AR and "
            "AP per currency. Amounts are decimal strings; currencies are never "
            "added together. Figures come from posted entries only. Reading it "
            "does not mark the home screen as seen."
        ),
        risk="low",
        input_schema=_schema({
            "since_days": {
                "type": "integer",
                "minimum": 1,
                "maximum": _MAX_SINCE_DAYS,
                "description": f"How many days of activity to include; default {_DEFAULT_SINCE_DAYS}.",
            }
        }),
        handler=_briefing_get,
    ),
    ToolSpec(
        key="tax_prep.get",
        name="Tax prep",
        description=(
            "One tax period's tax by tax code and whether it is ready to file. "
            "Defaults to the most recent period that has ended. Returns "
            "period is null with a message when the business has no periods. "
            "Amounts are decimal strings."
        ),
        risk="low",
        input_schema=_schema({
            "period_id": {"type": "string", "description": "A period's id; optional."}
        }),
        handler=_tax_prep_get,
    ),
    ToolSpec(
        key="reconciliation.status",
        name="Reconciliation status",
        description=(
            "Per bank account: the ledger balance, the latest statement balance "
            "and the gap between them. Amounts are decimal strings."
        ),
        risk="low",
        input_schema=_schema({}),
        handler=_reconciliation_status,
    ),
    ToolSpec(
        key="reconciliations.list",
        name="Reconciliations",
        description=(
            "Every bank reconciliation, newest first, with its id, number, status, "
            "statement period and balances, and the difference still to explain. "
            "open_only keeps drafts and reopened ones. The id is what "
            "reconciliation_get, reconciliation_auto_match, reconciliation_match "
            "and reconciliation_close take."
        ),
        risk="low",
        input_schema=_schema({
            "bank_account_id": {"type": "string", "description": "One bank account; optional."},
            "open_only": {"type": "boolean"},
        }),
        handler=_reconciliations_list,
    ),
    ToolSpec(
        key="reconciliation.get",
        name="Reconciliation detail",
        description=(
            "One reconciliation: its balances and difference, how many lines are "
            "matched, the one-sided items, and every statement line and book line "
            "still unmatched (with the ids reconciliation_match takes)."
        ),
        risk="low",
        input_schema=_schema(
            {"reconciliation_id": {"type": "string", "description": "From reconciliations_list."}},
            ["reconciliation_id"],
        ),
        handler=_reconciliation_get,
    ),
    ToolSpec(
        key="approvals.list",
        name="Approvals",
        description=(
            "The approval queue: agent requests and accounting proposals, "
            "newest first, with has_more when another page exists. Defaults to "
            "pending. To read the next page, pass next_cursor back as before."
        ),
        risk="low",
        input_schema=_schema({
            "status": {
                "type": "string",
                "enum": ["pending", "approved", "rejected", "expired", "cancelled", "all"],
                "description": "Defaults to pending.",
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_ROWS},
            "before": {"type": "string", "description": "next_cursor from the previous page."},
        }),
        handler=_approvals_list,
    ),
    ToolSpec(
        key="ledger.general_ledger",
        name="General ledger",
        description=(
            "One ledger account's posted activity in date order with a running "
            "balance. Posted journal entries only. Amounts are decimal strings. "
            "Find account ids with the trial balance. Returns the most recent "
            "lines up to limit; the totals and closing balance cover the whole "
            "window. complete is false when earlier lines were left out: narrow "
            "date_from and date_to to read them."
        ),
        risk="low",
        input_schema=_schema(
            {
                "account_id": {"type": "string", "description": "A ledger account's id."},
                "date_from": {"type": "string", "description": "YYYY-MM-DD; optional."},
                "date_to": {"type": "string", "description": "YYYY-MM-DD; optional."},
                "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_ROWS},
            },
            ["account_id"],
        ),
        handler=_ledger_general_ledger,
    ),
    ToolSpec(
        key="audit.recent",
        name="Recent audit events",
        description=(
            "The most recent audit events, newest first: who did what and when. "
            "action filters by prefix of the action key, for example 'invoice.'. "
            "To read older events, pass next_cursor back as before."
        ),
        risk="low",
        input_schema=_schema({
            "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_ROWS},
            "action": {"type": "string", "description": "Action key prefix; optional."},
            "before": {"type": "string", "description": "next_cursor from the previous page."},
        }),
        handler=_audit_recent,
    ),
    ToolSpec(
        key="scheduled_jobs.list",
        name="Scheduled jobs",
        description=(
            "Amoeba's scheduled jobs (Gmail sweep, agent tasks, watch renewal, payment "
            "reminders): each one's key, name, cadence, whether it is switched on, its "
            "version (to quote in scheduled_jobs_set_enabled), its state (healthy, "
            "stale, never_run, failing, running or paused) and its last run. Read this "
            "to see why records are missing before suggesting a job be run."
        ),
        risk="low",
        input_schema=_schema({}),
        handler=_scheduled_jobs_list,
    ),
)

for _spec in READ_TOOLS:
    register(_spec)
