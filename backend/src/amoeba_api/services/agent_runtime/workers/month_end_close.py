"""The month-end close agent (workstream M).

A `month_ended` task arrives from the queue (`agent_tasks.sweep_month_end`) with
the month, `period_start` and `period_end`. The agent:

1. calls `close.checklist`, which does every count and every sum in code —
   unreconciled bank accounts, held review items, draft documents dated in the
   period, the trial balance's check and its unusual movements, the period's
   P&L — and says whether the period is `clear`;
2. explains that checklist in plain language, drafting fixes for held items
   only through the existing `accounting.propose` tool;
3. only when the checklist is clear, asks for the period lock through
   `close.request_period_lock`. That tool is `high`, so the runtime turns the
   call into an approval request; the lock happens only when a person with
   `accounting.write` approves it, and runs as them.

It never makes an adjusting entry. The close report — the checklist plus the
agent's summary — is attached to the run's output by `finalize_run`, which the
task queue calls once the run ends, so the run trace and the task result carry
the same structured report.

**The unusual-movement rule.** For each trial-balance account, the period's
movement is its balance at period end minus its balance at the end of the
month before (balances in the account's normal direction, posted entries only,
from the same trial-balance query the Finance screen uses). It is compared
with the average movement of the three months before the period. The account
is flagged when the difference between this period's movement and that average
is both at least `UNUSUAL_MIN_DIFFERENCE` (a materiality floor, in the base
currency) and more than `UNUSUAL_RATIO` (50%) of the average's size. An
account with no prior movement and a movement at or above the floor is
flagged as new activity. The comparison is exact (it multiplies through by 3
rather than dividing); the displayed average is rounded to cents. Unusual
movements are for a person to look at: they are reported, and they do not stop
the period being clear.

**Intake health.** Every check above passes on a month nothing was recorded
in: no lines to reconcile, nothing held, a trial balance of zeros. So the
checklist also asks whether the books *could* have filled. A period "looks
empty" when it has no posted entries, or when a bank account had no statement
lines and no posted activity by period end. When it looks empty and the
intake that would have filled it is not running — the mailbox switched off,
never read or stale, or the inbox sweep, watch renewal or task runner never
run, overdue or failing — the section holds the close (`intake_not_running`).
The detection is the Captain's Briefing's own (`briefing.intake_problems`),
so the home screen and the close cannot disagree about a dead sweep.

It holds rather than advises because `clear` is what lets the agent ask for
the lock, and a month locked while its bills sit unread in a mailbox locks
them out when they do arrive. Holding refuses nothing: the agent explains
what to fix and does not request the lock; a person can still lock the
period from Tax periods. Problems are listed whenever they exist; they only
hold a period that looks empty, since a dead sweep today does not unmake a
month whose entries are already posted.

**Clear** means: every bank account with activity is reconciled through period
end, no review items are held, no draft bills or invoices are dated in the
period, the trial balance balances at period end, and the period does not
look empty while its intake is not running.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import registry, store
from amoeba_api.services.agent_runtime.registry import Actor, ToolSpec
from amoeba_api.services.agent_runtime.system_agents import (
    ACCOUNTING_SYSTEM_PROMPT,
    DEFAULT_MODEL,
    SystemAgent,
)

AGENT_KEY = "month_end_close"
CHECKLIST_TOOL = "close.checklist"
LOCK_TOOL = "close.request_period_lock"
#: The permission the tax-period lock route requires (`POST .../tax-periods/{id}/lock`).
LOCK_PERMISSION = "accounting.write"

#: The unusual-movement rule (see the module docstring).
UNUSUAL_RATIO = Decimal("0.5")
UNUSUAL_MIN_DIFFERENCE = Decimal("500")
PRIOR_MONTHS = 3

#: Items listed per section. Counts and totals always cover everything; the
#: lists are capped so the checklist stays readable and inside a tool result.
_LIST_CAP = 25
#: Pages of draft bills read (100 each) before saying the list is incomplete.
_MAX_BILL_PAGES = 50

#: The scheduled jobs whose silence leaves a month empty: the inbox sweep, the
#: watch renewal that keeps mail arriving, and the task runner that turns
#: imported bank lines and approved bills into work. Payment reminders send
#: mail; they bring nothing in.
INTAKE_JOB_KEYS = frozenset({"gmail_scan_all", "gmail_renew_watches", "agent_tasks_run"})

_CENT = Decimal("0.01")


def _error(kind: str, title: str, detail: str, status_code: int = 422) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


# ── The period ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Period:
    start: date
    end: date

    @property
    def month(self) -> str:
        return f"{self.start:%Y-%m}"

    def as_json(self) -> dict[str, str]:
        return {"month": self.month, "start": self.start.isoformat(), "end": self.end.isoformat()}


def _month_end(day: date) -> date:
    first_of_next = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first_of_next - timedelta(days=1)


def _previous_month_end(day: date) -> date:
    return day.replace(day=1) - timedelta(days=1)


def period_for_month(month: str) -> Period:
    try:
        year, number = (int(part) for part in str(month).split("-"))
        start = date(year, number, 1)
    except (TypeError, ValueError):
        raise _error(
            "invalid-tool-input", "Invalid month", "month must be a calendar month as YYYY-MM."
        ) from None
    return Period(start, _month_end(start))


def _period_from_request(request: dict[str, Any]) -> Period | None:
    """The period a task names: `period_start`/`period_end`, else `month`."""
    start, end = request.get("period_start"), request.get("period_end")
    if start and end:
        try:
            period = Period(date.fromisoformat(str(start)), date.fromisoformat(str(end)))
        except ValueError:
            return None
        # Periods are calendar months (tax periods are monthly), so a request
        # for anything else is not one this agent can close.
        if period.start.day != 1 or period.end != _month_end(period.start):
            return None
        return period
    if request.get("month"):
        try:
            return period_for_month(request["month"])
        except ApplicationError:
            return None
    return None


async def _run_request(session: AsyncSession, *, business_id: UUID, run_id: UUID | None) -> dict[str, Any]:
    if run_id is None:
        return {}
    row = (await session.execute(text("""
        SELECT input FROM amoeba.agent_runs WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": run_id})).scalar_one_or_none()
    return (store.from_json(row) or {}).get("request") or {}


