"""Where each bank account stands against its ledger.

The Odoo migration brought bank transactions across already linked to journal
entries, so the matching exists for historical data. What never came across is
any proof: no `reconciliations` row, no statement balance, nothing tied out.

This module answers the question that has to come first — which accounts agree
with their statements, which do not, and by exactly how much — and it answers it
**without writing anything**. Measuring the state of real books should not
change them.
"""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.document_numbers import allocate_document_number


async def reconciliation_status(
    session: AsyncSession, *, business_id: UUID
) -> list[dict[str, Any]]:
    """One row per bank account: its ledger balance, its statement, the gap.

    Read-only. Nothing here inserts, updates or deletes.
    """
    rows = (await session.execute(text("""
        WITH book AS (
            -- Every ledger line that hit the account this bank account is
            -- mapped to, and whether a statement line already points at the
            -- entry it belongs to.
            SELECT ba.id AS bank_account_id,
                   count(*) AS book_lines,
                   count(*) FILTER (WHERE bt.id IS NOT NULL) AS matched_book_lines,
                   COALESCE(sum(jl.debit - jl.credit), 0) AS ledger_balance
            FROM amoeba.bank_accounts ba
            JOIN amoeba.journal_lines jl
              ON jl.business_id = ba.business_id
             AND jl.ledger_account_id = ba.ledger_account_id
            -- Only posted entries are part of the books. The imported data
            -- contains cancelled entries whose lines still exist, and counting
            -- them reports a balance the trial balance does not agree with.
            JOIN amoeba.journal_entries je
              ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
             AND je.status = 'posted'
            LEFT JOIN amoeba.bank_transactions bt
              ON bt.business_id = jl.business_id
             AND bt.bank_account_id = ba.id
             AND bt.journal_entry_id = jl.journal_entry_id
            WHERE ba.business_id = :bid AND ba.archived_at IS NULL
            GROUP BY ba.id
        ),
        statement AS (
            SELECT bt.bank_account_id,
                   count(*) AS statement_lines,
                   COALESCE(sum(bt.amount), 0) AS statement_total,
                   min(bt.transaction_date) AS earliest,
                   max(bt.transaction_date) AS latest
            FROM amoeba.bank_transactions bt
            WHERE bt.business_id = :bid AND bt.archived_at IS NULL
            GROUP BY bt.bank_account_id
        )
        SELECT ba.id AS bank_account_id,
               ba.account_name,
               ba.bank_name,
               ba.currency,
               ba.ledger_account_id,
               la.account_code AS ledger_account_code,
               la.name AS ledger_account_name,
               COALESCE(book.book_lines, 0) AS book_lines,
               COALESCE(book.matched_book_lines, 0) AS matched_book_lines,
               COALESCE(book.ledger_balance, 0) AS ledger_balance,
               COALESCE(statement.statement_lines, 0) AS statement_lines,
               COALESCE(statement.statement_total, 0) AS statement_total,
               statement.earliest AS statement_earliest,
               statement.latest AS statement_latest
        FROM amoeba.bank_accounts ba
        LEFT JOIN amoeba.ledger_accounts la
          ON la.id = ba.ledger_account_id AND la.business_id = ba.business_id
        LEFT JOIN book ON book.bank_account_id = ba.id
        LEFT JOIN statement ON statement.bank_account_id = ba.id
        WHERE ba.business_id = :bid AND ba.archived_at IS NULL
        ORDER BY la.account_code, ba.account_name
    """), {"bid": business_id})).mappings().all()

    report: list[dict[str, Any]] = []
    for row in rows:
        entry = dict(row)
        ledger_balance = Decimal(str(entry["ledger_balance"]))
        statement_total = Decimal(str(entry["statement_total"]))
        statement_lines = entry["statement_lines"]

        entry["difference"] = ledger_balance - statement_total
        entry["unmatched_book_lines"] = entry["book_lines"] - entry["matched_book_lines"]

        # Zero statement lines is not a reconciled account. Petty cash has book
        # activity and will never have a statement; reporting it as tying would
        # claim a reconciliation that never happened.
        entry["has_statement_data"] = statement_lines > 0
        entry["ties"] = statement_lines > 0 and entry["difference"] == 0
        report.append(entry)
    return report


# ---------------------------------------------------------------------------
# Bank accounts
# ---------------------------------------------------------------------------

#: A bank statement can only be reconciled against an account that holds money.
#: `asset_current` is included because imported charts put suspense and holding
#: accounts there, and some of those are genuinely bank-backed.
_BANK_LEDGER_TYPES = ("asset_cash", "asset_current")


def _error(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


async def list_bank_accounts(
    session: AsyncSession, *, business_id: UUID, include_archived: bool = False
) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT ba.id, ba.account_name, ba.bank_name, ba.masked_account_number,
               ba.currency, ba.status, ba.ledger_account_id, ba.archived_at,
               ba.created_at,
               la.account_code AS ledger_account_code,
               la.name AS ledger_account_name,
               (SELECT count(*) FROM amoeba.bank_transactions bt
                 WHERE bt.business_id = ba.business_id AND bt.bank_account_id = ba.id
                   AND bt.archived_at IS NULL) AS transaction_count
        FROM amoeba.bank_accounts ba
        LEFT JOIN amoeba.ledger_accounts la
          ON la.id = ba.ledger_account_id AND la.business_id = ba.business_id
        WHERE ba.business_id = :bid
          AND (:include_archived OR ba.archived_at IS NULL)
        ORDER BY la.account_code, ba.account_name
    """), {"bid": business_id, "include_archived": include_archived})).mappings().all()
    return [dict(row) for row in rows]


async def _get_bank_account(
    session: AsyncSession, *, business_id: UUID, bank_account_id: UUID
) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT ba.*, la.account_code AS ledger_account_code, la.name AS ledger_account_name
        FROM amoeba.bank_accounts ba
        LEFT JOIN amoeba.ledger_accounts la
          ON la.id = ba.ledger_account_id AND la.business_id = ba.business_id
        WHERE ba.business_id = :bid AND ba.id = :id
    """), {"bid": business_id, "id": bank_account_id})).mappings().one_or_none()
    if row is None:
        raise _error(
            "bank-account-not-found", "Bank account not found",
            "The requested bank account is not available.", 404,
        )
    # An archived account is not a missing one, and saying "not found" sends
    # someone hunting for an account that is sitting right there. The remedy
    # differs too: a missing account needs creating, an archived one needs a
    # decision about whether archiving it was right.
    if row["archived_at"] is not None:
        raise _error(
            "bank-account-archived",
            "That bank account is archived",
            f"{row['account_name']!r} was archived, which released its ledger "
            "account for another bank account to use. Nothing can be imported "
            "into it or reconciled against it while it stays archived.",
        )
    return dict(row)


