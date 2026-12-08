"""Tax Prep: what a period's tax actually was, and whether the books are ready.

Amoeba does not file returns and does not estimate. Every figure this module
returns is a ``SUM`` over `amoeba.tax_transactions` rows whose journal entry is
`status = 'posted'` — the same rule the trial balance and the P&L follow. A
figure that cannot be traced that way is not folded into a total; it is counted
separately and reported, because a zero that looks like an answer is worse than
a sentence saying the number is not knowable yet.

Three consequences worth stating, because each one is a decision:

**Per currency, never summed across them.** Amoeba does not convert, so
`output_tax` and friends are maps keyed by currency. Adding a EUR figure to a
USD one would produce a number that means nothing, and a tax authority would
be the one to find out.

**`net_due` subtracts only the recoverable share of input tax.** Tax you
cannot reclaim is part of the cost of what you bought (see
`services/tax.py:input_tax_routing`), so it never reduces what is owed.

**Rates are read back, never recomputed.** `reporting_metadata.rate` carries
the rate that produced a posted figure. Re-deriving it from `tax_rates` would
let a later edit to a rate restate a period that is already posted, so a row
that never recorded its rate reports no rate at all.

A reversal is a negated row (migration 0042), so a void nets itself out of
every total here without any special case.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError

# The export's row cap and its formula-injection guard are the audit trail's,
# deliberately: two exports of tenant-written text that escape cells
# differently is one of them being wrong, and a shared function cannot drift.
from amoeba_api.services.audit_browse import EXPORT_ROW_LIMIT, neutralise_cell

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200

DIRECTIONS = ("input", "output", "neutral")

_ZERO = Decimal("0")


def _error(kind: str, title: str, detail: str, status_code: int = 404) -> ApplicationError:
    return ApplicationError(
        status_code=status_code, problem_type=kind, title=title, detail=detail
    )


# ---------------------------------------------------------------------------
# The period
# ---------------------------------------------------------------------------


async def resolve_period(
    session: AsyncSession, *, business_id: UUID, period_id: UUID | None, today: date | None = None
) -> tuple[dict[str, Any] | None, str]:
    """The period to prepare, and how it was chosen.

    Returns ``(period, selected_by)``. `selected_by` is one of:

    * ``requested`` — the caller named it.
    * ``latest_ended`` — the default: the most recent period that has already
      ended. Tax prep is work you do on a period that is over, so a period
      still collecting documents is never what someone lands on.
    * ``latest`` — nothing has ended yet, so the newest period is shown.

    ``(None, "none")`` means the business has no periods at all, which is not
    an error: periods are created by the first posting, never configured.
    """
    if period_id is not None:
        row = (await session.execute(text("""
            SELECT id, period_code, tax_year, starts_on, ends_on, status, basis,
                   jurisdiction, locked_at
            FROM amoeba.tax_periods
            WHERE business_id = :bid AND id = :period_id
        """), {"bid": business_id, "period_id": period_id})).mappings().one_or_none()
        if row is None:
            raise _error(
                "tax-period-not-found",
                "Tax period not found",
                "The requested tax period is not available in this business.",
            )
        return dict(row), "requested"

    # `:today` rather than `current_date` so the boundary is the request's own
    # day and a test can pin it.
    ended = (await session.execute(text("""
        SELECT id, period_code, tax_year, starts_on, ends_on, status, basis,
               jurisdiction, locked_at
        FROM amoeba.tax_periods
        WHERE business_id = :bid AND ends_on <= COALESCE(CAST(:today AS date), current_date)
        ORDER BY ends_on DESC, starts_on DESC
        LIMIT 1
    """), {"bid": business_id, "today": today})).mappings().one_or_none()
    if ended is not None:
        return dict(ended), "latest_ended"

    latest = (await session.execute(text("""
        SELECT id, period_code, tax_year, starts_on, ends_on, status, basis,
               jurisdiction, locked_at
        FROM amoeba.tax_periods
        WHERE business_id = :bid
        ORDER BY ends_on DESC, starts_on DESC
        LIMIT 1
    """), {"bid": business_id})).mappings().one_or_none()
    if latest is None:
        return None, "none"
    return dict(latest), "latest"


def period_json(period: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(period["id"]),
        "period_code": period["period_code"],
        "tax_year": period["tax_year"],
        "starts_on": period["starts_on"].isoformat(),
        "ends_on": period["ends_on"].isoformat(),
        "status": period["status"],
        "basis": period["basis"],
        "jurisdiction": period["jurisdiction"],
        "locked_at": period["locked_at"].isoformat() if period["locked_at"] else None,
    }


# ---------------------------------------------------------------------------
# The figures
# ---------------------------------------------------------------------------

#: Every read below hangs off this join. A tax transaction whose journal entry
#: is draft, cancelled or reversed did not happen as far as a return is
#: concerned, and one with no journal entry at all cannot be traced to
#: anything — neither belongs in a total.
_POSTED_FROM = """
    FROM amoeba.tax_transactions AS tt
    JOIN amoeba.journal_entries AS je
      ON je.business_id = tt.business_id
     AND je.id = tt.journal_entry_id
     AND je.status = 'posted'