async def resolve_period(
    session: AsyncSession, *, business_id: UUID, actor: Actor, month: str | None
) -> Period:
    """The period to close: the one the run's task names, always.

    The model may pass `month` for a run that was not started by a task. When
    the task names a period, a different month is refused rather than quietly
    closing the wrong month.
    """
    request = await _run_request(session, business_id=business_id, run_id=actor.agent_run_id)
    requested = _period_from_request(request)
    asked = period_for_month(month) if month else None
    if requested is not None:
        if asked is not None and asked != requested:
            raise _error(
                "close-period-mismatch", "Wrong period",
                f"This run is the close for {requested.month}. Only that period can be checked "
                f"or locked here, not {asked.month}.",
            )
        return requested
    if asked is None:
        raise _error(
            "invalid-tool-input", "No period",
            "The request names no period to close; pass month as YYYY-MM.",
        )
    return asked


# ── The checklist ─────────────────────────────────────────────────────────────


def _money(value: Any) -> Decimal:
    return Decimal(str(value)) if value is not None else Decimal("0")


def _totals_by_currency(rows: list[Any], field: str) -> dict[str, str]:
    sums: dict[str, Decimal] = {}
    for row in rows:
        sums[str(row.currency)] = sums.get(str(row.currency), Decimal("0")) + _money(getattr(row, field))
    return {currency: str(total) for currency, total in sums.items()}