async def create_bank_account(
    session: AsyncSession,
    *,
    business_id: UUID,
    account_name: str,
    currency: str,
    ledger_account_id: UUID,
    bank_name: str | None = None,
    masked_account_number: str | None = None,
) -> dict[str, Any]:
    """Create a bank account, refusing the two mappings that cannot work."""
    ledger = (await session.execute(text("""
        SELECT id, account_code, name, account_type FROM amoeba.ledger_accounts
        WHERE business_id = :bid AND id = :id AND archived_at IS NULL
    """), {"bid": business_id, "id": ledger_account_id})).mappings().one_or_none()
    if ledger is None:
        raise _error(
            "ledger-account-not-found", "Ledger account not found",
            "That ledger account does not exist in this business.", 404,
        )

    if ledger["account_type"] not in _BANK_LEDGER_TYPES:
        raise _error(
            "ledger-account-not-cash",
            "That account does not hold money",
            f"{ledger['account_code']} {ledger['name']} is "
            f"{ledger['account_type']}. A bank statement can only be reconciled "
            "against an account that holds money.",
            422,
        )

    # Two bank accounts on one ledger account cannot both reconcile against it:
    # whichever is checked second sees the other's postings as an unexplained
    # difference. The imported Odoo data contained exactly this, and undoing the
    # duplicate postings it produced took a reversal of seventeen entries.
    existing = (await session.execute(text("""
        SELECT account_name FROM amoeba.bank_accounts
        WHERE business_id = :bid AND ledger_account_id = :ledger_id
          AND archived_at IS NULL
        LIMIT 1
    """), {"bid": business_id, "ledger_id": ledger_account_id})).scalar_one_or_none()
    if existing is not None:
        raise _error(
            "ledger-account-already-mapped",
            "That ledger account is already in use",
            f"{existing!r} already reconciles against {ledger['account_code']} "
            f"{ledger['name']}. Two bank accounts on one ledger account cannot "
            "both tie out. Archive the other one first, or choose a different "
            "ledger account.",
        )

    bank_account_id = (await session.execute(text("""
        INSERT INTO amoeba.bank_accounts (
            business_id, account_name, bank_name, masked_account_number,
            currency, ledger_account_id, status
        ) VALUES (
            :bid, :account_name, :bank_name, :masked, :currency, :ledger_id, 'active'
        ) RETURNING id
    """), {
        "bid": business_id, "account_name": account_name, "bank_name": bank_name,
        "masked": masked_account_number, "currency": currency,
        "ledger_id": ledger_account_id,
    })).scalar_one()

    return await _get_bank_account(
        session, business_id=business_id, bank_account_id=bank_account_id
    )