"""

_TAX_CODE_JOIN = """
    LEFT JOIN amoeba.tax_codes AS tc
      ON tc.business_id = tt.business_id AND tc.id = tt.tax_code_id
"""

_PERIOD_WHERE = " WHERE tt.business_id = :bid AND tt.tax_period_id = :period_id "


def _money(value: Any) -> Decimal:
    return Decimal(str(value)) if value is not None else _ZERO


async def summary(
    session: AsyncSession, *, business_id: UUID, period: dict[str, Any]
) -> dict[str, Any]:
    """A period's tax, per currency, from posted records only."""
    parameters = {"bid": business_id, "period_id": period["id"]}
    rows = (await session.execute(text(f"""
        SELECT tt.currency,
               COALESCE(SUM(tt.tax_amount) FILTER (WHERE tt.direction = 'output'), 0) AS output_tax,
               COALESCE(SUM(tt.tax_amount) FILTER (WHERE tt.direction = 'input'), 0) AS input_tax,
               COALESCE(SUM(tt.recoverable_amount) FILTER (WHERE tt.direction = 'input'), 0)
                   AS recoverable_input_tax,
               COALESCE(SUM(tt.tax_amount) FILTER (WHERE tt.direction = 'neutral'), 0) AS neutral_tax,
               COALESCE(SUM(tt.taxable_amount), 0) AS taxable,
               count(*) AS transaction_count
        {_POSTED_FROM}{_PERIOD_WHERE}
        GROUP BY tt.currency
        ORDER BY tt.currency
    """), parameters)).mappings().all()

    currencies = [row["currency"] for row in rows]
    output_tax: dict[str, str] = {}
    input_tax: dict[str, str] = {}
    recoverable: dict[str, str] = {}
    neutral: dict[str, str] = {}
    net_due: dict[str, str] = {}
    taxable: dict[str, str] = {}
    for row in rows:
        currency = row["currency"]
        output_tax[currency] = str(_money(row["output_tax"]))
        input_tax[currency] = str(_money(row["input_tax"]))
        recoverable[currency] = str(_money(row["recoverable_input_tax"]))
        neutral[currency] = str(_money(row["neutral_tax"]))
        taxable[currency] = str(_money(row["taxable"]))
        # Only the recoverable share reduces what is owed; the rest is a cost.
        net_due[currency] = str(
            _money(row["output_tax"]) - _money(row["recoverable_input_tax"])
        )

    excluded = (await session.execute(text("""
        SELECT
            count(*) FILTER (
                WHERE tt.journal_entry_id IS NOT NULL AND je.status IS DISTINCT FROM 'posted'
            ) AS unposted,
            count(*) FILTER (WHERE tt.journal_entry_id IS NULL) AS untraced
        FROM amoeba.tax_transactions AS tt
        LEFT JOIN amoeba.journal_entries AS je
          ON je.business_id = tt.business_id AND je.id = tt.journal_entry_id
        WHERE tt.business_id = :bid AND tt.tax_period_id = :period_id
    """), parameters)).mappings().one()

    return {
        "currencies": currencies,
        "output_tax": output_tax,
        "input_tax": input_tax,
        "recoverable_input_tax": recoverable,
        "net_due": net_due,
        #: Tax recorded against a code with no reporting direction. It is in
        #: neither total above, so it is reported rather than dropped.
        "neutral_tax": neutral,
        "taxable_amount": taxable,
        "transaction_count": sum(int(row["transaction_count"]) for row in rows),
        #: Rows this period holds that no total could include, and why.
        "excluded_transactions": {
            "unposted": int(excluded["unposted"] or 0),
            "untraced": int(excluded["untraced"] or 0),
        },
        "by_tax_code": await by_tax_code(session, business_id=business_id, period=period),
    }