async def _bank_accounts(session: AsyncSession, *, business_id: UUID, period: Period) -> dict[str, Any]:
    """Bank accounts with activity by period end that are not reconciled through it.

    An account with no statement lines and no posted book activity by period
    end has nothing to reconcile, so it does not block — but it is listed in
    `accounts_without_data`, so "reconciled" and "nothing to look at" read
    differently.
    """
    from amoeba_api.services.reconciliation import list_bank_accounts, list_reconciliations

    counts = {
        row["bank_account_id"]: dict(row)
        for row in (await session.execute(text("""
            WITH lines AS (
                SELECT bt.bank_account_id, bt.transaction_date,
                       EXISTS (
                           SELECT 1 FROM amoeba.reconciliation_items ri
                           WHERE ri.business_id = bt.business_id AND ri.bank_transaction_id = bt.id
                       ) AS claimed
                FROM amoeba.bank_transactions bt
                WHERE bt.business_id = :bid AND bt.archived_at IS NULL
                  AND bt.transaction_date <= :ends
            )
            SELECT ba.id AS bank_account_id,
                   count(l.transaction_date) AS statement_lines,
                   count(l.transaction_date) FILTER (
                       WHERE NOT l.claimed AND l.transaction_date >= :starts
                   ) AS unmatched_in_period,
                   count(l.transaction_date) FILTER (WHERE NOT l.claimed) AS unmatched_through_end,
                   EXISTS (
                       -- Posted book activity on the bank's ledger account.
                       SELECT 1 FROM amoeba.journal_lines jl
                       JOIN amoeba.journal_entries je
                         ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
                        AND je.status = 'posted' AND je.entry_date <= :ends
                       WHERE jl.business_id = ba.business_id
                         AND jl.ledger_account_id = ba.ledger_account_id
                   ) AS has_book_activity
            FROM amoeba.bank_accounts ba
            LEFT JOIN lines l ON l.bank_account_id = ba.id
            WHERE ba.business_id = :bid AND ba.archived_at IS NULL
            GROUP BY ba.id
        """), {"bid": business_id, "starts": period.start, "ends": period.end})).mappings().all()
    }

    flagged: list[dict[str, Any]] = []
    without_data: list[dict[str, Any]] = []
    checked = 0
    for account in await list_bank_accounts(session, business_id=business_id):
        count = counts.get(account["id"]) or {}
        if not count.get("statement_lines") and not count.get("has_book_activity"):
            # Nothing to reconcile by period end: not a gap in the
            # reconciliation, but a question for intake health.
            without_data.append({
                "bank_account_id": account["id"],
                "account_name": account["account_name"],
                "ledger_account_code": account.get("ledger_account_code"),
            })
            continue
        checked += 1
        reconciled = [
            r["statement_ends_on"]
            for r in await list_reconciliations(
                session, business_id=business_id, bank_account_id=account["id"]
            )
            if r["status"] == "reconciled" and r["statement_ends_on"] is not None
        ]
        through = max(reconciled) if reconciled else None
        if through is not None and through >= period.end:
            continue
        flagged.append({
            "bank_account_id": account["id"],
            "account_name": account["account_name"],
            "ledger_account_code": account.get("ledger_account_code"),
            "reconciled_through": through,
            "unmatched_lines_in_period": int(count.get("unmatched_in_period") or 0),
            "unmatched_lines_through_period_end": int(count.get("unmatched_through_end") or 0),
        })
    return {
        "count": len(flagged),
        "accounts_checked": checked,
        "unmatched_lines_in_period": sum(a["unmatched_lines_in_period"] for a in flagged),
        "accounts": flagged[:_LIST_CAP],
        "accounts_without_data_count": len(without_data),
        "accounts_without_data": without_data[:_LIST_CAP],
    }