async def archive_bank_account(
    session: AsyncSession, *, business_id: UUID, bank_account_id: UUID
) -> dict[str, Any]:
    """Archive an account, freeing its ledger account for a correct mapping.

    Archiving rather than deleting: its transactions are the evidence for
    whatever was reconciled against it, and they should stay readable.
    """
    account = await _get_bank_account(
        session, business_id=business_id, bank_account_id=bank_account_id
    )
    await session.execute(text("""
        UPDATE amoeba.bank_accounts
        SET status = 'archived', archived_at = now(), updated_at = now()
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": bank_account_id})
    account["status"] = "archived"
    return account


# ---------------------------------------------------------------------------
# Statement import
# ---------------------------------------------------------------------------


def statement_row_fingerprint(
    *, transaction_date: date, amount: Decimal, description: str | None
) -> str:
    """Identify a statement row the bank gave no id for.

    Stored in `external_id`, which already carries a unique index per bank
    account, so re-importing an overlapping range cannot double-count. Two
    genuinely separate payments of the same amount on the same day to the same
    payee collide here — which is why a collision is *reported* rather than
    dropped, and can be forced through.
    """
    raw = f"{transaction_date.isoformat()}|{amount}|{(description or '').strip().lower()}"
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


async def _same_day_amounts(
    session: AsyncSession,
    *,
    business_id: UUID,
    bank_account_id: UUID,
    rows: list[dict[str, Any]],
) -> dict[tuple[date, Decimal], list[str]]:
    """Map `(day, amount)` to the descriptions already on file for it.

    Scoped to the incoming rows' own date range so importing one month does not
    read years of history.
    """
    days = []
    for row in rows:
        value = row["transaction_date"]
        days.append(date.fromisoformat(value) if isinstance(value, str) else value)
    if not days:
        return {}

    existing = (await session.execute(text("""
        SELECT transaction_date, amount, description
        FROM amoeba.bank_transactions
        WHERE business_id = :bid AND bank_account_id = :account_id
          AND transaction_date BETWEEN :earliest AND :latest
    """), {
        "bid": business_id,
        "account_id": bank_account_id,
        "earliest": min(days),
        "latest": max(days),
    })).mappings().all()

    found: dict[tuple[date, Decimal], list[str]] = {}
    for row in existing:
        key = (row["transaction_date"], Decimal(str(row["amount"])))
        found.setdefault(key, []).append(row["description"] or "(no description)")
    return found


async def import_statement_rows(
    session: AsyncSession,
    *,
    business_id: UUID,
    bank_account_id: UUID,
    rows: list[dict[str, Any]],
    force: bool = False,
) -> dict[str, Any]:
    """Import statement lines, reporting rather than hiding what it skipped.

    A row the bank gave an `external_id` is identified by that; the bank knows
    better than a hash does. Everything else is fingerprinted by date, amount
    and description.

    That fingerprint only catches a re-import of the *same* export, because the
    description has to match to the character. The same transaction taken from
    two different sources — a CSV and a PDF of one month, or two banks' exports
    of one feed — words its description differently every time, so the hashes
    differ and both rows import. Nothing looks wrong; the account is simply
    double-counted from then on.

    So a second, weaker check runs against what was already on file before this
    import: same day, same amount, different wording. That is reported as a
    possible duplicate and held back rather than dropped, because two separate
    $12.00 fees on one day are also perfectly real and only a person can tell
    the difference. `force` imports them.
    """
    account = await _get_bank_account(
        session, business_id=business_id, bank_account_id=bank_account_id
    )

    # Read before writing: a row must never be flagged against another row from
    # its own import, or a file containing two genuine same-day, same-amount
    # transactions would flag its own second one.
    already_on_file = await _same_day_amounts(
        session, business_id=business_id, bank_account_id=bank_account_id, rows=rows
    )

    imported = 0
    duplicates: list[dict[str, Any]] = []
    possible_duplicates: list[dict[str, Any]] = []
    imported_identities: list[str] = []
    imported_dates: list[date] = []

    for row in rows:
        transaction_date = row["transaction_date"]
        if isinstance(transaction_date, str):
            transaction_date = date.fromisoformat(transaction_date)
        amount = Decimal(str(row["amount"]))
        description = row.get("description")

        identity = row.get("external_id") or statement_row_fingerprint(
            transaction_date=transaction_date, amount=amount, description=description
        )

        if not force:
            clash = (await session.execute(text("""
                SELECT 1 FROM amoeba.bank_transactions
                WHERE business_id = :bid AND bank_account_id = :account_id
                  AND external_id = :identity
                LIMIT 1
            """), {
                "bid": business_id, "account_id": bank_account_id, "identity": identity,
            })).scalar_one_or_none()
            if clash is not None:
                duplicates.append({
                    "transaction_date": transaction_date.isoformat(),
                    "amount": str(amount),
                    "description": description,
                    "external_id": identity,
                })
                continue

            existing = already_on_file.get((transaction_date, amount))
            if existing:
                possible_duplicates.append({
                    "transaction_date": transaction_date.isoformat(),
                    "amount": str(amount),
                    "description": description,
                    # What it would be duplicating, so the person can compare the
                    # wording rather than take the warning on faith.
                    "existing_descriptions": existing,
                })
                continue

        await session.execute(text("""
            INSERT INTO amoeba.bank_transactions (
                business_id, bank_account_id, external_id, transaction_date,
                description, amount, currency, status, counterparty_name
            ) VALUES (
                :bid, :account_id, :external_id, :transaction_date,
                :description, :amount, :currency, 'posted', :counterparty
            )
        """), {
            "bid": business_id,
            "account_id": bank_account_id,
            # A forced row must not collide with the row it duplicates, so it
            # keeps no identity of its own.
            "external_id": None if force else identity,
            "transaction_date": transaction_date,
            "description": description,
            "amount": amount,
            "currency": account["currency"],
            "counterparty": row.get("counterparty_name"),
        })
        imported += 1
        imported_identities.append(identity)
        imported_dates.append(transaction_date)

    # New bank lines are matching work for the AP clerk. One cheap insert on
    # this transaction, which can never fail the import (`enqueue_from_event`).
    from amoeba_api.services.agent_tasks import enqueue_bank_import

    await enqueue_bank_import(
        session,
        business_id=business_id,
        bank_account_id=bank_account_id,
        identities=imported_identities,
        dates=imported_dates,
    )

    return {
        "imported": imported,
        "duplicates": duplicates,
        "possible_duplicates": possible_duplicates,
    }


async def list_bank_transactions(
    session: AsyncSession,
    *,
    business_id: UUID,
    bank_account_id: UUID,
    limit: int = 500,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[dict[str, Any]]:
    await _get_bank_account(
        session, business_id=business_id, bank_account_id=bank_account_id
    )
    rows = (await session.execute(text("""
        SELECT bt.id, bt.external_id, bt.transaction_date, bt.description,
               bt.amount, bt.currency, bt.status, bt.counterparty_name,
               bt.journal_entry_id, je.entry_number, bt.created_at,
               claim.reconciliation_number AS matched_in
        FROM amoeba.bank_transactions bt
        LEFT JOIN amoeba.journal_entries je
          ON je.id = bt.journal_entry_id AND je.business_id = bt.business_id
        -- Which reconciliation has cleared it, so "what still needs booking"
        -- is answerable without opening every reconciliation.
        LEFT JOIN LATERAL (
            SELECT r.reconciliation_number
            FROM amoeba.reconciliation_items ri
            JOIN amoeba.reconciliations r
              ON r.id = ri.reconciliation_id AND r.business_id = ri.business_id
            WHERE ri.business_id = bt.business_id AND ri.bank_transaction_id = bt.id
            LIMIT 1
        ) claim ON true
        WHERE bt.business_id = :bid AND bt.bank_account_id = :account_id
          AND bt.archived_at IS NULL
          AND (CAST(:date_from AS date) IS NULL OR bt.transaction_date >= :date_from)
          AND (CAST(:date_to AS date) IS NULL OR bt.transaction_date <= :date_to)
        ORDER BY bt.transaction_date, bt.created_at
        LIMIT :limit
    """), {
        "bid": business_id, "account_id": bank_account_id, "limit": limit,
        "date_from": date_from, "date_to": date_to,
    })).mappings().all()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# The reconciliation itself
# ---------------------------------------------------------------------------

#: Statuses that still accept work. `reconciled` is an attestation: changing
#: what it covers without reopening it first would rewrite a signed statement.
_OPEN_STATUSES = ("draft", "reopened")

#: How far a statement line and a book line may sit apart and still be the same
#: event. A cheque written on the 10th clearing on the 15th is normal banking,
#: not a discrepancy — but the further apart they drift the weaker the evidence,
#: so the caller can narrow or widen this per run.
_DEFAULT_WINDOW_DAYS = 7


def _amount_text(value: Decimal) -> str:
    """Render money for a human without thousands separators or padding.

    The refusal to close quotes this number back at the person, and
    `1,200.000000` is harder to search the statement for than `1200`.
    """
    rendered = f"{value:f}"
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value if value is not None else 0))


async def _get_reconciliation(
    session: AsyncSession, *, business_id: UUID, reconciliation_id: UUID
) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT r.id, r.reconciliation_number, r.status, r.bank_account_id,
               r.statement_starts_on, r.statement_ends_on,
               COALESCE(r.statement_opening_balance, 0) AS statement_opening_balance,
               COALESCE(r.statement_closing_balance, 0) AS statement_closing_balance,
               r.reconciled_at, r.reconciled_by_user_id,
               r.reopened_at, r.reopened_by_user_id,
               r.created_at, r.updated_at,
               ba.account_name AS bank_account_name, ba.currency,
               ba.ledger_account_id,
               la.account_code AS ledger_account_code, la.name AS ledger_account_name
        FROM amoeba.reconciliations r
        JOIN amoeba.bank_accounts ba
          ON ba.id = r.bank_account_id AND ba.business_id = r.business_id
        LEFT JOIN amoeba.ledger_accounts la
          ON la.id = ba.ledger_account_id AND la.business_id = ba.business_id
        WHERE r.business_id = :bid AND r.id = :id
    """), {"bid": business_id, "id": reconciliation_id})).mappings().one_or_none()
    if row is None:
        raise _error(
            "reconciliation-not-found", "Reconciliation not found",
            "The requested reconciliation is not available.", 404,
        )
    return dict(row)


def _settle(row: dict[str, Any], cleared_movement: Decimal) -> dict[str, Any]:
    """Attach the three numbers every reconciliation screen is really asking for.

    `cleared_balance` is the opening balance plus every statement line this
    reconciliation has accounted for; `difference` is what the closing balance
    still cannot explain. Zero is the only value that permits closing.
    """
    opening = _decimal(row["statement_opening_balance"])
    closing = _decimal(row["statement_closing_balance"])
    cleared = opening + cleared_movement
    row["cleared_balance"] = cleared
    row["difference"] = closing - cleared
    # An already-closed reconciliation is in balance by definition, and offering
    # to close it again would only produce a 409 the person cannot act on.
    row["can_close"] = row["difference"] == 0 and row["status"] in _OPEN_STATUSES
    return row


