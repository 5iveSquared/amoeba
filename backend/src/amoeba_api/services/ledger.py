"""Journal entry primitives shared by every service that writes to the ledger.

These lived in `services.vendor_bills` and were never mirrored into
`services.invoices`. The result was an Accounts Payable side that refused to
write an unbalanced entry and an Accounts Receivable side that had no such
check at all — the same class of drift that left AR without a void reversal.
Both sides now import from here so the two cannot diverge again.
"""

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError


#: Largest debit/credit gap tolerated in a journal entry before it is refused.
#: Every currency Amoeba handles is two-decimal, so anything above one cent is
#: a real coding defect rather than rounding noise.
BALANCE_TOLERANCE = Decimal("0.01")


def assert_balanced(entry_lines: list[dict[str, Any]], *, context: str) -> None:
    """Refuse to write a journal entry whose debits and credits disagree.

    This is a 500, not a 422: the caller assembled the entry from the
    document's own figures, so a mismatch is a defect in that assembly rather
    than anything the user submitted or could correct.
    """
    total_debits = sum((Decimal(str(line["debit"])) for line in entry_lines), Decimal("0"))
    total_credits = sum((Decimal(str(line["credit"])) for line in entry_lines), Decimal("0"))
    difference = total_debits - total_credits
    if abs(difference) > BALANCE_TOLERANCE:
        raise ApplicationError(
            status_code=500,
            problem_type="unbalanced-journal-entry",
            title="Journal entry is not balanced",
            detail=(
                f"{context} would post debits of {total_debits} against credits of "
                f"{total_credits} (difference {difference}). Nothing was written."
            ),
        )


async def insert_journal_lines(
    session: AsyncSession,
    *,
    business_id: UUID,
    entry_id: UUID,
    entry_lines: list[dict[str, Any]],
) -> list[UUID]:
    """Write the lines of one entry, returning their ids in order.

    Line numbers are assigned from position rather than hardcoded, so an entry
    whose shape varies — a tax line that is present only sometimes — cannot
    collide or leave a gap.
    """
    line_ids: list[UUID] = []
    for line_number, line in enumerate(entry_lines, start=1):
        line_id = (await session.execute(text("""
            INSERT INTO amoeba.journal_lines (
                business_id, journal_entry_id, line_number,
                ledger_account_id, party_id, description, debit, credit
            ) VALUES (
                :bid, :entry_id, :line_num,
                :ledger_account_id, :party_id, :description, :debit, :credit
            ) RETURNING id
        """), {
            "bid": business_id,
            "entry_id": entry_id,
            "line_num": line_number,
            "ledger_account_id": line["ledger_account_id"],
            "party_id": line.get("party_id"),
            "description": line["description"],
            "debit": line["debit"],
            "credit": line["credit"],
        })).scalar_one()
        line_ids.append(line_id)
    return line_ids



async def assert_period_open(session: AsyncSession, *, business_id: UUID, on: Any) -> None:
    """Refuse an entry dated inside a locked tax period or a closed fiscal one.

    Bills and invoices *hold* in a locked period, because they have a draft to
    wait in. An entry written by hand has none, so it is refused instead and
    the person dates it elsewhere or unlocks the month. A date no period
    covers counts as open: refusing until periods are set up would block the
    books rather than protect them.
    """
    closed = (await session.execute(text("""
        SELECT period_code AS name, status FROM amoeba.tax_periods
        WHERE business_id = :bid AND status <> 'open'
          AND starts_on <= :on AND ends_on >= :on
        UNION ALL
        SELECT name, status FROM amoeba.fiscal_periods
        WHERE business_id = :bid AND status = 'closed'
          AND starts_on <= :on AND ends_on >= :on
        LIMIT 1
    """), {"bid": business_id, "on": on})).mappings().one_or_none()
    if closed is not None:
        raise ApplicationError(
            status_code=409,
            problem_type="period-closed",
            title="That period is closed",
            detail=(
                f"{on} is in {closed['name']}, which is {closed['status']}. "
                "Date the entry in an open period, or unlock that one first."
            ),
        )