async def _held_items(session: AsyncSession, *, business_id: UUID) -> dict[str, Any]:
    from amoeba_api.services.tax_periods import list_review_items

    items = await list_review_items(session, business_id=business_id, status="open")
    by_reason: dict[str, int] = {}
    for item in items:
        by_reason[item["reason_code"]] = by_reason.get(item["reason_code"], 0) + 1
    return {
        "count": len(items),
        "by_reason": dict(sorted(by_reason.items())),
        "items": [
            {
                "id": item["id"],
                "source_type": item["source_type"],
                "source_id": item["source_id"],
                "reason_code": item["reason_code"],
                "detail": item["detail"],
            }
            for item in items[:_LIST_CAP]
        ],
    }


async def _draft_documents(
    session: AsyncSession, *, business_id: UUID, business_name: str, period: Period
) -> dict[str, Any]:
    from amoeba_api.services.invoices import list_invoices_for_business
    from amoeba_api.services.vendor_bills import list_bills

    bills: list[Any] = []
    cursor: str | None = None
    complete = True
    for _page in range(_MAX_BILL_PAGES):
        page, cursor = await list_bills(
            session, business_id=business_id, status="draft", limit=100, cursor=cursor
        )
        bills.extend(b for b in page if b.bill_date is not None and period.start <= b.bill_date <= period.end)
        if cursor is None:
            break
    else:
        complete = cursor is None

    invoices = [
        invoice
        for invoice in await list_invoices_for_business(
            session, business_id=business_id, business_name=business_name
        )
        if invoice.status == "draft"
        and invoice.issue_date is not None
        and period.start <= invoice.issue_date <= period.end
    ]
    bills.sort(key=lambda b: (b.bill_date, b.bill_number))
    invoices.sort(key=lambda i: (i.issue_date, i.invoice_number))
    return {
        "count": len(bills) + len(invoices),
        #: False when there were more draft bills than this reads.
        "complete": complete,
        "bills": {
            "count": len(bills),
            "totals_by_currency": _totals_by_currency(bills, "total"),
            "items": [
                {
                    "id": b.id, "bill_number": b.bill_number, "vendor_name": b.vendor_name,
                    "bill_date": b.bill_date, "currency": b.currency, "total": b.total,
                }
                for b in bills[:_LIST_CAP]
            ],
        },
        "invoices": {
            "count": len(invoices),
            "totals_by_currency": _totals_by_currency(invoices, "total"),
            "items": [
                {
                    "id": i.id, "invoice_number": i.invoice_number, "customer_name": i.customer_name,
                    "issue_date": i.issue_date, "currency": i.currency, "total": i.total,
                }
                for i in invoices[:_LIST_CAP]
            ],
        },
    }


def unusual_movement(movement: Decimal, prior: list[Decimal]) -> tuple[bool, Decimal]:
    """The rule, exactly: returns (flagged, average rounded to cents).

    Flagged when |movement - average| >= UNUSUAL_MIN_DIFFERENCE and
    |movement - average| > UNUSUAL_RATIO * |average|. Multiplied through by the
    number of months so nothing is divided before comparing.
    """
    months = Decimal(len(prior))
    total = sum(prior, Decimal("0"))
    gap_times_n = abs(movement * months - total)
    flagged = (
        gap_times_n >= UNUSUAL_MIN_DIFFERENCE * months
        and gap_times_n > UNUSUAL_RATIO * abs(total)
    )
    average = (total / months).quantize(_CENT, rounding=ROUND_HALF_EVEN) if months else Decimal("0")
    return flagged, average