async def _unmatched_bank_lines(
    session: AsyncSession, *, business_id: UUID, reconciliation: dict[str, Any]
) -> list[dict[str, Any]]:
    """Statement lines inside the period that no reconciliation has claimed.

    Claimed anywhere, not merely here: a line cleared in last month's
    reconciliation must not be available to clear again in this one.
    """
    rows = (await session.execute(text("""
        SELECT bt.id, bt.transaction_date, bt.description, bt.amount,
               bt.counterparty_name, bt.external_id, bt.journal_entry_id
        FROM amoeba.bank_transactions bt
        WHERE bt.business_id = :bid AND bt.bank_account_id = :account_id
          AND bt.archived_at IS NULL
          AND (CAST(:starts AS date) IS NULL OR bt.transaction_date >= :starts)
          AND (CAST(:ends AS date) IS NULL OR bt.transaction_date <= :ends)
          AND NOT EXISTS (
            SELECT 1 FROM amoeba.reconciliation_items ri
            WHERE ri.business_id = bt.business_id AND ri.bank_transaction_id = bt.id
          )
        ORDER BY bt.transaction_date, bt.created_at
    """), {
        "bid": business_id,
        "account_id": reconciliation["bank_account_id"],
        "starts": reconciliation["statement_starts_on"],
        "ends": reconciliation["statement_ends_on"],
    })).mappings().all()
    return [dict(row) for row in rows]


async def _excluded_bank_lines(
    session: AsyncSession, *, business_id: UUID, reconciliation: dict[str, Any]
) -> list[dict[str, Any]]:
    """Statement lines inside the period that someone took off the statement.

    Shown rather than hidden, so a line excluded by mistake can be found and
    restored from the screen that excluded it.
    """
    rows = (await session.execute(text("""
        SELECT bt.id, bt.transaction_date, bt.description, bt.amount,
               bt.counterparty_name, bt.external_id, bt.journal_entry_id,
               bt.archived_at AS excluded_at,
               bt.source_metadata -> 'excluded' ->> 'reason' AS excluded_reason
        FROM amoeba.bank_transactions bt
        WHERE bt.business_id = :bid AND bt.bank_account_id = :account_id
          AND bt.archived_at IS NOT NULL
          AND (CAST(:starts AS date) IS NULL OR bt.transaction_date >= :starts)
          AND (CAST(:ends AS date) IS NULL OR bt.transaction_date <= :ends)
        ORDER BY bt.transaction_date, bt.created_at
    """), {
        "bid": business_id,
        "account_id": reconciliation["bank_account_id"],
        "starts": reconciliation["statement_starts_on"],
        "ends": reconciliation["statement_ends_on"],
    })).mappings().all()
    return [dict(row) for row in rows]


async def _unmatched_book_lines(
    session: AsyncSession, *, business_id: UUID, reconciliation: dict[str, Any]
) -> list[dict[str, Any]]:
    """Posted ledger lines on the bank's account that nothing has claimed.

    Only posted entries are part of the books. The imported data contains
    cancelled entries whose lines still exist, and offering one as something to
    reconcile against invites a match to a transaction that never happened.
    """
    rows = (await session.execute(text("""
        SELECT jl.id, jl.journal_entry_id, jl.description, jl.debit, jl.credit,
               (jl.debit - jl.credit) AS amount,
               je.entry_number, je.entry_date
        FROM amoeba.journal_lines jl
        JOIN amoeba.journal_entries je
          ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
         AND je.status = 'posted'
        WHERE jl.business_id = :bid AND jl.ledger_account_id = :ledger_id
          AND (CAST(:starts AS date) IS NULL OR je.entry_date >= :starts)
          AND (CAST(:ends AS date) IS NULL OR je.entry_date <= :ends)
          AND NOT EXISTS (
            SELECT 1 FROM amoeba.reconciliation_items ri
            WHERE ri.business_id = jl.business_id AND ri.journal_line_id = jl.id
          )
        ORDER BY je.entry_date, je.entry_number, jl.line_number
    """), {
        "bid": business_id,
        "ledger_id": reconciliation["ledger_account_id"],
        "starts": reconciliation["statement_starts_on"],
        "ends": reconciliation["statement_ends_on"],
    })).mappings().all()
    return [dict(row) for row in rows]


