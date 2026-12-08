"""Reading the ledger back — the journal, and one account's activity.

Amoeba could post but not show. The trial balance gives a total per account and
nothing that explains it, so "what makes up this figure" and "what did that
bill do to my books" had no answer in the product. These are the two reads that
make the ledger auditable rather than merely correct.

Everything here is read-only. Nothing in this module writes.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError


def _not_found(what: str) -> ApplicationError:
    return ApplicationError(
        status_code=404,
        problem_type=f"{what}-not-found",
        title=f"{what.replace('-', ' ').capitalize()} not found",
        detail=f"The requested {what.replace('-', ' ')} is not available.",
    )


async def list_journal_entries(
    session: AsyncSession,
    *,
    business_id: UUID,
    date_from: date | None = None,
    date_to: date | None = None,
    journal_id: UUID | None = None,
    source_type: str | None = None,
    account_id: UUID | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Entries newest first, with their totals already summed.

    The totals are aggregated here rather than left to the caller because
    scanning a journal means reading totals; making the client open every entry
    to learn what it was worth would defeat the point of a list.
    """
    rows = (await session.execute(text("""
        SELECT je.id, je.entry_number, je.entry_date, je.status, je.description,
               je.currency, je.source_type, je.source_id, je.reversal_of_entry_id,
               je.posted_at, je.created_at,
               j.journal_code, j.name AS journal_name,
               COALESCE(totals.total_debit, 0) AS total_debit,
               COALESCE(totals.total_credit, 0) AS total_credit,
               COALESCE(totals.line_count, 0) AS line_count
        FROM amoeba.journal_entries je
        LEFT JOIN amoeba.accounting_journals j
          ON j.id = je.journal_id AND j.business_id = je.business_id
        LEFT JOIN LATERAL (
            SELECT sum(jl.debit) AS total_debit,
                   sum(jl.credit) AS total_credit,
                   count(*) AS line_count
            FROM amoeba.journal_lines jl
            WHERE jl.business_id = je.business_id AND jl.journal_entry_id = je.id
        ) totals ON true
        WHERE je.business_id = :bid
          AND (CAST(:date_from AS date) IS NULL OR je.entry_date >= :date_from)
          AND (CAST(:date_to AS date) IS NULL OR je.entry_date <= :date_to)
          AND (CAST(:journal_id AS uuid) IS NULL OR je.journal_id = :journal_id)
          AND (CAST(:source_type AS text) IS NULL OR je.source_type = :source_type)
          -- "Which entries touched this account" is where reconciling starts.
          AND (
            CAST(:account_id AS uuid) IS NULL
            OR EXISTS (
                SELECT 1 FROM amoeba.journal_lines jl
                WHERE jl.business_id = je.business_id
                  AND jl.journal_entry_id = je.id
                  AND jl.ledger_account_id = :account_id
            )
          )
        ORDER BY je.entry_date DESC, je.entry_number DESC
        LIMIT :limit
    """), {
        "bid": business_id,
        "date_from": date_from,
        "date_to": date_to,
        "journal_id": journal_id,
        "source_type": source_type,
        "account_id": account_id,
        "limit": limit,
    })).mappings().all()
    return [dict(row) for row in rows]


async def get_journal_entry(
    session: AsyncSession, *, business_id: UUID, entry_id: UUID
) -> dict[str, Any]:
    """One entry with its lines, each naming the account it hit."""
    row = (await session.execute(text("""
        SELECT je.id, je.entry_number, je.entry_date, je.status, je.description,
               je.currency, je.source_type, je.source_id, je.reversal_of_entry_id,
               je.posted_at, je.created_at,
               j.journal_code, j.name AS journal_name
        FROM amoeba.journal_entries je
        LEFT JOIN amoeba.accounting_journals j
          ON j.id = je.journal_id AND j.business_id = je.business_id
        WHERE je.business_id = :bid AND je.id = :entry_id
    """), {"bid": business_id, "entry_id": entry_id})).mappings().one_or_none()
    if row is None:
        raise _not_found("journal-entry")

    lines = (await session.execute(text("""
        SELECT jl.id, jl.line_number, jl.description, jl.debit, jl.credit,
               jl.ledger_account_id, jl.party_id,
               la.account_code, la.name AS account_name, la.account_type,
               p.display_name AS party_name
        FROM amoeba.journal_lines jl
        LEFT JOIN amoeba.ledger_accounts la
          ON la.id = jl.ledger_account_id AND la.business_id = jl.business_id
        LEFT JOIN amoeba.parties p
          ON p.id = jl.party_id AND p.business_id = jl.business_id
        WHERE jl.business_id = :bid AND jl.journal_entry_id = :entry_id
        ORDER BY jl.line_number, jl.id
    """), {"bid": business_id, "entry_id": entry_id})).mappings().all()

    entry = dict(row)
    entry["lines"] = [dict(line) for line in lines]
    entry["total_debit"] = sum(
        (Decimal(str(line["debit"])) for line in entry["lines"]), Decimal("0")
    )
    entry["total_credit"] = sum(
        (Decimal(str(line["credit"])) for line in entry["lines"]), Decimal("0")
    )
    return entry