async def _trial_balance_review(
    session: AsyncSession, *, access: Any, period: Period
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The trial balance's own check at period end, and its unusual movements."""
    from amoeba_api.api.v1.endpoints.accounting import get_trial_balance

    # Month ends: period end, then the four before it — five balances give
    # this period's movement and the three prior months' movements.
    ends = [period.end]
    for _ in range(PRIOR_MONTHS + 1):
        ends.append(_previous_month_end(ends[-1]))
    reports = []
    for as_of in ends:
        report = await get_trial_balance(
            access=access, session=session, as_of=as_of, currency=None, include_zero_balance=False
        )
        reports.append(report.data)

    names: dict[str, dict[str, str]] = {}
    balances: list[dict[str, Decimal]] = []
    for report in reports:
        month: dict[str, Decimal] = {}
        for line in report.lines:
            month[line.account_code] = line.balance
            names.setdefault(line.account_code, {"name": line.account_name, "type": line.account_type})
        balances.append(month)

    flagged: list[dict[str, Any]] = []
    for code in sorted(names):
        series = [month.get(code, Decimal("0")) for month in balances]
        # series[0] is period end; movement i = balance[i] - balance[i+1].
        movements = [series[i] - series[i + 1] for i in range(PRIOR_MONTHS + 1)]
        movement, prior = movements[0], movements[1:]
        is_unusual, average = unusual_movement(movement, prior)
        if not is_unusual:
            continue
        flagged.append({
            "account_code": code,
            "account_name": names[code]["name"],
            "account_type": names[code]["type"],
            "movement": movement,
            "prior_movements": prior,  # most recent month first
            "prior_average": average,
            "difference_from_average": movement - average,
            "new_activity": all(value == 0 for value in prior),
        })
    flagged.sort(key=lambda row: abs(row["difference_from_average"]), reverse=True)

    at_end = reports[0]
    trial_balance = {
        "as_of": at_end.as_of,
        "currency": at_end.currency,
        "balanced": at_end.is_balanced,
        "total_debits": at_end.total_debits,
        "total_credits": at_end.total_credits,
        "difference": at_end.difference,
    }
    unusual = {
        "count": len(flagged),
        "rule": (
            f"This period's movement differs from the average of the prior {PRIOR_MONTHS} months' "
            f"movements by at least {UNUSUAL_MIN_DIFFERENCE} and by more than "
            f"{int(UNUSUAL_RATIO * 100)}% of that average. Movement is the change in the account's "
            "trial-balance balance over the month, posted entries only."
        ),
        "compared_months": [end.isoformat()[:7] for end in ends[1:PRIOR_MONTHS + 1]],
        "accounts": flagged[:_LIST_CAP],
    }
    return trial_balance, unusual


async def _profit_and_loss(session: AsyncSession, *, access: Any, period: Period) -> dict[str, Any]:
    from amoeba_api.api.v1.endpoints.accounting import get_profit_loss

    report = (await get_profit_loss(
        access=access, session=session, date_from=period.start, date_to=period.end, currency=None
    )).data
    return {
        "date_from": report.date_from,
        "date_to": report.date_to,
        "currency": report.currency,
        "income_total": report.income.total,
        "expense_total": report.expenses.total,
        "net_profit": report.net_profit,
        "income": [
            {"account_code": line.account_code, "account_name": line.account_name, "amount": line.amount}
            for line in report.income.lines[:_LIST_CAP]
        ],
        "expenses": [
            {"account_code": line.account_code, "account_name": line.account_name, "amount": line.amount}
            for line in report.expenses.lines[:_LIST_CAP]
        ],
    }


async def _tax_period(session: AsyncSession, *, business_id: UUID, period: Period) -> dict[str, Any] | None:
    row = (await session.execute(text("""
        SELECT id, period_code, status, starts_on, ends_on, locked_at
        FROM amoeba.tax_periods
        WHERE business_id = :bid AND starts_on = :starts AND ends_on = :ends
        ORDER BY jurisdiction NULLS FIRST
        LIMIT 1
    """), {"bid": business_id, "starts": period.start, "ends": period.end})).mappings().one_or_none()
    return dict(row) if row else None


async def _intake_health(
    session: AsyncSession, *, business_id: UUID, period: Period, bank: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """Whether a period that looks empty is empty, or just never filled."""
    from amoeba_api.services.briefing import intake_problems

    posted = (await session.execute(text("""
        SELECT count(*) FROM amoeba.journal_entries
        WHERE business_id = :bid AND status = 'posted'
          AND entry_date >= :starts AND entry_date <= :ends
    """), {"bid": business_id, "starts": period.start, "ends": period.end})).scalar_one()
    without_data = bank["accounts_without_data_count"]
    looks_empty = posted == 0 or without_data > 0
    problems = await intake_problems(
        session, business_id=business_id, now=now, job_keys=INTAKE_JOB_KEYS
    )
    holds = looks_empty and bool(problems)
    warning = None
    if holds:
        empty = (
            "no posted entries" if posted == 0
            else f"{without_data} bank account{'s' if without_data != 1 else ''} with no data at all"
        )
        warning = (
            f"{period.month} has {empty}, and the intake that would have recorded it is not "
            f"running ({'; '.join(p['title'] for p in problems)}). An empty month here may "
            "be one nothing reached, not one with nothing in it."
        )
    return {
        "posted_entries_in_period": int(posted),
        "bank_accounts_without_data": without_data,
        "period_looks_empty": looks_empty,
        "problems": problems[:_LIST_CAP],
        "holds_close": holds,
        "warning": warning,
    }


async def build_checklist(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    period: Period,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The whole close checklist for one period, as plain JSON (money as strings)."""
    from amoeba_api.services.agent_runtime.tools_builtin import _business_access

    access = await _business_access(session, business_id=business_id, actor=actor)
    bank = await _bank_accounts(session, business_id=business_id, period=period)
    held = await _held_items(session, business_id=business_id)
    drafts = await _draft_documents(
        session, business_id=business_id, business_name=access.business.display_name, period=period
    )
    trial_balance, unusual = await _trial_balance_review(session, access=access, period=period)
    pnl = await _profit_and_loss(session, access=access, period=period)
    tax_period = await _tax_period(session, business_id=business_id, period=period)
    intake = await _intake_health(
        session, business_id=business_id, period=period, bank=bank, now=now or datetime.now(UTC)
    )

    blocking = [
        name
        for name, blocked in (
            ("unreconciled_bank_accounts", bank["count"] > 0),
            ("held_review_items", held["count"] > 0),
            ("draft_documents", drafts["count"] > 0),
            ("trial_balance", not trial_balance["balanced"]),
            ("intake_not_running", intake["holds_close"]),
        )
        if blocked
    ]
    return store.jsonable({
        "period": period.as_json(),
        "clear": not blocking,
        "blocking": blocking,
        "already_locked": bool(tax_period and tax_period["status"] == "locked"),
        "tax_period": tax_period,
        "unreconciled_bank_accounts": bank,
        "held_review_items": held,
        "draft_documents": drafts,
        "trial_balance": trial_balance,
        "unusual_movements": unusual,
        "profit_and_loss": pnl,
        "intake_health": intake,
    })


# ── Tools ─────────────────────────────────────────────────────────────────────


async def _checklist_tool(
    session: AsyncSession, *, business_id: UUID, actor: Actor, month: str | None = None
) -> dict:
    period = await resolve_period(session, business_id=business_id, actor=actor, month=month)
    return await build_checklist(session, business_id=business_id, actor=actor, period=period)


async def _lock_period_tool(
    session: AsyncSession, *, business_id: UUID, actor: Actor, month: str
) -> dict:
    """Lock the period, as the person who approved it. Never runs during a run.

    Everything is checked again at approval time: the month is the run's own
    period, the approver holds the lock route's permission, and the checklist
    is still clear — a period that picked up a draft or a held item while the
    request waited is not locked on a stale answer.
    """
    from amoeba_api.api.dependencies import require_permission
    from amoeba_api.services.tax_periods import resolve_or_create_period, set_period_lock

    if actor.kind != "user" or actor.access is None or actor.principal is None:
        raise _error(
            "approval-required", "Approval required",
            "Locking a period needs a person's approval.", 403,
        )
    await require_permission(actor.access, LOCK_PERMISSION, session, None)  # type: ignore[arg-type]
    period = await resolve_period(session, business_id=business_id, actor=actor, month=month)
    checklist = await build_checklist(session, business_id=business_id, actor=actor, period=period)
    if not checklist["clear"]:
        raise _error(
            "close-checklist-not-clear", "Period is not ready to lock",
            f"{period.month} is not clear to close any more ({', '.join(checklist['blocking']).replace('_', ' ')}). "
            "It was not locked.",
            409,
        )
    existing = await resolve_or_create_period(session, business_id=business_id, on_date=period.start)
    if existing["status"] == "locked":
        return store.jsonable({"period": period.as_json(), "tax_period_id": existing["id"], "status": "locked", "already_locked": True})
    locked = await set_period_lock(
        session, business_id=business_id, period_id=existing["id"], locked=True, principal=actor.principal
    )
    return store.jsonable({
        "period": period.as_json(),
        "tax_period_id": locked["id"],
        "period_code": locked["period_code"],
        "status": locked["status"],
        "locked_at": locked["locked_at"],
    })


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key=CHECKLIST_TOOL,
        name="Month-end close checklist",
        description=(
            "The close checklist for the period this run is closing: bank accounts not "
            "reconciled through period end with unmatched line counts, review items held "
            "back from posting, draft bills and invoices dated in the period, whether the "
            "trial balance balances, trial-balance accounts whose movement this period is "
            "unusual against the prior three months (with the numbers), and the period's "
            "profit and loss from posted entries, and intake health: whether a period with "
            "no posted entries, or a bank account with no data, coincides with a mailbox or "
            "scheduled job that is not running. Every count and amount is computed; "
            "amounts are decimal strings. clear is true when nothing blocks the close."
        ),
        risk="low",
        input_schema=_schema({
            "month": {
                "type": "string",
                "description": "YYYY-MM. Only needed when the request names no period.",
            }
        }),
        handler=_checklist_tool,
    ),
    ToolSpec(
        key=LOCK_TOOL,
        name="Lock the period",
        description=(
            "Ask a person to lock the closed month, so nothing more posts into it. "
            "Only for the period this run is closing, and only when the checklist is "
            "clear. It is never done directly: calling it sends an approval request, "
            "and they may decline."
        ),
        risk="high",
        input_schema=_schema(
            {"month": {"type": "string", "description": "YYYY-MM, the period being closed."}},
            ["month"],
        ),
        handler=_lock_period_tool,
        permission_key=LOCK_PERMISSION,
        resource_type="tax_period",
    ),
)

for _spec in TOOLS:
    registry.register(_spec)


# ── The agent ─────────────────────────────────────────────────────────────────


SYSTEM_PROMPT = ACCOUNTING_SYSTEM_PROMPT + """

In this run you are closing the books for one month: the period named in the \
request.

1. Call the close checklist tool first. It works out every count and every \
amount; you explain them, you do not recompute them.
2. Explain the checklist in plain language for the business owner: each \
section, how many items it has and what they mean, quoting amounts exactly as \
the tool gave them. For an unusual movement, give the numbers the tool \
returned (this month's movement, the prior months and their average) and what \
might explain it; it is a question for a person, not an error you can confirm.
3. Read intake health before calling the month clean. When it holds the \
close, say plainly that the month may be empty because nothing reached the \
books, name each problem it lists and where to fix it, and do not describe \
the period as reconciled or its zero profit and loss as a result. Bank \
accounts listed without data had nothing to reconcile; say so rather than \
counting them as reconciled.
4. If review items are held, you may use the proposal tool to draft fixes for \
them, and say how many were drafted. You make no journal entries or \
adjustments of your own.
5. Only when the checklist says clear is true, and the period is not already \
locked, request the period lock for that same month. A person must approve \
it; say that it is waiting for them. When clear is false, do not request the \
lock; say what has to happen first.
6. End with a short summary: whether the month is ready to close, what is \
left to do, and the period's income, expenses and net profit as the checklist \
gave them."""


AGENT = SystemAgent(
    agent_key=AGENT_KEY,
    name="Month-end close",
    description=(
        "Builds the close checklist when a month ends, explains it, drafts fixes "
        "for held items, and asks a person to lock the period once it is clear."
    ),
    # High only so it may *request* the lock: a high call is always an approval.
    risk_ceiling="high",
    model_name=DEFAULT_MODEL,
    system_prompt=SYSTEM_PROMPT,
    configuration={"kind": "tool_loop", "max_iterations": 10},
    default_grants={
        CHECKLIST_TOOL: "low",
        "accounting.review_queue": "low",
        "accounting.trial_balance": "low",
        "accounting.profit_and_loss": "low",
        "bills.list": "low",
        "bills.get": "low",
        "invoices.list_open": "low",
        "bank.transactions_recent": "low",
        "search.records": "low",
        "accounting.propose": "medium",
        LOCK_TOOL: "high",
    },
)


# ── The close report ──────────────────────────────────────────────────────────


async def _checklist_from_run(
    session: AsyncSession, *, business_id: UUID, run_id: UUID
) -> dict[str, Any] | None:
    """The checklist the agent itself read, if it read a whole one."""
    rows = (await session.execute(text("""
        SELECT s.output
        FROM amoeba.agent_run_steps s
        JOIN amoeba.tools t ON t.id = s.tool_id AND t.business_id = s.business_id
        WHERE s.business_id = :bid AND s.agent_run_id = :run_id
          AND t.tool_key = :key AND s.status = 'completed'
        ORDER BY s.step_number DESC
        LIMIT 1
    """), {"bid": business_id, "run_id": run_id, "key": CHECKLIST_TOOL})).scalars().all()
    for raw in rows:
        output = store.from_json(raw)
        if isinstance(output, dict) and "clear" in output and not output.get("truncated"):
            return output
    return None


async def finalize_run(
    session: AsyncSession, *, business_id: UUID, task: dict[str, Any], run: dict[str, Any]
) -> dict[str, Any]:
    """Attach the close report to the run's output and return the updated run.

    Called by the task queue after the run ends, on the same transaction. The
    checklist is the one the agent read in this run; if it never read a whole
    one, it is computed now for the task's period, so the report never depends
    on the model having called a tool.
    """
    run_id = run.get("run_id")
    if run_id is None:
        return run
    output = run.get("output") if isinstance(run.get("output"), dict) else {}
    checklist = await _checklist_from_run(session, business_id=business_id, run_id=UUID(str(run_id)))
    source = "agent"
    if checklist is None:
        period = _period_from_request(task.get("input") or {})
        if period is None:
            return run
        actor = Actor(kind="agent", agent_run_id=UUID(str(run_id)))
        checklist = await build_checklist(session, business_id=business_id, actor=actor, period=period)
        source = "computed_after_run"

    lock_requests = (await session.execute(text("""
        SELECT id FROM amoeba.approval_requests
        WHERE business_id = :bid AND action_key = :key
          AND request_payload ->> 'agent_run_id' = :run_id
        ORDER BY created_at
    """), {"bid": business_id, "key": LOCK_TOOL, "run_id": str(run_id)})).scalars().all()

    report = store.jsonable({
        "kind": "month_end_close",
        "period": checklist.get("period"),
        "clear": checklist.get("clear"),
        "checklist": checklist,
        "checklist_source": source,
        "summary": output.get("text") or "",
        "lock_requested": bool(lock_requests),
        "lock_approval_request_ids": list(lock_requests),
    })
    new_output = {**output, "close_report": report}
    await session.execute(text("""
        UPDATE amoeba.agent_runs SET output = CAST(:output AS jsonb)
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": run_id, "output": store.dumps(new_output)})
    return {**run, "output": store.jsonable(new_output)}