async def _items(
    session: AsyncSession, *, business_id: UUID, reconciliation_id: UUID
) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT ri.id AS item_id, ri.amount, ri.created_at,
               bt.id AS bank_id, bt.transaction_date, bt.description AS bank_description,
               bt.amount AS bank_amount, bt.counterparty_name, bt.external_id,
               bt.journal_entry_id AS bank_journal_entry_id,
               jl.id AS line_id, jl.journal_entry_id, jl.description AS line_description,
               jl.debit, jl.credit, (jl.debit - jl.credit) AS line_amount,
               je.entry_number, je.entry_date
        FROM amoeba.reconciliation_items ri
        LEFT JOIN amoeba.bank_transactions bt
          ON bt.id = ri.bank_transaction_id AND bt.business_id = ri.business_id
        LEFT JOIN amoeba.journal_lines jl
          ON jl.id = ri.journal_line_id AND jl.business_id = ri.business_id
        LEFT JOIN amoeba.journal_entries je
          ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
        WHERE ri.business_id = :bid AND ri.reconciliation_id = :rid
        ORDER BY COALESCE(bt.transaction_date, je.entry_date), ri.created_at
    """), {"bid": business_id, "rid": reconciliation_id})).mappings().all()

    items: list[dict[str, Any]] = []
    for row in rows:
        bank = None
        if row["bank_id"] is not None:
            bank = {
                "id": row["bank_id"],
                "transaction_date": row["transaction_date"],
                "description": row["bank_description"],
                "amount": row["bank_amount"],
                "counterparty_name": row["counterparty_name"],
                "external_id": row["external_id"],
                "journal_entry_id": row["bank_journal_entry_id"],
            }
        book = None
        if row["line_id"] is not None:
            book = {
                "id": row["line_id"],
                "journal_entry_id": row["journal_entry_id"],
                "description": row["line_description"],
                "debit": row["debit"],
                "credit": row["credit"],
                "amount": row["line_amount"],
                "entry_number": row["entry_number"],
                "entry_date": row["entry_date"],
            }
        items.append({
            "item_id": row["item_id"],
            "amount": row["amount"],
            "bank_transaction": bank,
            "journal_line": book,
        })
    return items


async def reconciliation_view(
    session: AsyncSession, *, business_id: UUID, reconciliation_id: UUID
) -> dict[str, Any]:
    """Everything the working screen needs, in one read.

    Matching is a two-column job — statement on one side, books on the other —
    and splitting that across three round-trips would let the columns disagree
    with each other mid-edit.
    """
    reconciliation = await _get_reconciliation(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    items = await _items(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )

    # A statement line stays one-sided when the books have not caught up with
    # it — a bank fee nobody has posted yet. It is cleared against the statement
    # but it is not a *pair*, and calling it one would overstate the evidence.
    def is_pair(item: dict[str, Any]) -> bool:
        return item["bank_transaction"] is not None and item["journal_line"] is not None

    matched = [item for item in items if is_pair(item)]
    one_sided = [item for item in items if not is_pair(item)]

    cleared_movement = sum(
        (_decimal(item["bank_transaction"]["amount"])
         for item in items if item["bank_transaction"] is not None),
        Decimal("0"),
    )

    reconciliation = _settle(reconciliation, cleared_movement)
    reconciliation["item_count"] = len(items)
    reconciliation["matched"] = matched
    reconciliation["one_sided"] = one_sided
    reconciliation["unmatched_bank_lines"] = await _unmatched_bank_lines(
        session, business_id=business_id, reconciliation=reconciliation
    )
    reconciliation["unmatched_book_lines"] = await _unmatched_book_lines(
        session, business_id=business_id, reconciliation=reconciliation
    )
    reconciliation["excluded_bank_lines"] = await _excluded_bank_lines(
        session, business_id=business_id, reconciliation=reconciliation
    )
    return reconciliation


async def create_reconciliation(
    session: AsyncSession,
    *,
    business_id: UUID,
    bank_account_id: UUID,
    statement_starts_on: date,
    statement_ends_on: date,
    statement_opening_balance: Decimal,
    statement_closing_balance: Decimal,
) -> dict[str, Any]:
    """Open a draft against one statement.

    The period and both balances are required rather than optional: without
    them there is no equation to satisfy, and a reconciliation that cannot be
    out of balance cannot be in balance either.
    """
    await _get_bank_account(
        session, business_id=business_id, bank_account_id=bank_account_id
    )
    if statement_ends_on < statement_starts_on:
        raise _error(
            "invalid-statement-period",
            "That statement period runs backwards",
            f"The period ends {statement_ends_on.isoformat()}, before it starts "
            f"{statement_starts_on.isoformat()}.",
            422,
        )

    number = await allocate_document_number(
        session, business_id=business_id, sequence_key="reconciliations", prefix="REC-"
    )
    reconciliation_id = (await session.execute(text("""
        INSERT INTO amoeba.reconciliations (
            business_id, reconciliation_number, status, bank_account_id,
            statement_starts_on, statement_ends_on,
            statement_opening_balance, statement_closing_balance
        ) VALUES (
            :bid, :number, 'draft', :account_id, :starts, :ends, :opening, :closing
        ) RETURNING id
    """), {
        "bid": business_id,
        "number": number,
        "account_id": bank_account_id,
        "starts": statement_starts_on,
        "ends": statement_ends_on,
        "opening": statement_opening_balance,
        "closing": statement_closing_balance,
    })).scalar_one()

    return await reconciliation_view(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )


async def list_reconciliations(
    session: AsyncSession, *, business_id: UUID, bank_account_id: UUID
) -> list[dict[str, Any]]:
    """Newest first, each already saying where it stands.

    A list that only carries statuses makes someone open every row to find the
    one that still needs work, so the difference is summed here.
    """
    await _get_bank_account(
        session, business_id=business_id, bank_account_id=bank_account_id
    )
    rows = (await session.execute(text("""
        SELECT r.id, r.reconciliation_number, r.status, r.bank_account_id,
               r.statement_starts_on, r.statement_ends_on,
               COALESCE(r.statement_opening_balance, 0) AS statement_opening_balance,
               COALESCE(r.statement_closing_balance, 0) AS statement_closing_balance,
               r.reconciled_at, r.reconciled_by_user_id,
               r.reopened_at, r.reopened_by_user_id,
               r.created_at, r.updated_at,
               COALESCE(totals.cleared_movement, 0) AS cleared_movement,
               COALESCE(totals.item_count, 0) AS item_count
        FROM amoeba.reconciliations r
        LEFT JOIN LATERAL (
            SELECT COALESCE(sum(bt.amount), 0) AS cleared_movement,
                   count(*) AS item_count
            FROM amoeba.reconciliation_items ri
            LEFT JOIN amoeba.bank_transactions bt
              ON bt.id = ri.bank_transaction_id AND bt.business_id = ri.business_id
            WHERE ri.business_id = r.business_id AND ri.reconciliation_id = r.id
        ) totals ON true
        WHERE r.business_id = :bid AND r.bank_account_id = :account_id
        ORDER BY r.created_at DESC, r.reconciliation_number DESC
    """), {"bid": business_id, "account_id": bank_account_id})).mappings().all()

    return [
        _settle(dict(row), _decimal(row["cleared_movement"])) for row in rows
    ]


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


def _unambiguous_pairs(
    bank_lines: list[dict[str, Any]],
    book_lines: list[dict[str, Any]],
    *,
    window_days: int,
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[dict[str, Any]]]:
    """Pair only where exactly one reading of the evidence exists.

    A candidate with two plausible counterparts is left alone. Picking one of
    them would be right half the time, and the half that is wrong hides a real
    discrepancy behind a screen that looks finished — which nobody re-checks.
    Ambiguity is reported instead, because a person can settle it in seconds
    and the machine cannot settle it at all.
    """
    def fits(bank: dict[str, Any], book: dict[str, Any]) -> bool:
        if _decimal(bank["amount"]) != _decimal(book["amount"]):
            return False
        return abs((bank["transaction_date"] - book["entry_date"]).days) <= window_days

    bank_candidates = {
        bank["id"]: [book for book in book_lines if fits(bank, book)]
        for bank in bank_lines
    }
    book_candidates = {
        book["id"]: [bank for bank in bank_lines if fits(bank, book)]
        for book in book_lines
    }

    pairs = [
        (bank, bank_candidates[bank["id"]][0])
        for bank in bank_lines
        if len(bank_candidates[bank["id"]]) == 1
        and len(book_candidates[bank_candidates[bank["id"]][0]["id"]]) == 1
    ]

    ambiguous: list[dict[str, Any]] = []
    for bank in bank_lines:
        candidates = bank_candidates[bank["id"]]
        if len(candidates) > 1:
            ambiguous.append({
                "side": "statement",
                "bank_transaction_id": bank["id"],
                "journal_line_id": None,
                "amount": _decimal(bank["amount"]),
                "on": bank["transaction_date"],
                "candidate_count": len(candidates),
                "reason": (
                    f"{len(candidates)} book lines could be this statement line. "
                    "Matching one of them would be a guess."
                ),
            })
    for book in book_lines:
        candidates = book_candidates[book["id"]]
        if len(candidates) > 1:
            ambiguous.append({
                "side": "book",
                "bank_transaction_id": None,
                "journal_line_id": book["id"],
                "amount": _decimal(book["amount"]),
                "on": book["entry_date"],
                "candidate_count": len(candidates),
                "reason": (
                    f"{len(candidates)} statement lines could be this book line. "
                    "Matching one of them would be a guess."
                ),
            })
    return pairs, ambiguous


async def auto_match_reconciliation(
    session: AsyncSession,
    *,
    business_id: UUID,
    reconciliation_id: UUID,
    window_days: int = _DEFAULT_WINDOW_DAYS,
) -> dict[str, Any]:
    """Take the matches that are not judgement calls, and say what it took.

    Two tiers, strongest evidence first. Tier 1 is same amount, same day, and
    is judged only against other same-day candidates — the day itself is
    evidence, and letting a line a week away make the day ambiguous would leave
    obvious pairs unmatched. Tier 2 widens to the settlement window for what
    tier 1 could not place.
    """
    reconciliation = await _get_reconciliation(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    _require_open(reconciliation)

    bank_lines = await _unmatched_bank_lines(
        session, business_id=business_id, reconciliation=reconciliation
    )
    book_lines = await _unmatched_book_lines(
        session, business_id=business_id, reconciliation=reconciliation
    )

    matched: list[dict[str, Any]] = []
    exact, _ = _unambiguous_pairs(bank_lines, book_lines, window_days=0)
    for bank, book in exact:
        matched.append({"bank": bank, "book": book, "tier": 1})

    taken_bank = {pair["bank"]["id"] for pair in matched}
    taken_book = {pair["book"]["id"] for pair in matched}
    near, ambiguous = _unambiguous_pairs(
        [bank for bank in bank_lines if bank["id"] not in taken_bank],
        [book for book in book_lines if book["id"] not in taken_book],
        window_days=window_days,
    )
    for bank, book in near:
        matched.append({"bank": bank, "book": book, "tier": 2})

    result_pairs: list[dict[str, Any]] = []
    for pair in matched:
        item_id = await _insert_item(
            session,
            business_id=business_id,
            reconciliation_id=reconciliation_id,
            bank_transaction_id=pair["bank"]["id"],
            journal_line_id=pair["book"]["id"],
            amount=_decimal(pair["bank"]["amount"]),
        )
        result_pairs.append({
            "item_id": item_id,
            "bank_transaction_id": pair["bank"]["id"],
            "journal_line_id": pair["book"]["id"],
            "amount": _decimal(pair["bank"]["amount"]),
            "tier": pair["tier"],
            "transaction_date": pair["bank"]["transaction_date"],
            "entry_date": pair["book"]["entry_date"],
            "description": pair["bank"]["description"],
        })

    if result_pairs:
        await _touch(session, business_id=business_id, reconciliation_id=reconciliation_id)

    return {
        "window_days": window_days,
        "matched_count": len(result_pairs),
        "tier_1_count": sum(1 for pair in result_pairs if pair["tier"] == 1),
        "tier_2_count": sum(1 for pair in result_pairs if pair["tier"] == 2),
        "matched": result_pairs,
        "ambiguous": ambiguous,
        "reconciliation": await reconciliation_view(
            session, business_id=business_id, reconciliation_id=reconciliation_id
        ),
    }


def _require_in_period(reconciliation: dict[str, Any], on: date) -> None:
    starts, ends = (
        reconciliation["statement_starts_on"], reconciliation["statement_ends_on"]
    )
    if (starts is not None and on < starts) or (ends is not None and on > ends):
        raise _error(
            "bank-transaction-outside-period",
            "That statement line is from another period",
            f"{on.isoformat()} falls outside {starts} to {ends}. Reconcile it "
            "on the statement it belongs to.",
            422,
        )


def _require_open(reconciliation: dict[str, Any]) -> None:
    if reconciliation["status"] not in _OPEN_STATUSES:
        raise _error(
            "reconciliation-closed",
            "That reconciliation is closed",
            f"{reconciliation['reconciliation_number']} has been reconciled. "
            "Reopen it before changing what it covers — silently altering a "
            "closed reconciliation rewrites something already attested to.",
        )


async def _touch(
    session: AsyncSession, *, business_id: UUID, reconciliation_id: UUID
) -> None:
    await session.execute(text("""
        UPDATE amoeba.reconciliations SET updated_at = now()
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": reconciliation_id})