async def by_tax_code(
    session: AsyncSession, *, business_id: UUID, period: dict[str, Any]
) -> list[dict[str, Any]]:
    """One row per (tax code, direction, currency) actually posted.

    `rate` is the rate recorded on the rows themselves, and only when every row
    in the group agrees on one. A group whose rows never recorded a rate, or
    recorded more than one, reports ``None`` — the screen says "not recorded"
    rather than showing a rate that was inferred after the fact.
    """
    rows = (await session.execute(text(f"""
        SELECT tt.tax_code_id,
               COALESCE(tc.tax_code, tt.reporting_metadata->>'tax_code') AS tax_code,
               tt.direction,
               tt.currency,
               COALESCE(SUM(tt.taxable_amount), 0) AS taxable,
               COALESCE(SUM(tt.tax_amount), 0) AS tax,
               COALESCE(SUM(tt.recoverable_amount), 0) AS recoverable,
               count(DISTINCT tt.source_id) AS document_count,
               count(DISTINCT tt.reporting_metadata->>'rate') AS rate_variants,
               min(tt.reporting_metadata->>'rate') AS rate,
               count(*) FILTER (WHERE tt.reporting_metadata->>'rate' IS NULL) AS rate_missing
        {_POSTED_FROM}{_TAX_CODE_JOIN}{_PERIOD_WHERE}
        GROUP BY tt.tax_code_id,
                 COALESCE(tc.tax_code, tt.reporting_metadata->>'tax_code'),
                 tt.direction, tt.currency
        ORDER BY tax_code NULLS LAST, tt.direction, tt.currency
    """), {"bid": business_id, "period_id": period["id"]})).mappings().all()

    return [
        {
            "tax_code_id": str(row["tax_code_id"]) if row["tax_code_id"] else None,
            "tax_code": row["tax_code"],
            "direction": row["direction"],
            "currency": row["currency"],
            "rate": row["rate"]
            if int(row["rate_variants"] or 0) == 1 and int(row["rate_missing"] or 0) == 0
            else None,
            "taxable": str(_money(row["taxable"])),
            "tax": str(_money(row["tax"])),
            "recoverable": str(_money(row["recoverable"])),
            "document_count": int(row["document_count"] or 0),
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# The lines behind the totals
# ---------------------------------------------------------------------------

#: The document a line came from, joined by kind so the number on screen is the
#: one on the document. Only bills and invoices carry tax today; any other
#: `source_type` reports no number rather than a guess.
_SOURCE_JOIN = """
    LEFT JOIN amoeba.vendor_bills AS bill
      ON bill.business_id = tt.business_id AND bill.id = tt.source_id
     AND tt.source_type = 'vendor_bill'
    LEFT JOIN amoeba.invoices AS invoice
      ON invoice.business_id = tt.business_id AND invoice.id = tt.source_id
     AND tt.source_type = 'invoice'
"""

_LINE_SELECT = f"""
    SELECT tt.id,
           tt.transaction_date,
           tt.direction,
           tt.currency,
           tt.taxable_amount,
           tt.tax_amount,
           tt.recoverable_amount,
           tt.source_type,
           tt.source_id,
           tt.journal_entry_id,
           tt.journal_line_id,
           tt.tax_code_id,
           COALESCE(tc.tax_code, tt.reporting_metadata->>'tax_code') AS tax_code,
           tt.reporting_metadata->>'rate' AS rate,
           COALESCE(bill.bill_number, invoice.invoice_number) AS source_number,
           je.entry_number,
           je.entry_date
    {_POSTED_FROM}{_TAX_CODE_JOIN}{_SOURCE_JOIN}{_PERIOD_WHERE}
"""


@dataclass(frozen=True)
class LineFilters:
    direction: str | None = None
    tax_code_id: UUID | None = None

    def as_dict(self) -> dict[str, str]:
        values = {"direction": self.direction, "tax_code_id": self.tax_code_id}
        return {key: str(value) for key, value in values.items() if value is not None}


def clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_PAGE_SIZE
    return max(1, min(MAX_PAGE_SIZE, limit))


def parse_cursor(before: str | None) -> tuple[date, UUID] | None:
    """``<transaction_date>|<id>``, the last row of the previous page.

    Keyset rather than offset: a period's rows do not move, but a posting into
    the period between two page loads would shift every offset by one and hide
    a line. A malformed cursor is refused rather than ignored — silently
    returning page one would look like the end of the list.
    """
    if not before:
        return None
    raw_date, _, raw_id = before.partition("|")
    try:
        return date.fromisoformat(raw_date), UUID(raw_id)
    except ValueError:
        raise _error(
            "invalid-cursor",
            "Invalid cursor",
            "`before` must be the `next_cursor` from the previous page.",
            422,
        ) from None


def _line_where(filters: LineFilters, parameters: dict[str, Any]) -> str:
    clauses = []
    if filters.direction:
        clauses.append("tt.direction = :direction")
        parameters["direction"] = filters.direction
    if filters.tax_code_id is not None:
        clauses.append("tt.tax_code_id = :tax_code_id")
        parameters["tax_code_id"] = filters.tax_code_id
    return "".join(f" AND {clause}" for clause in clauses)


def _shape_line(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "transaction_date": row["transaction_date"].isoformat(),
        "direction": row["direction"],
        "currency": row["currency"],
        "taxable_amount": str(_money(row["taxable_amount"])),
        "tax_amount": str(_money(row["tax_amount"])),
        "recoverable_amount": str(_money(row["recoverable_amount"])),
        "tax_code": row["tax_code"],
        "tax_code_id": str(row["tax_code_id"]) if row["tax_code_id"] else None,
        "rate": row["rate"],
        "source_type": row["source_type"],
        "source_id": str(row["source_id"]),
        #: None when the source row is gone or is a kind with no number.
        "source_number": row["source_number"],
        "journal_entry_id": str(row["journal_entry_id"]) if row["journal_entry_id"] else None,
        "journal_line_id": str(row["journal_line_id"]) if row["journal_line_id"] else None,
        "entry_number": row["entry_number"],
        "entry_date": row["entry_date"].isoformat() if row["entry_date"] else None,
    }


async def _fetch_lines(
    session: AsyncSession,
    *,
    business_id: UUID,
    period_id: UUID,
    filters: LineFilters,
    before: tuple[date, UUID] | None,
    limit: int,
) -> list[Any]:
    parameters: dict[str, Any] = {"bid": business_id, "period_id": period_id, "limit": limit}
    where = _line_where(filters, parameters)
    if before is not None:
        where += " AND (tt.transaction_date, tt.id) < (CAST(:before_date AS date), CAST(:before_id AS uuid))"
        parameters["before_date"], parameters["before_id"] = before[0], str(before[1])
    sql = (
        f"{_LINE_SELECT}{where} "
        "ORDER BY tt.transaction_date DESC, tt.id DESC LIMIT :limit"
    )
    return list((await session.execute(text(sql), parameters)).mappings().all())


async def list_transactions(
    session: AsyncSession,
    *,
    business_id: UUID,
    period: dict[str, Any],
    filters: LineFilters,
    before: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """One page of the individual lines behind the totals, newest first."""
    page_size = clamp_limit(limit)
    rows = await _fetch_lines(
        session,
        business_id=business_id,
        period_id=period["id"],
        filters=filters,
        before=parse_cursor(before),
        limit=page_size + 1,
    )
    has_more = len(rows) > page_size
    rows = rows[:page_size]
    last = rows[-1] if rows else None
    return {
        "period": period_json(period),
        "transactions": [_shape_line(row) for row in rows],
        "next_cursor": f"{last['transaction_date'].isoformat()}|{last['id']}"
        if has_more and last is not None
        else None,
        "limit": page_size,
        "filters": filters.as_dict(),
    }


# ---------------------------------------------------------------------------
# Readiness
# ---------------------------------------------------------------------------


async def readiness(
    session: AsyncSession, *, business_id: UUID, business_name: str, period: dict[str, Any]
) -> dict[str, Any]:
    """What is standing between this period and a return someone can sign.

    Every count comes from the month-end close agent's own checklist helpers
    (`agent_runtime/workers/month_end_close.py`). Private only by name: a
    second implementation of "is this period ready" would drift from the one
    the close agent enforces before it asks for a period lock, and the two
    screens would then disagree about the same month.

    Held review items are business-wide, not period-scoped — a document held
    because its tax could not be resolved has no period yet, which is exactly
    why it might belong in this one.

    Intake health is the close's too: a period with no posted entries, or a
    bank account with no data, while the mailbox or an intake job is not
    running is not ready (`intake_not_running`). A period that reads "no tax"
    because nothing reached the books is not a period with no tax.
    """
    from amoeba_api.services.agent_runtime import store
    from amoeba_api.services.agent_runtime.workers.month_end_close import (
        Period,
        _bank_accounts,
        _draft_documents,
        _held_items,
        _intake_health,
    )

    bounds = Period(start=period["starts_on"], end=period["ends_on"])
    bank = await _bank_accounts(session, business_id=business_id, period=bounds)
    held = await _held_items(session, business_id=business_id)
    drafts = await _draft_documents(
        session, business_id=business_id, business_name=business_name, period=bounds
    )
    intake = await _intake_health(
        session, business_id=business_id, period=bounds, bank=bank, now=datetime.now(UTC)
    )

    counts = {
        "held_review_items": int(held["count"]),
        "unposted_bills": int(drafts["bills"]["count"]),
        "unposted_invoices": int(drafts["invoices"]["count"]),
        "unreconciled_bank_accounts": int(bank["count"]),
    }
    return store.jsonable({
        **counts,
        "intake_not_running": intake["holds_close"],
        "clear": not any(counts.values()) and not intake["holds_close"],
        #: False when there were more draft bills than the checklist reads, so
        #: the counts are a floor rather than the whole answer.
        "complete": bool(drafts["complete"]),
        "held_by_reason": held["by_reason"],
        "held_items": held["items"],
        "bank_accounts": bank["accounts"],
        "bank_accounts_without_data": bank["accounts_without_data"],
        "draft_bills": drafts["bills"]["items"],
        "draft_invoices": drafts["invoices"]["items"],
        "intake_health": intake,
    })


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

EXPORT_COLUMNS = (
    "transaction_date",
    "direction",
    "tax_code",
    "rate",
    "currency",
    "taxable_amount",
    "tax_amount",
    "recoverable_amount",
    "source_type",
    "source_number",
    "source_id",
    "entry_number",
    "entry_date",
    "journal_entry_id",
    "journal_line_id",
    "tax_transaction_id",
)


async def export_rows(
    session: AsyncSession,
    *,
    business_id: UUID,
    period: dict[str, Any],
) -> tuple[list[dict[str, Any]], bool]:
    """Up to `EXPORT_ROW_LIMIT` lines, newest first, and whether more exist."""
    rows = await _fetch_lines(
        session,
        business_id=business_id,
        period_id=period["id"],
        filters=LineFilters(),
        before=None,
        limit=EXPORT_ROW_LIMIT + 1,
    )
    truncated = len(rows) > EXPORT_ROW_LIMIT
    return [_shape_line(row) for row in rows[:EXPORT_ROW_LIMIT]], truncated


def _export_cell(line: dict[str, Any], column: str) -> Any:
    return line["id"] if column == "tax_transaction_id" else line.get(column)


def render_csv(
    lines: list[dict[str, Any]],
    *,
    period: dict[str, Any],
    totals: dict[str, Any],
    truncated: bool,
) -> Iterator[str]:
    """CSV text in chunks: header, one row per tax transaction, then totals.

    The totals line is the period's own arithmetic, not a spreadsheet formula,
    and it is written per currency because nothing here is converted. When the
    file is capped it says so instead of letting a short file read as a
    complete one — and the totals are still the period's, so they are labelled
    as covering every row rather than only the ones printed.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")

    def flush() -> str:
        chunk = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return chunk

    writer.writerow(EXPORT_COLUMNS)
    yield flush()
    for index, line in enumerate(lines, start=1):
        writer.writerow([neutralise_cell(_export_cell(line, column)) for column in EXPORT_COLUMNS])
        if index % 500 == 0:
            yield flush()

    if truncated:
        writer.writerow([
            neutralise_cell(
                f"# Truncated: this export stops at {EXPORT_ROW_LIMIT:,} rows "
                "(newest first). The totals below still cover the whole period."
            )
        ])
    for currency in totals.get("currencies", []):
        writer.writerow([
            neutralise_cell(
                f"# Totals {period['period_code']} {currency}: "
                f"output tax {totals['output_tax'][currency]}, "
                f"input tax {totals['input_tax'][currency]}, "
                f"recoverable input tax {totals['recoverable_input_tax'][currency]}, "
                f"net due {totals['net_due'][currency]} "
                "(posted journal entries only)"
            )
        ])
    if not totals.get("currencies"):
        writer.writerow([
            neutralise_cell(
                f"# No posted tax transactions in {period['period_code']}. "
                "Nothing is being estimated here."
            )
        ])
    excluded = totals.get("excluded_transactions") or {}
    if excluded.get("unposted") or excluded.get("untraced"):
        writer.writerow([
            neutralise_cell(
                f"# Not included: {excluded.get('unposted', 0)} transaction(s) whose "
                f"journal entry is not posted, {excluded.get('untraced', 0)} with no "
                "journal entry at all. Neither can be traced to a posted record."
            )
        ])
    yield flush()
