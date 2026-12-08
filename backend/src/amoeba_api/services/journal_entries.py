"""What a person writes to the ledger by hand: entries, accounts, bank lines.

Until this module the only entries were the ones invoices, bills and their
payments wrote, and the chart of accounts could only be read. An owner's loan,
a partner commission paid by PayPal, a personal charge on the business card —
none of them is a bill or an invoice, so none of them could reach the books,
and a bank reconciliation with one of them on the statement could never close.

The rules that keep a hand-written entry from breaking anything else:

* It may not touch Accounts Receivable or Accounts Payable. Those balances must
  equal the open invoices and bills; a manual line there splits the control
  account from the documents it summarises.
* Only entries written here can be reversed here. A bill payment reversed by a
  generic mirror image would leave the bill saying "paid" while the ledger says
  otherwise, so documents keep their own reversals.
* A posted entry is never edited (`amoeba.protect_posted_journal_entry`). The
  correction is a reversal and a new entry.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.journal_entries import (
    BankTransactionCategorize,
    JournalEntryReversal,
    LedgerAccountCreate,
    LedgerAccountPatch,
    ManualJournalEntryCreate,
)
from amoeba_api.services.accounting_types import (
    LedgerAccountType,
    PAYABLE_TYPES,
    RECEIVABLE_TYPES,
    normal_balance_for,
)
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.document_numbers import allocate_document_number
from amoeba_api.services.idempotency import (
    IdempotencyDisposition,
    begin_idempotent_request,
    complete_idempotent_request,
)
from amoeba_api.services.journals import get_journal_entry
from amoeba_api.services.ledger import assert_balanced, assert_period_open, insert_journal_lines

#: The entries this module writes, and so the only ones it will reverse.
MANUAL_SOURCE_TYPES = ("manual", "bank_categorization")

#: Accounts a hand-written line may not touch. AR and AP must equal their open
#: documents; the other two are maintained by the system, not posted to.
_REFUSED_LINE_TYPES = frozenset(
    str(account_type)
    for account_type in (
        *PAYABLE_TYPES,
        *RECEIVABLE_TYPES,
        LedgerAccountType.OFF_BALANCE,
        LedgerAccountType.EQUITY_UNAFFECTED,
    )
)

#: Types a person may not create here. There is one AR and one AP control
#: account; the two system types are not posted to; and a bank account needs
#: its `bank_accounts` row, which the bank-accounts route makes along with it.
_REFUSED_NEW_TYPES = _REFUSED_LINE_TYPES | {str(LedgerAccountType.ASSET_CASH)}

_ZERO = Decimal("0")


def _error(kind: str, title: str, detail: str, status_code: int = 422) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


# ── Entries ───────────────────────────────────────────────────────────────────


async def _general_journal(session: AsyncSession, *, business_id: UUID) -> UUID:
    """Where hand-written entries go: Odoo's Miscellaneous Operations, or the
    first other general journal when a business has renamed it."""
    journal_id = (await session.execute(text("""
        SELECT id FROM amoeba.accounting_journals
        WHERE business_id = :bid AND journal_type = 'general' AND archived_at IS NULL
        ORDER BY (journal_code = 'MISC') DESC, journal_code
        LIMIT 1
    """), {"bid": business_id})).scalar_one_or_none()
    if journal_id is None:
        raise _error(
            "no-general-journal",
            "No general journal",
            "Configure a general journal (journal type 'general') to post manual entries.",
        )
    return journal_id


async def _usable_accounts(
    session: AsyncSession, *, business_id: UUID, account_ids: set[UUID]
) -> dict[UUID, dict[str, Any]]:
    """Every account the lines name, refusing any a manual line may not use."""
    rows = (await session.execute(text("""
        SELECT id, account_code, name, account_type
        FROM amoeba.ledger_accounts
        WHERE business_id = :bid AND id = ANY(:ids)
          AND active = true AND archived_at IS NULL
    """), {"bid": business_id, "ids": list(account_ids)})).mappings().all()
    found = {row["id"]: dict(row) for row in rows}
    missing = account_ids - set(found)
    if missing:
        raise _error(
            "ledger-account-not-found",
            "Account not found",
            "One or more accounts are not active accounts of this business: "
            + ", ".join(sorted(str(account_id) for account_id in missing)),
        )
    for account in found.values():
        if account["account_type"] in _REFUSED_LINE_TYPES:
            raise _error(
                "account-not-for-manual-entries",
                "That account takes no manual entries",
                f"{account['account_code']} {account['name']} is {account['account_type']}. "
                "Receivables and payables move only through invoices and bills, so "
                "their balances keep matching the open documents.",
            )
    return found


async def _post_entry(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    principal: Principal,
    entry_date: date,
    description: str,
    reference: str | None,
    lines: list[dict[str, Any]],
    source_type: str,
    source_id: UUID | None = None,
    reversal_of_entry_id: UUID | None = None,
) -> UUID:
    """Write one posted entry in the general journal, returning its id."""
    business_id = access.business.id
    await assert_period_open(session, business_id=business_id, on=entry_date)
    assert_balanced(lines, context=description)
    journal_id = await _general_journal(session, business_id=business_id)
    entry_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="journal_entries", prefix="JE-"
    )
    entry_id = (await session.execute(text("""
        INSERT INTO amoeba.journal_entries (
            business_id, journal_id, entry_number, entry_date, status, reference,
            description, currency, source_type, source_id, reversal_of_entry_id,
            posted_at, posted_by_user_id
        ) VALUES (
            :bid, :journal_id, :entry_number, :entry_date, 'posted', :reference,
            :description, :currency, :source_type, :source_id, :reversal_of,
            now(), :user_id
        ) RETURNING id
    """), {
        "bid": business_id,
        "journal_id": journal_id,
        "entry_number": entry_number,
        "entry_date": entry_date,
        "reference": reference,
        "description": description,
        "currency": access.business.base_currency,
        "source_type": source_type,
        "source_id": source_id,
        "reversal_of": reversal_of_entry_id,
        "user_id": principal.profile_id,
    })).scalar_one()
    await insert_journal_lines(
        session, business_id=business_id, entry_id=entry_id, entry_lines=lines
    )
    return entry_id


async def entry_detail(session: AsyncSession, *, business_id: UUID, entry_id: UUID) -> dict[str, Any]:
    """The entry as the journal shows it, plus what reverses it, if anything."""
    entry = await get_journal_entry(session, business_id=business_id, entry_id=entry_id)
    entry["line_count"] = len(entry["lines"])
    entry["reversed_by_entry_id"] = (await session.execute(text("""
        SELECT id FROM amoeba.journal_entries
        WHERE business_id = :bid AND reversal_of_entry_id = :id
        ORDER BY created_at LIMIT 1
    """), {"bid": business_id, "id": entry_id})).scalar_one_or_none()
    return entry


def _audit_state(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "entry_number": entry["entry_number"],
        "entry_date": str(entry["entry_date"]),
        "description": entry["description"],
        "source_type": entry["source_type"],
        "lines": [
            {
                "account_code": line["account_code"],
                "debit": str(line["debit"]),
                "credit": str(line["credit"]),
            }
            for line in entry["lines"]
        ],
    }


async def _replayed(
    session: AsyncSession,
    *,
    business_id: UUID,
    scope: str,
    idempotency_key: str | None,
    request_body: dict[str, Any],
) -> tuple[Any, dict[str, Any] | None]:
    """(state, the first call's entry) — the entry only when this is a retry."""
    if idempotency_key is None:
        return None, None
    state = await begin_idempotent_request(
        session,
        business_id=business_id,
        scope=scope,
        idempotency_key=idempotency_key,
        request_body=request_body,
    )
    if state.disposition is IdempotencyDisposition.REPLAY:
        first = UUID((state.response_body or {})["entry_id"])
        return state, await entry_detail(session, business_id=business_id, entry_id=first)
    return state, None


async def create_manual_entry(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    payload: ManualJournalEntryCreate,
    principal: Principal,
    request_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Post a balanced entry a person wrote, immediately."""
    business_id = access.business.id
    state, first = await _replayed(
        session,
        business_id=business_id,
        scope="journal_entries.create",
        idempotency_key=idempotency_key,
        request_body=payload.model_dump(mode="json"),
    )
    if first is not None:
        return first

    for number, line in enumerate(payload.lines, start=1):
        if (line.debit > _ZERO) == (line.credit > _ZERO):
            raise _error(
                "line-needs-one-side",
                "Each line is a debit or a credit",
                f"Line {number} must have an amount on exactly one side.",
            )
    debits = sum((line.debit for line in payload.lines), _ZERO)
    credits = sum((line.credit for line in payload.lines), _ZERO)
    # Exact, not within `BALANCE_TOLERANCE`: a person typed these figures, so
    # a cent out is a typo to fix, not rounding to absorb.
    if debits != credits:
        raise _error(
            "entry-not-balanced",
            "Debits and credits differ",
            f"Debits total {debits} and credits total {credits}. They must be equal.",
        )
    await _usable_accounts(
        session,
        business_id=business_id,
        account_ids={line.ledger_account_id for line in payload.lines},
    )

    entry_id = await _post_entry(
        session,
        access=access,
        principal=principal,
        entry_date=payload.entry_date,
        description=payload.description,
        reference=payload.reference,
        lines=[
            {
                "ledger_account_id": line.ledger_account_id,
                "description": line.description or payload.description,
                "debit": line.debit,
                "credit": line.credit,
            }
            for line in payload.lines
        ],
        source_type="manual",
    )
    entry = await entry_detail(session, business_id=business_id, entry_id=entry_id)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="journal_entry.posted",
        resource_type="journal_entry",
        resource_id=entry_id,
        before_state=None,
        after_state=_audit_state(entry),
        request_id=request_id,
    )
    if state is not None:
        await complete_idempotent_request(
            session, state, status_code=201, response_body={"entry_id": str(entry_id)}
        )
    return entry


async def reverse_entry(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    entry_id: UUID,
    payload: JournalEntryReversal,
    principal: Principal,
    request_id: str,
) -> dict[str, Any]:
    """Undo a hand-written entry by posting its mirror image.

    The original stays `posted` — the database will not change it — and the
    reversal points back at it. Dated `reversal_date` or today, never the
    original date, so undoing an old entry cannot reach into a closed period.
    """
    business_id = access.business.id
    original = (await session.execute(text("""
        SELECT id, entry_number, status, source_type, source_id, reversal_of_entry_id
        FROM amoeba.journal_entries
        WHERE business_id = :bid AND id = :id
        FOR UPDATE
    """), {"bid": business_id, "id": entry_id})).mappings().one_or_none()
    if original is None:
        raise _error("journal-entry-not-found", "Journal entry not found",
                     "The requested journal entry is not available.", 404)
    if original["source_type"] not in MANUAL_SOURCE_TYPES:
        raise _error(
            "entry-not-manual",
            "Reverse this through its document",
            f"{original['entry_number']} was written by a {original['source_type'] or 'system'} "
            "record. Reverse it from that record (for a bill payment, reverse the "
            "payment on the bill) so the document and the ledger stay in step.",
            409,
        )
    if original["reversal_of_entry_id"] is not None:
        raise _error(
            "entry-is-a-reversal",
            "That entry is a reversal",
            f"{original['entry_number']} reverses another entry. To book it again, post a new entry.",
            409,
        )
    if original["status"] != "posted":
        raise _error("entry-not-posted", "That entry is not posted",
                     f"{original['entry_number']} is {original['status']}.", 409)
    reversed_by = (await session.execute(text("""
        SELECT entry_number FROM amoeba.journal_entries
        WHERE business_id = :bid AND reversal_of_entry_id = :id LIMIT 1
    """), {"bid": business_id, "id": entry_id})).scalar_one_or_none()
    if reversed_by is not None:
        raise _error("entry-already-reversed", "Already reversed",
                     f"{original['entry_number']} was already reversed by {reversed_by}.", 409)
    claimed = (await session.execute(text("""
        SELECT r.reconciliation_number
        FROM amoeba.reconciliation_items ri
        JOIN amoeba.journal_lines jl
          ON jl.id = ri.journal_line_id AND jl.business_id = ri.business_id
        JOIN amoeba.reconciliations r
          ON r.id = ri.reconciliation_id AND r.business_id = ri.business_id
        WHERE ri.business_id = :bid AND jl.journal_entry_id = :id
        LIMIT 1
    """), {"bid": business_id, "id": entry_id})).scalar_one_or_none()
    if claimed is not None:
        raise _error(
            "entry-is-matched",
            "Unmatch it first",
            f"{original['entry_number']} is matched in {claimed}. Unmatch it there "
            "(reopening the reconciliation if it is closed), then reverse it.",
            409,
        )

    before = await entry_detail(session, business_id=business_id, entry_id=entry_id)
    reversal_id = await _post_entry(
        session,
        access=access,
        principal=principal,
        entry_date=payload.reversal_date or date.today(),
        description=f"Reversal of {original['entry_number']} — {payload.reason}",
        reference=original["entry_number"],
        lines=[
            {
                "ledger_account_id": line["ledger_account_id"],
                "party_id": line["party_id"],
                "description": f"Reversed — {line['description'] or ''}".rstrip(" —"),
                "debit": Decimal(str(line["credit"])),
                "credit": Decimal(str(line["debit"])),
            }
            for line in before["lines"]
        ],
        source_type=original["source_type"],
        source_id=original["source_id"],
        reversal_of_entry_id=entry_id,
    )
    if original["source_type"] == "bank_categorization":
        # Free the bank line so it can be categorized again, correctly.
        await session.execute(text("""
            UPDATE amoeba.bank_transactions
            SET journal_entry_id = NULL, version = version + 1, updated_at = now()
            WHERE business_id = :bid AND journal_entry_id = :id
        """), {"bid": business_id, "id": entry_id})

    reversal = await entry_detail(session, business_id=business_id, entry_id=reversal_id)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="journal_entry.reversed",
        resource_type="journal_entry",
        resource_id=entry_id,
        before_state=_audit_state(before),
        after_state={**_audit_state(reversal), "reason": payload.reason},
        request_id=request_id,
    )
    return reversal


# ── Bank lines ────────────────────────────────────────────────────────────────


async def categorize_bank_transaction(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    bank_transaction_id: UUID,
    payload: BankTransactionCategorize,
    principal: Principal,
    request_id: str,
) -> dict[str, Any]:
    """Book one unmatched statement line against an account, and match it.

    Date, amount and reference come from the bank line itself, so the entry
    cannot disagree with the statement it explains. When the bank account has
    an open reconciliation covering the date, the line is matched there too;
    otherwise auto-match picks it up later.
    """
    from amoeba_api.services.reconciliation import match_reconciliation_item

    business_id = access.business.id
    bank = (await session.execute(text("""
        SELECT bt.id, bt.transaction_date, bt.description, bt.amount, bt.currency,
               bt.journal_entry_id, bt.bank_account_id, ba.ledger_account_id,
               ba.account_name
        FROM amoeba.bank_transactions bt
        JOIN amoeba.bank_accounts ba
          ON ba.id = bt.bank_account_id AND ba.business_id = bt.business_id
        WHERE bt.business_id = :bid AND bt.id = :id AND bt.archived_at IS NULL
        FOR UPDATE OF bt
    """), {"bid": business_id, "id": bank_transaction_id})).mappings().one_or_none()
    if bank is None:
        raise _error("bank-transaction-not-found", "Statement line not found",
                     "The requested statement line is not available.", 404)

    # A retry of the same call finds the line already booked by its first try,
    # and returns that rather than refusing.
    if bank["journal_entry_id"] is not None:
        existing = await entry_detail(
            session, business_id=business_id, entry_id=bank["journal_entry_id"]
        )
        if (
            existing["source_type"] == "bank_categorization"
            and existing["reversed_by_entry_id"] is None
            and any(
                line["ledger_account_id"] == payload.ledger_account_id
                for line in existing["lines"]
            )
        ):
            return {"entry": existing, "matched_in": await _matched_in(
                session, business_id=business_id, bank_transaction_id=bank_transaction_id
            )}
        raise _error(
            "bank-transaction-already-booked",
            "That line is already booked",
            f"It is booked by {existing['entry_number']}. Reverse that entry first to "
            "book it differently.",
            409,
        )
    claimed = await _matched_in(
        session, business_id=business_id, bank_transaction_id=bank_transaction_id
    )
    if claimed is not None:
        raise _error(
            "bank-transaction-already-matched",
            "That line is already matched",
            f"It is matched in {claimed}, so the books already explain it.",
            409,
        )
    if bank["currency"] != access.business.base_currency:
        raise _error(
            "foreign-currency-line",
            "Foreign-currency line",
            f"This line is in {bank['currency']}; manual entries are in "
            f"{access.business.base_currency} only.",
        )
    if payload.ledger_account_id == bank["ledger_account_id"]:
        raise _error(
            "same-account",
            "Pick the other side",
            f"That is {bank['account_name']}'s own account. Choose what the money "
            "was for or where it came from.",
        )
    await _usable_accounts(
        session, business_id=business_id, account_ids={payload.ledger_account_id}
    )

    amount = Decimal(str(bank["amount"]))
    if amount == _ZERO:
        raise _error("zero-amount", "Nothing to book", "That statement line is for zero.")
    size = abs(amount)
    description = payload.description or bank["description"] or "Bank line"
    money_in = amount > _ZERO
    lines = [
        {
            "ledger_account_id": bank["ledger_account_id"],
            "description": description,
            "debit": size if money_in else _ZERO,
            "credit": _ZERO if money_in else size,
        },
        {
            "ledger_account_id": payload.ledger_account_id,
            "description": description,
            "debit": _ZERO if money_in else size,
            "credit": size if money_in else _ZERO,
        },
    ]
    entry_id = await _post_entry(
        session,
        access=access,
        principal=principal,
        entry_date=bank["transaction_date"],
        description=description,
        reference=bank["description"],
        lines=lines,
        source_type="bank_categorization",
        source_id=bank_transaction_id,
    )
    await session.execute(text("""
        UPDATE amoeba.bank_transactions
        SET journal_entry_id = :entry_id, version = version + 1, updated_at = now()
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": bank_transaction_id, "entry_id": entry_id})

    reconciliation = (await session.execute(text("""
        SELECT id, reconciliation_number FROM amoeba.reconciliations
        WHERE business_id = :bid AND bank_account_id = :account_id
          AND status IN ('draft', 'reopened')
          AND (statement_starts_on IS NULL OR statement_starts_on <= :on)
          AND (statement_ends_on IS NULL OR statement_ends_on >= :on)
        ORDER BY created_at DESC LIMIT 1
    """), {
        "bid": business_id, "account_id": bank["bank_account_id"],
        "on": bank["transaction_date"],
    })).mappings().one_or_none()
    matched_in = None
    if reconciliation is not None:
        bank_line_id = (await session.execute(text("""
            SELECT id FROM amoeba.journal_lines
            WHERE business_id = :bid AND journal_entry_id = :entry_id
              AND ledger_account_id = :ledger_id
        """), {
            "bid": business_id, "entry_id": entry_id, "ledger_id": bank["ledger_account_id"],
        })).scalar_one()
        await match_reconciliation_item(
            session,
            business_id=business_id,
            reconciliation_id=reconciliation["id"],
            bank_transaction_id=bank_transaction_id,
            journal_line_id=bank_line_id,
        )
        matched_in = reconciliation["reconciliation_number"]

    entry = await entry_detail(session, business_id=business_id, entry_id=entry_id)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="bank_transaction.categorized",
        resource_type="bank_transaction",
        resource_id=bank_transaction_id,
        before_state=None,
        after_state={**_audit_state(entry), "matched_in": matched_in},
        request_id=request_id,
    )
    return {"entry": entry, "matched_in": matched_in}


async def _matched_in(
    session: AsyncSession, *, business_id: UUID, bank_transaction_id: UUID
) -> str | None:
    return (await session.execute(text("""
        SELECT r.reconciliation_number
        FROM amoeba.reconciliation_items ri
        JOIN amoeba.reconciliations r
          ON r.id = ri.reconciliation_id AND r.business_id = ri.business_id
        WHERE ri.business_id = :bid AND ri.bank_transaction_id = :id
        LIMIT 1
    """), {"bid": business_id, "id": bank_transaction_id})).scalar_one_or_none()


# ── Accounts ──────────────────────────────────────────────────────────────────


async def list_ledger_accounts(session: AsyncSession, *, business_id: UUID) -> list[dict[str, Any]]:
    """Active accounts, saying which a hand-written line may use."""
    rows = (await session.execute(text("""
        SELECT id, account_code, name, account_type, normal_balance,
               parent_account_id, active, version
        FROM amoeba.ledger_accounts
        WHERE business_id = :bid AND active = true AND archived_at IS NULL
        ORDER BY account_code
    """), {"bid": business_id})).mappings().all()
    return [
        {**dict(row), "manual_entries_allowed": row["account_type"] not in _REFUSED_LINE_TYPES}
        for row in rows
    ]


def _bumped(code: str) -> str:
    """The code after `code`: its last run of digits plus one, same width.

    Odoo codes come as `2100` or dotted as `1.103.000`; bumping the last
    digits gives `2101` and `1.103.001`, each sorting next to its sibling.
    """
    match = re.search(r"(\d+)(?!.*\d)", code)
    if match is None:
        return f"{code}-1"
    digits = match.group(1)
    bumped = str(int(digits) + 1).zfill(len(digits))
    return code[: match.start()] + bumped + code[match.end():]


def _code_key(code: str) -> tuple:
    return tuple(int(part) if part.isdigit() else part for part in re.split(r"(\d+)", code) if part)


async def _next_code(session: AsyncSession, *, business_id: UUID, account_type: str) -> str:
    """After the highest code of the same type, or failing that, the same family
    (`liability_…`, `income…`). Every code, archived ones included, is taken."""
    rows = (await session.execute(text("""
        SELECT account_code, account_type FROM amoeba.ledger_accounts
        WHERE business_id = :bid
    """), {"bid": business_id})).mappings().all()
    taken = {row["account_code"] for row in rows}
    family = account_type.split("_", 1)[0]
    for candidates in (
        [row["account_code"] for row in rows if row["account_type"] == account_type],
        [row["account_code"] for row in rows if row["account_type"].split("_", 1)[0] == family],
    ):
        if candidates:
            code = max(candidates, key=_code_key)
            while code in taken:
                code = _bumped(code)
            return code
    raise _error(
        "account-code-required",
        "Give the account a code",
        f"There is no {family} account to number this one after. Send account_code.",
    )


async def _account(session: AsyncSession, *, business_id: UUID, account_id: UUID) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT id, account_code, name, account_type, normal_balance,
               parent_account_id, active, version, archived_at
        FROM amoeba.ledger_accounts
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": account_id})).mappings().one_or_none()
    if row is None:
        raise _error("ledger-account-not-found", "Account not found",
                     "The requested account is not available.", 404)
    return dict(row)


async def _refuse_taken(
    session: AsyncSession,
    *,
    business_id: UUID,
    name: str | None,
    code: str | None,
    except_id: UUID | None = None,
) -> None:
    if name is not None:
        clash = (await session.execute(text("""
            SELECT account_code FROM amoeba.ledger_accounts
            WHERE business_id = :bid AND lower(name) = lower(:name)
              AND archived_at IS NULL
              AND (CAST(:except_id AS uuid) IS NULL OR id <> :except_id)
            LIMIT 1
        """), {"bid": business_id, "name": name, "except_id": except_id})).scalar_one_or_none()
        if clash is not None:
            raise _error("account-name-taken", "That name is taken",
                         f"Account {clash} is already called {name}.", 409)
    if code is not None:
        clash = (await session.execute(text("""
            SELECT name FROM amoeba.ledger_accounts
            WHERE business_id = :bid AND account_code = :code
              AND (CAST(:except_id AS uuid) IS NULL OR id <> :except_id)
            LIMIT 1
        """), {"bid": business_id, "code": code, "except_id": except_id})).scalar_one_or_none()
        if clash is not None:
            raise _error("account-code-taken", "That code is taken",
                         f"{code} is already {clash}.", 409)


def _account_state(account: dict[str, Any]) -> dict[str, Any]:
    return {
        "account_code": account["account_code"],
        "name": account["name"],
        "account_type": account["account_type"],
    }


async def create_ledger_account(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    payload: LedgerAccountCreate,
    principal: Principal,
    request_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    business_id = access.business.id
    state = None
    if idempotency_key is not None:
        state = await begin_idempotent_request(
            session,
            business_id=business_id,
            scope="ledger_accounts.create",
            idempotency_key=idempotency_key,
            request_body=payload.model_dump(mode="json"),
        )
        if state.disposition is IdempotencyDisposition.REPLAY:
            first = UUID((state.response_body or {})["account_id"])
            return await _account(session, business_id=business_id, account_id=first)

    try:
        account_type = LedgerAccountType(payload.account_type)
    except ValueError:
        raise _error(
            "unknown-account-type",
            "Unknown account type",
            f"{payload.account_type} is not an account type. Use one of: "
            + ", ".join(sorted(str(t) for t in LedgerAccountType if str(t) not in _REFUSED_NEW_TYPES)),
        ) from None
    if str(account_type) in _REFUSED_NEW_TYPES:
        hint = (
            " Add a bank through bank accounts, which creates its ledger account too."
            if account_type is LedgerAccountType.ASSET_CASH
            else ""
        )
        raise _error(
            "account-type-not-creatable",
            "That type can't be added here",
            f"{account_type} accounts are maintained by Amoeba, not added by hand.{hint}",
        )
    name = payload.name.strip()
    code = payload.account_code.strip() if payload.account_code else None
    await _refuse_taken(session, business_id=business_id, name=name, code=code)
    if code is None:
        code = await _next_code(session, business_id=business_id, account_type=str(account_type))
    if payload.parent_account_id is not None:
        await _account(session, business_id=business_id, account_id=payload.parent_account_id)

    account_id = (await session.execute(text("""
        INSERT INTO amoeba.ledger_accounts (
            business_id, account_code, name, account_type, normal_balance, parent_account_id
        ) VALUES (:bid, :code, :name, :account_type, :normal_balance, :parent)
        RETURNING id
    """), {
        "bid": business_id,
        "code": code,
        "name": name,
        "account_type": str(account_type),
        "normal_balance": normal_balance_for(account_type),
        "parent": payload.parent_account_id,
    })).scalar_one()
    account = await _account(session, business_id=business_id, account_id=account_id)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="ledger_account.created",
        resource_type="ledger_account",
        resource_id=account_id,
        before_state=None,
        after_state=_account_state(account),
        request_id=request_id,
    )
    if state is not None:
        await complete_idempotent_request(
            session, state, status_code=201, response_body={"account_id": str(account_id)}
        )
    return account


async def update_ledger_account(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    account_id: UUID,
    payload: LedgerAccountPatch,
    principal: Principal,
    request_id: str,
) -> dict[str, Any]:
    """Rename or renumber. The type is fixed: changing it would restate every
    balance already posted to the account."""
    business_id = access.business.id
    before = await _account(session, business_id=business_id, account_id=account_id)
    if before["archived_at"] is not None:
        raise _error("ledger-account-archived", "That account is archived",
                     "Archived accounts can't be changed.", 409)
    if before["version"] != payload.expected_version:
        raise _error("version-conflict", "Changed since you read it",
                     "The account changed since it was read. Read it again and retry.", 409)
    name = payload.name.strip() if payload.name else None
    code = payload.account_code.strip() if payload.account_code else None
    await _refuse_taken(
        session, business_id=business_id, name=name, code=code, except_id=account_id
    )
    await session.execute(text("""
        UPDATE amoeba.ledger_accounts
        SET name = COALESCE(:name, name),
            account_code = COALESCE(:code, account_code),
            version = version + 1, updated_at = now()
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": account_id, "name": name, "code": code})
    account = await _account(session, business_id=business_id, account_id=account_id)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="ledger_account.updated",
        resource_type="ledger_account",
        resource_id=account_id,
        before_state=_account_state(before),
        after_state=_account_state(account),
        request_id=request_id,
    )
    return account