async def _insert_item(
    session: AsyncSession,
    *,
    business_id: UUID,
    reconciliation_id: UUID,
    bank_transaction_id: UUID | None,
    journal_line_id: UUID | None,
    amount: Decimal,
) -> UUID:
    return (await session.execute(text("""
        INSERT INTO amoeba.reconciliation_items (
            business_id, reconciliation_id, bank_transaction_id, journal_line_id, amount
        ) VALUES (:bid, :rid, :bank_id, :line_id, :amount)
        RETURNING id
    """), {
        "bid": business_id,
        "rid": reconciliation_id,
        "bank_id": bank_transaction_id,
        "line_id": journal_line_id,
        "amount": amount,
    })).scalar_one()


async def match_reconciliation_item(
    session: AsyncSession,
    *,
    business_id: UUID,
    reconciliation_id: UUID,
    bank_transaction_id: UUID | None,
    journal_line_id: UUID | None,
) -> dict[str, Any]:
    """Match by hand what the machine would not.

    Either side may stand alone — a bank fee the books have not caught up with
    is a real statement line with no counterpart yet — but an item with neither
    side records nothing at all.
    """
    reconciliation = await _get_reconciliation(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    _require_open(reconciliation)

    if bank_transaction_id is None and journal_line_id is None:
        raise _error(
            "match-needs-a-side",
            "A match needs at least one side",
            "Give a statement line, a book line, or both.",
            422,
        )

    amount: Decimal | None = None

    if bank_transaction_id is not None:
        bank = (await session.execute(text("""
            SELECT bt.id, bt.amount, bt.transaction_date
            FROM amoeba.bank_transactions bt
            WHERE bt.business_id = :bid AND bt.id = :id
              AND bt.bank_account_id = :account_id AND bt.archived_at IS NULL
        """), {
            "bid": business_id, "id": bank_transaction_id,
            "account_id": reconciliation["bank_account_id"],
        })).mappings().one_or_none()
        if bank is None:
            raise _error(
                "bank-transaction-not-found", "Statement line not found",
                "That statement line is not on this bank account.", 404,
            )
        # A statement line outside the period belongs to a different statement,
        # and clearing it here would move a closing balance this reconciliation
        # is not attesting to. A *book* line outside the period is the opposite
        # case and stays allowed: a cheque written last month and clearing this
        # month is the ordinary reason a reconciliation exists.
        _require_in_period(reconciliation, bank["transaction_date"])
        await _refuse_if_claimed(
            session, business_id=business_id, column="bank_transaction_id",
            value=bank_transaction_id, kind="bank-transaction",
            what="That statement line is already matched.",
        )
        amount = _decimal(bank["amount"])

    if journal_line_id is not None:
        line = (await session.execute(text("""
            SELECT jl.id, jl.ledger_account_id, (jl.debit - jl.credit) AS amount,
                   je.status
            FROM amoeba.journal_lines jl
            JOIN amoeba.journal_entries je
              ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
            WHERE jl.business_id = :bid AND jl.id = :id
        """), {"bid": business_id, "id": journal_line_id})).mappings().one_or_none()
        if line is None:
            raise _error(
                "journal-line-not-found", "Book line not found",
                "That journal line is not available.", 404,
            )
        if line["ledger_account_id"] != reconciliation["ledger_account_id"]:
            raise _error(
                "journal-line-not-on-this-account",
                "That line did not hit this bank account",
                "A statement can only be reconciled against lines posted to the "
                "ledger account the bank account maps to.",
                422,
            )
        # Only posted entries are part of the books. Clearing a statement line
        # against a cancelled entry would tie out against a transaction the
        # ledger says never happened.
        if line["status"] != "posted":
            raise _error(
                "journal-line-not-posted",
                "That entry is not posted",
                f"The entry behind this line is {line['status']}, so it is not "
                "part of the books and cannot explain a statement line.",
                422,
            )
        await _refuse_if_claimed(
            session, business_id=business_id, column="journal_line_id",
            value=journal_line_id, kind="journal-line",
            what="That book line is already matched.",
        )
        # The statement is the outside evidence, so where both sides are given
        # its amount is the one that clears. Matching two sides that disagree is
        # allowed — netted bank fees and part payments really do — and the
        # remainder then shows up honestly as the difference.
        if amount is None:
            amount = _decimal(line["amount"])

    await _insert_item(
        session,
        business_id=business_id,
        reconciliation_id=reconciliation_id,
        bank_transaction_id=bank_transaction_id,
        journal_line_id=journal_line_id,
        amount=amount if amount is not None else Decimal("0"),
    )
    await _touch(session, business_id=business_id, reconciliation_id=reconciliation_id)
    return await reconciliation_view(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )


async def _refuse_if_claimed(
    session: AsyncSession,
    *,
    business_id: UUID,
    column: str,
    value: UUID,
    kind: str,
    what: str,
) -> None:
    """One line, one claim — including claims made by other reconciliations.

    Clearing the same statement line in two periods double-counts it, and the
    second period is the one that looks wrong.

    `column` is interpolated rather than bound because a column name cannot be a
    bind parameter; both call sites pass a literal from this module.
    """
    claimed = (await session.execute(text(f"""
        SELECT r.reconciliation_number
        FROM amoeba.reconciliation_items ri
        JOIN amoeba.reconciliations r
          ON r.id = ri.reconciliation_id AND r.business_id = ri.business_id
        WHERE ri.business_id = :bid AND ri.{column} = :value
        LIMIT 1
    """), {"bid": business_id, "value": value})).scalar_one_or_none()
    if claimed is not None:
        raise _error(
            f"{kind}-already-matched",
            "Already matched",
            f"{what} It is part of {claimed}. Unmatch it there first.",
        )


async def unmatch_reconciliation_item(
    session: AsyncSession, *, business_id: UUID, reconciliation_id: UUID, item_id: UUID
) -> dict[str, Any]:
    """Undo a match completely, returning both sides to the unmatched columns."""
    reconciliation = await _get_reconciliation(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    _require_open(reconciliation)

    deleted = (await session.execute(text("""
        DELETE FROM amoeba.reconciliation_items
        WHERE business_id = :bid AND reconciliation_id = :rid AND id = :id
        RETURNING id
    """), {
        "bid": business_id, "rid": reconciliation_id, "id": item_id,
    })).scalar_one_or_none()
    if deleted is None:
        raise _error(
            "reconciliation-item-not-found", "Match not found",
            "That match is not part of this reconciliation.", 404,
        )

    await _touch(session, business_id=business_id, reconciliation_id=reconciliation_id)
    return await reconciliation_view(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )


async def update_statement_balances(
    session: AsyncSession,
    *,
    business_id: UUID,
    reconciliation_id: UUID,
    principal: Principal,
    request_id: str,
    statement_opening_balance: Decimal | None,
    statement_closing_balance: Decimal | None,
    reason: str | None,
) -> dict[str, Any]:
    """Correct the statement figures a reconciliation was opened with.

    The balances are typed in from a statement, and a typo or a balance taken
    from the wrong export should be fixed where it was made, not worked around
    with an adjusting entry. Only while the reconciliation is open, and on the
    record: the closing balance is the number a closure attests to.
    """
    reconciliation = await _get_reconciliation(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    _require_open(reconciliation)
    if statement_opening_balance is None and statement_closing_balance is None:
        raise _error(
            "statement-balances-unchanged",
            "Nothing to change",
            "Give an opening balance, a closing balance, or both.",
            422,
        )

    before = {
        "statement_opening_balance": str(reconciliation["statement_opening_balance"]),
        "statement_closing_balance": str(reconciliation["statement_closing_balance"]),
    }
    await session.execute(text("""
        UPDATE amoeba.reconciliations
        SET statement_opening_balance = COALESCE(:opening, statement_opening_balance),
            statement_closing_balance = COALESCE(:closing, statement_closing_balance),
            updated_at = now()
        WHERE business_id = :bid AND id = :id
    """), {
        "bid": business_id, "id": reconciliation_id,
        "opening": statement_opening_balance, "closing": statement_closing_balance,
    })
    view = await reconciliation_view(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="reconciliation.balances_changed",
        resource_type="reconciliation",
        resource_id=reconciliation_id,
        before_state=before,
        after_state={
            "statement_opening_balance": str(view["statement_opening_balance"]),
            "statement_closing_balance": str(view["statement_closing_balance"]),
            "reason": reason,
        },
        request_id=request_id,
    )
    return view


async def _get_bank_line(
    session: AsyncSession, *, business_id: UUID, bank_transaction_id: UUID
) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT bt.id, bt.bank_account_id, bt.transaction_date, bt.description,
               bt.amount, bt.currency, bt.external_id, bt.archived_at,
               bt.source_metadata,
               (SELECT r.reconciliation_number
                FROM amoeba.reconciliation_items ri
                JOIN amoeba.reconciliations r
                  ON r.id = ri.reconciliation_id AND r.business_id = ri.business_id
                WHERE ri.business_id = bt.business_id AND ri.bank_transaction_id = bt.id
                LIMIT 1) AS matched_in
        FROM amoeba.bank_transactions bt
        WHERE bt.business_id = :bid AND bt.id = :id
    """), {"bid": business_id, "id": bank_transaction_id})).mappings().one_or_none()
    if row is None:
        raise _error(
            "bank-transaction-not-found", "Statement line not found",
            "The requested statement line is not available.", 404,
        )
    return dict(row)


def _line_state(line: dict[str, Any]) -> dict[str, Any]:
    return {
        "bank_account_id": str(line["bank_account_id"]),
        "transaction_date": line["transaction_date"].isoformat(),
        "description": line["description"],
        "amount": str(line["amount"]),
        "external_id": line["external_id"],
        "excluded": line["archived_at"] is not None,
    }


def _line_result(line: dict[str, Any]) -> dict[str, Any]:
    excluded = (line.get("source_metadata") or {}).get("excluded") or {}
    return {
        "id": line["id"],
        "bank_account_id": line["bank_account_id"],
        "transaction_date": line["transaction_date"],
        "description": line["description"],
        "amount": line["amount"],
        "currency": line["currency"],
        "external_id": line["external_id"],
        "excluded_at": line["archived_at"],
        "excluded_reason": excluded.get("reason") if line["archived_at"] else None,
    }


async def exclude_bank_transaction(
    session: AsyncSession,
    *,
    business_id: UUID,
    bank_transaction_id: UUID,
    principal: Principal,
    request_id: str,
    reason: str,
) -> dict[str, Any]:
    """Take a statement line off the statement: a duplicate import, say.

    Not a delete. The row stays, so a re-import of the same statement still
    recognises it and skips it instead of bringing the duplicate back, and the
    exclusion can be undone. A line some reconciliation has matched is refused:
    unmatching first keeps a closed reconciliation from losing a line it
    attested to.
    """
    line = await _get_bank_line(
        session, business_id=business_id, bank_transaction_id=bank_transaction_id
    )
    if line["archived_at"] is not None:
        raise _error(
            "bank-transaction-already-excluded",
            "That statement line is already excluded",
            "Restore it first if it belongs on the statement.",
        )
    if line["matched_in"] is not None:
        raise _error(
            "bank-transaction-matched",
            "That statement line is matched",
            f"It is matched in {line['matched_in']}. Unmatch it there before "
            "excluding it.",
        )

    await session.execute(text("""
        UPDATE amoeba.bank_transactions
        SET archived_at = now(), updated_at = now(), version = version + 1,
            source_metadata = source_metadata || jsonb_build_object(
                'excluded', jsonb_build_object(
                    'reason', CAST(:reason AS text),
                    'by', CAST(:user_id AS text),
                    'at', now()))
        WHERE business_id = :bid AND id = :id
    """), {
        "bid": business_id, "id": bank_transaction_id,
        "reason": reason, "user_id": str(principal.profile_id),
    })
    after = await _get_bank_line(
        session, business_id=business_id, bank_transaction_id=bank_transaction_id
    )
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="bank_transaction.excluded",
        resource_type="bank_transaction",
        resource_id=bank_transaction_id,
        before_state=_line_state(line),
        after_state={**_line_state(after), "reason": reason},
        request_id=request_id,
    )
    return _line_result(after)


async def restore_bank_transaction(
    session: AsyncSession,
    *,
    business_id: UUID,
    bank_transaction_id: UUID,
    principal: Principal,
    request_id: str,
) -> dict[str, Any]:
    """Put an excluded statement line back on the statement."""
    line = await _get_bank_line(
        session, business_id=business_id, bank_transaction_id=bank_transaction_id
    )
    if line["archived_at"] is None:
        raise _error(
            "bank-transaction-not-excluded",
            "That statement line is not excluded",
            "It is already on the statement.",
        )

    await session.execute(text("""
        UPDATE amoeba.bank_transactions
        SET archived_at = NULL, updated_at = now(), version = version + 1,
            source_metadata = source_metadata - 'excluded'
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": bank_transaction_id})
    after = await _get_bank_line(
        session, business_id=business_id, bank_transaction_id=bank_transaction_id
    )
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="bank_transaction.restored",
        resource_type="bank_transaction",
        resource_id=bank_transaction_id,
        before_state={
            **_line_state(line),
            "reason": ((line["source_metadata"] or {}).get("excluded") or {}).get("reason"),
        },
        after_state=_line_state(after),
        request_id=request_id,
    )
    return _line_result(after)


async def close_reconciliation(
    session: AsyncSession, *, business_id: UUID, reconciliation_id: UUID, user_id: UUID
) -> dict[str, Any]:
    """Attest that the statement and the books agree — or refuse to.

    This is the one operation in this codebase that rejects rather than holds.
    Everywhere else an unexplained figure can sit in a review queue until
    somebody gets to it; here it cannot, because a closed reconciliation is a
    claim that nothing is left to explain. Closing over a difference would put
    a signature on a number nobody checked.
    """
    view = await reconciliation_view(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    if view["status"] not in _OPEN_STATUSES:
        raise _error(
            "reconciliation-already-closed",
            "That reconciliation is already closed",
            f"{view['reconciliation_number']} was reconciled on "
            f"{view['reconciled_at']:%Y-%m-%d}. Reopen it if it needs changing.",
        )

    difference = view["difference"]
    if difference != 0:
        raise _error(
            "reconciliation-out-of-balance",
            "That reconciliation does not balance",
            f"{_amount_text(difference)} {view['currency']} of the closing "
            f"balance is still unexplained. "
            f"{len(view['unmatched_bank_lines'])} statement lines and "
            f"{len(view['unmatched_book_lines'])} book lines are unmatched. "
            "A reconciliation that closes over a difference is not a "
            "reconciliation.",
        )

    await session.execute(text("""
        UPDATE amoeba.reconciliations
        SET status = 'reconciled', reconciled_at = now(),
            reconciled_by_user_id = :user_id, updated_at = now()
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": reconciliation_id, "user_id": user_id})

    return await reconciliation_view(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )


async def reopen_reconciliation(
    session: AsyncSession, *, business_id: UUID, reconciliation_id: UUID, user_id: UUID
) -> dict[str, Any]:
    """Undo a closure, on the record.

    Allowed by design. A re-imported statement or a wrong match is an honest
    mistake, and a system that traps one pushes people into posting fake
    adjusting entries to force a number that was never right. The closure it
    undoes is left in place rather than blanked, so the sequence stays readable.
    """
    reconciliation = await _get_reconciliation(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    if reconciliation["status"] != "reconciled":
        raise _error(
            "reconciliation-not-closed",
            "That reconciliation is not closed",
            f"{reconciliation['reconciliation_number']} is {reconciliation['status']}; "
            "there is nothing to reopen.",
        )

    await session.execute(text("""
        UPDATE amoeba.reconciliations
        SET status = 'reopened', reopened_at = now(),
            reopened_by_user_id = :user_id, updated_at = now()
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": reconciliation_id, "user_id": user_id})

    return await reconciliation_view(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )


async def candidate_book_lines(
    session: AsyncSession,
    *,
    business_id: UUID,
    reconciliation_id: UUID,
    query: str | None = None,
    amount: Decimal | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Unmatched book lines on this account, from any period.

    `unmatched_book_lines` on the working view is period-scoped, which is right
    for what a reconciliation is about — but a cheque written last month and
    cleared this month is the ordinary reason reconciliation exists. Matching
    already accepts such a line; without this it could not be reached, so the
    operation was supported and unreachable.

    Deliberately not date-bounded: the whole point is to look outside the
    period. It is bounded by the search terms and a hard limit instead.
    """
    reconciliation = await _get_reconciliation(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )

    rows = (await session.execute(text("""
        SELECT jl.id, jl.description, jl.debit, jl.credit,
               (jl.debit - jl.credit) AS amount,
               je.id AS journal_entry_id, je.entry_number, je.entry_date
        FROM amoeba.journal_lines jl
        JOIN amoeba.journal_entries je
          ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
        JOIN amoeba.bank_accounts ba
          ON ba.business_id = jl.business_id
         AND ba.ledger_account_id = jl.ledger_account_id
        WHERE jl.business_id = :bid
          AND ba.id = :bank_account_id
          -- Only posted entries are part of the books.
          AND je.status = 'posted'
          -- A line claimed by any reconciliation, not just this one, is spoken
          -- for; offering it again would let one line clear in two periods.
          AND NOT EXISTS (
              SELECT 1 FROM amoeba.reconciliation_items ri
              WHERE ri.business_id = jl.business_id AND ri.journal_line_id = jl.id
          )
          AND (
            CAST(:query AS text) IS NULL
            OR jl.description ILIKE '%' || :query || '%'
            OR je.description ILIKE '%' || :query || '%'
            OR je.entry_number ILIKE '%' || :query || '%'
          )
          AND (
            CAST(:amount AS numeric) IS NULL
            OR abs(jl.debit - jl.credit) = abs(:amount)
          )
        ORDER BY je.entry_date DESC, je.entry_number DESC
        LIMIT :limit
    """), {
        "bid": business_id,
        "bank_account_id": reconciliation["bank_account_id"],
        "query": query,
        "amount": amount,
        "limit": limit,
    })).mappings().all()
    return [dict(row) for row in rows]