def _signed(debit: Decimal, credit: Decimal, normal_balance: str) -> Decimal:
    """Movement in the direction the account naturally runs.

    A debit-normal account grows on debits; a credit-normal account grows on
    credits. Reporting a raw debit-minus-credit for revenue would show income
    as negative, which is arithmetically defensible and useless to read.
    """
    return debit - credit if normal_balance == "debit" else credit - debit


async def general_ledger(
    session: AsyncSession,
    *,
    business_id: UUID,
    account_id: UUID,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    """One account's activity, in date order, with a running balance."""
    account = (await session.execute(text("""
        SELECT id, account_code, name, account_type, normal_balance
        FROM amoeba.ledger_accounts
        WHERE business_id = :bid AND id = :account_id
    """), {"bid": business_id, "account_id": account_id})).mappings().one_or_none()
    if account is None:
        raise _not_found("ledger-account")

    normal_balance = account["normal_balance"]

    # Everything before the window, collapsed into one number. Without it a
    # date-filtered ledger starts from zero and misstates every balance on it.
    opening_row = (await session.execute(text("""
        SELECT COALESCE(sum(jl.debit), 0) AS debit, COALESCE(sum(jl.credit), 0) AS credit
        FROM amoeba.journal_lines jl
        JOIN amoeba.journal_entries je
          ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
        WHERE jl.business_id = :bid AND jl.ledger_account_id = :account_id
          -- A cancelled entry is not part of the books. The trial balance has
          -- always filtered on this; a ledger that did not would report a
          -- balance the trial balance disagrees with.
          AND je.status = 'posted'
          AND CAST(:date_from AS date) IS NOT NULL AND je.entry_date < :date_from
    """), {"bid": business_id, "account_id": account_id, "date_from": date_from})).mappings().one()
    opening_balance = _signed(
        Decimal(str(opening_row["debit"])),
        Decimal(str(opening_row["credit"])),
        normal_balance,
    )

    rows = (await session.execute(text("""
        SELECT jl.id, jl.description, jl.debit, jl.credit,
               je.id AS journal_entry_id, je.entry_number, je.entry_date,
               je.description AS entry_description, je.source_type,
               j.journal_code,
               p.display_name AS party_name
        FROM amoeba.journal_lines jl
        JOIN amoeba.journal_entries je
          ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
        LEFT JOIN amoeba.accounting_journals j
          ON j.id = je.journal_id AND j.business_id = je.business_id
        LEFT JOIN amoeba.parties p
          ON p.id = jl.party_id AND p.business_id = jl.business_id
        WHERE jl.business_id = :bid AND jl.ledger_account_id = :account_id
          AND je.status = 'posted'
          AND (CAST(:date_from AS date) IS NULL OR je.entry_date >= :date_from)
          AND (CAST(:date_to AS date) IS NULL OR je.entry_date <= :date_to)
        ORDER BY je.entry_date, je.entry_number, jl.line_number
    """), {
        "bid": business_id, "account_id": account_id,
        "date_from": date_from, "date_to": date_to,
    })).mappings().all()

    running = opening_balance
    lines: list[dict[str, Any]] = []
    total_debit = Decimal("0")
    total_credit = Decimal("0")
    for row in rows:
        debit = Decimal(str(row["debit"]))
        credit = Decimal(str(row["credit"]))
        total_debit += debit
        total_credit += credit
        running += _signed(debit, credit, normal_balance)
        line = dict(row)
        line["running_balance"] = running
        lines.append(line)

    return {
        "account_id": account["id"],
        "account_code": account["account_code"],
        "account_name": account["name"],
        "account_type": account["account_type"],
        "normal_balance": normal_balance,
        "date_from": date_from,
        "date_to": date_to,
        "opening_balance": opening_balance,
        "closing_balance": running,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "lines": lines,
    }
