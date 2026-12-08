"""Transactional tenant-scoped vendor bill operations."""

import base64
import binascii
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.vendor_bills import (
    ReviewItemSummary,
    VendorBillCreate,
    VendorBillDetail,
    VendorBillLineSummary,
    VendorBillPatch,
    VendorBillPayment,
    VendorBillPaymentReversal,
    VendorBillPaymentSummary,
    VendorBillReversal,
    VendorBillSummary,
    VendorBillTransition,
)
from amoeba_api.services.accounting_types import (
    CASH_AND_BANK_TYPES,
    EXPENSE_CODING_TYPES,
    PAYABLE_TYPES,
    LedgerAccountType,
    account_type_values,
)
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.document_numbers import allocate_document_number
from amoeba_api.services.ledger import assert_balanced, insert_journal_lines
from amoeba_api.services import tax as tax_service
from amoeba_api.services import tax_periods


def _error(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


def _not_found() -> ApplicationError:
    return _error("vendor-bill-not-found", "Vendor bill not found", "The requested vendor bill is not available.", 404)


def _version_conflict() -> ApplicationError:
    return _error(
        "vendor-bill-version-conflict",
        "Vendor bill version conflict",
        "The vendor bill was changed by another request. Refresh and try again.",
    )


_POSTABLE = {"draft"}
_VOIDABLE = {"draft", "posted"}
_PAYABLE = {"posted", "partial"}
_EDITABLE = {"draft"}
_RESETTABLE = {"posted"}


# ---------------------------------------------------------------------------
# Account / journal helpers
# ---------------------------------------------------------------------------

async def _get_ap_account(session: AsyncSession, *, business_id: UUID) -> UUID:
    row = (await session.execute(text("""
        SELECT id FROM amoeba.ledger_accounts
        WHERE business_id = :bid AND account_type = ANY(:account_types)
          AND active = true AND archived_at IS NULL
        ORDER BY account_code LIMIT 1
    """), {
        "bid": business_id,
        "account_types": account_type_values(PAYABLE_TYPES),
    })).scalar_one_or_none()
    if row is None:
        raise _error(
            "no-ap-account",
            "No Accounts Payable account",
            f"Configure a {LedgerAccountType.LIABILITY_PAYABLE} ledger account to post bills.",
            422,
        )
    return row


async def _get_expense_account(session: AsyncSession, *, business_id: UUID) -> UUID:
    # `EXPENSE_CODING_TYPES` is ordered most-preferred first; the ORDER BY
    # reproduces that preference. There is deliberately no second query — the
    # old fallback selected a strict subset of this result set and could never
    # return a row this one missed.
    row = (await session.execute(text("""
        SELECT id FROM amoeba.ledger_accounts
        WHERE business_id = :bid AND account_type = ANY(:account_types)
          AND active = true AND archived_at IS NULL
        ORDER BY array_position(CAST(:account_types AS text[]), account_type), account_code
        LIMIT 1
    """), {
        "bid": business_id,
        "account_types": account_type_values(EXPENSE_CODING_TYPES),
    })).scalar_one_or_none()
    if row is None:
        raise _error(
            "no-expense-account",
            "No expense account",
            f"Configure a {LedgerAccountType.EXPENSE} ledger account to post bills.",
            422,
        )
    return row


async def _get_purchase_journal(session: AsyncSession, *, business_id: UUID) -> UUID:
    row = (await session.execute(text("""
        SELECT id FROM amoeba.accounting_journals
        WHERE business_id = :bid AND journal_type = 'purchase'
          AND archived_at IS NULL
        ORDER BY journal_code LIMIT 1
    """), {"bid": business_id})).scalar_one_or_none()
    if row is None:
        raise _error(
            "no-purchase-journal",
            "No purchase journal",
            "Configure a purchase journal to post bills.",
            422,
        )
    return row


# ---------------------------------------------------------------------------
# Journal entry helpers — every entry is balance-checked before it is written
# ---------------------------------------------------------------------------

async def _resolve_line_tax(
    session: AsyncSession,
    *,
    business_id: UUID,
    bill_id: UUID,
    tax_code_id: UUID | None,
    taxable: Decimal,
    on_date: date,
) -> tuple[Decimal, dict[str, Any] | None]:
    """Tax for one line, as (amount, rate snapshot).

    A line whose tax cannot be resolved is recorded as a hold and contributes
    zero tax, so the draft still saves. `post_bill` re-resolves and refuses to
    post while any hold stands.
    """
    if tax_code_id is None:
        return Decimal("0"), None
    try:
        config = await tax_service.load_tax_code(
            session, business_id=business_id, tax_code_id=tax_code_id
        )
        rate, rate_id = await tax_service.resolve_tax_rate(
            session, business_id=business_id, tax_code_id=tax_code_id, on_date=on_date
        )
    except tax_service.TaxHold as hold:
        await tax_periods.record_review_item(
            session,
            business_id=business_id,
            source_type="vendor_bill",
            source_id=bill_id,
            hold=hold,
        )
        return Decimal("0"), None

    return tax_service.compute_tax(taxable, rate), {
        "tax_code": config.tax_code,
        "tax_rate_id": str(rate_id),
        "rate": str(rate),
        "resolved_on": on_date.isoformat(),
    }


#: Both helpers now live in `services.ledger`, so Accounts Payable and
#: Accounts Receivable balance-check and write journal lines through one
#: implementation. AR had neither, which is how it came to void an invoice
#: without reversing it. The private aliases keep this module's call sites and
#: its structural tests reading as before.
_assert_balanced = assert_balanced
_insert_journal_lines = insert_journal_lines


async def _resolve_posting_tax(
    session: AsyncSession,
    *,
    business_id: UUID,
    bill_lines: list[dict[str, Any]],
    fallback_expense_id: UUID,
    on_date: date,
) -> list[dict[str, Any]]:
    """Resolve tax for every taxed line, or raise `TaxHold` for the caller.

    Raising rather than skipping is deliberate: a bill must post with all of
    its tax or none of it, never with a silently dropped line.
    """
    resolved: list[dict[str, Any]] = []
    for line in bill_lines:
        if line.get("tax_code_id") is None:
            continue
        config = await tax_service.load_tax_code(
            session, business_id=business_id, tax_code_id=line["tax_code_id"]
        )
        rate, rate_id = await tax_service.resolve_tax_rate(
            session, business_id=business_id,
            tax_code_id=line["tax_code_id"], on_date=on_date,
        )
        recoverable_account, nonrecoverable_account = tax_service.input_tax_routing(
            config, line_expense_account_id=line.get("expense_account_id") or fallback_expense_id
        )
        tax_amount = tax_service.compute_tax(Decimal(str(line["subtotal"])), rate)
        recoverable, nonrecoverable = tax_service.split_recoverable(
            tax_amount, config.recoverability_percent
        )
        resolved.append({
            "line_id": line["id"],
            "config": config,
            "taxable": Decimal(str(line["subtotal"])),
            "tax_amount": tax_amount,
            "recoverable": recoverable,
            "nonrecoverable": nonrecoverable,
            "recoverable_account_id": recoverable_account,
            "nonrecoverable_account_id": nonrecoverable_account,
            "rate": rate,
            "rate_id": rate_id,
        })
    return resolved


async def _bill_lines(session: AsyncSession, *, business_id: UUID, bill_id: UUID) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT id, line_number, description, subtotal, expense_account_id,
               tax_code_id, tax_amount, source_metadata
        FROM amoeba.vendor_bill_lines
        WHERE business_id = :bid AND vendor_bill_id = :bill_id AND archived_at IS NULL
        ORDER BY line_number
    """), {"bid": business_id, "bill_id": bill_id})).mappings().all()
    return [dict(row) for row in rows]


async def _post_reversing_entry(
    session: AsyncSession,
    *,
    business_id: UUID,
    bill: dict[str, Any],
    principal: Principal,
    reason: str,
    reversal_date: date | None = None,
) -> UUID:
    """Post a reversal of the bill's journal entry.

    Shared by `void_bill` and `reset_to_draft`. A posted journal entry is never
    edited — `amoeba.protect_posted_journal_entry` rejects that at the database
    level and the append-only ledger forbids it in principle — so the only
    correct way to undo one is to post its mirror image.

    The reversal is dated `reversal_date` or today, never the original
    `bill_date`, so undoing an old bill cannot reach back into a closed period.
    """
    bill_id = bill["id"]
    ap_account_id = await _get_ap_account(session, business_id=business_id)
    fallback_expense_id = await _get_expense_account(session, business_id=business_id)
    journal_id = await _get_purchase_journal(session, business_id=business_id)
    bill_lines = await _bill_lines(session, business_id=business_id, bill_id=bill_id)

    label = "Void" if reason == "void" else "Reset to draft"
    source_type = "vendor_bill_void" if reason == "void" else "vendor_bill_reset"

    # CR Expense — one line per original bill line, mirroring the posting.
    entry_lines: list[dict[str, Any]] = [
        {
            "ledger_account_id": line["expense_account_id"] or fallback_expense_id,
            "party_id": bill["vendor_id"],
            "description": line["description"] or f"{label} — Bill {bill['bill_number']}",
            "debit": Decimal("0"),
            "credit": Decimal(str(line["subtotal"])),
        }
        for line in bill_lines
    ]

    # Mirror the tax exactly as posted. The original tax transactions are the
    # source of truth here, not a fresh rate lookup: re-resolving could pick up
    # a rate edited since, and reverse a different figure than was posted.
    posted_tax = (await session.execute(text("""
        SELECT tt.id, tt.tax_code_id, tt.taxable_amount, tt.tax_amount,
               tt.recoverable_amount, tt.tax_period_id, tt.direction,
               tc.input_tax_account_id, tc.nonrecoverable_tax_account_id
        FROM amoeba.tax_transactions tt
        JOIN amoeba.tax_codes tc
          ON tc.id = tt.tax_code_id AND tc.business_id = tt.business_id
        WHERE tt.business_id = :bid AND tt.source_type = 'vendor_bill'
          AND tt.source_id = :bill_id
    """), {"bid": business_id, "bill_id": bill_id})).mappings().all()

    net_tax = Decimal("0")
    for row in posted_tax:
        recoverable = Decimal(str(row["recoverable_amount"]))
        nonrecoverable = Decimal(str(row["tax_amount"])) - recoverable
        net_tax += Decimal(str(row["tax_amount"]))
        if recoverable != 0:
            entry_lines.append({
                "ledger_account_id": row["input_tax_account_id"],
                "party_id": bill["vendor_id"],
                "description": f"{label} — Bill {bill['bill_number']} — input tax reversed",
                "debit": Decimal("0"),
                "credit": recoverable,
            })
        if nonrecoverable != 0:
            entry_lines.append({
                "ledger_account_id": row["nonrecoverable_tax_account_id"] or fallback_expense_id,
                "party_id": bill["vendor_id"],
                "description": f"{label} — Bill {bill['bill_number']} — irrecoverable tax reversed",
                "debit": Decimal("0"),
                "credit": nonrecoverable,
            })
    # DR Accounts Payable — clears the credit the posting created.
    entry_lines.append({
        "ledger_account_id": ap_account_id,
        "party_id": bill["vendor_id"],
        "description": f"{label} — Bill {bill['bill_number']} — payable reversed",
        "debit": Decimal(str(bill["total"])),
        "credit": Decimal("0"),
    })

    _assert_balanced(entry_lines, context=f"Reversal of vendor bill {bill['bill_number']}")

    entry_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="journal_entries", prefix="JE-"
    )
    entry_id = (await session.execute(text("""
        INSERT INTO amoeba.journal_entries (
            business_id, journal_id, entry_number, entry_date, status,
            description, currency, source_type, source_id,
            reversal_of_entry_id, posted_at, posted_by_user_id
        ) VALUES (
            :bid, :journal_id, :entry_number, :entry_date, 'posted',
            :description, :currency, :source_type, :bill_id,
            :reversal_of_entry_id, now(), :user_id
        ) RETURNING id
    """), {
        "bid": business_id,
        "journal_id": journal_id,
        "entry_number": entry_number,
        "entry_date": reversal_date or date.today(),
        "description": f"{label} — Vendor Bill {bill['bill_number']}",
        "currency": bill["currency"],
        "source_type": source_type,
        "bill_id": bill_id,
        "reversal_of_entry_id": bill.get("journal_entry_id"),
        "user_id": principal.profile_id,
    })).scalar_one()

    await _insert_journal_lines(
        session, business_id=business_id, entry_id=entry_id, entry_lines=entry_lines
    )

    # Negated rows, so a period's net tax stays a plain SUM. Migration 0042
    # relaxed the non-negative check specifically to allow this.
    for row in posted_tax:
        await session.execute(text("""
            INSERT INTO amoeba.tax_transactions (
                business_id, tax_period_id, source_type, source_id,
                journal_entry_id, tax_code_id, direction,
                taxable_amount, tax_amount, recoverable_amount,
                currency, transaction_date, reporting_metadata
            ) VALUES (
                :bid, :period_id, :source_type, :source_id,
                :entry_id, :tax_code_id, :direction,
                -CAST(:taxable AS numeric), -CAST(:tax AS numeric),
                -CAST(:recoverable AS numeric),
                :currency, :transaction_date,
                CAST(:metadata AS jsonb)
            )
        """), {
            "bid": business_id,
            "period_id": row["tax_period_id"],
            "source_type": source_type,
            "source_id": bill_id,
            "entry_id": entry_id,
            "tax_code_id": row["tax_code_id"],
            "direction": row["direction"],
            "taxable": row["taxable_amount"],
            "tax": row["tax_amount"],
            "recoverable": row["recoverable_amount"],
            "currency": bill["currency"],
            "transaction_date": reversal_date or date.today(),
            "metadata": json.dumps({"reverses_tax_transaction_id": str(row["id"])}),
        })

    return entry_id


# ---------------------------------------------------------------------------
# Cursor helpers for keyset pagination on (created_at DESC, id)
# ---------------------------------------------------------------------------

def _encode_bill_cursor(bill: VendorBillSummary) -> str:
    raw = json.dumps([bill.created_at.isoformat(), str(bill.id)], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _decode_bill_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError
        return datetime.fromisoformat(value[0]), UUID(value[1])
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as exc:
        raise _error("invalid-cursor", "Invalid cursor", "The cursor is not valid for this bill list.", 422) from exc


# ---------------------------------------------------------------------------
# Read helpers
# ---------------------------------------------------------------------------

async def _build_detail(session: AsyncSession, *, business_id: UUID, bill_id: UUID, can_write: bool = True) -> VendorBillDetail:
    row = (await session.execute(text("""
        SELECT vb.*,
               p.display_name AS vendor_name,
               eii.sender_email AS inbox_sender_email
        FROM amoeba.vendor_bills vb
        LEFT JOIN amoeba.parties p
          ON p.id = vb.vendor_id AND p.business_id = vb.business_id AND p.archived_at IS NULL
        LEFT JOIN amoeba.email_inbox_items eii
          ON eii.draft_invoice_id = vb.id AND eii.business_id = vb.business_id
        WHERE vb.business_id = :bid AND vb.id = :bill_id AND vb.archived_at IS NULL
    """), {"bid": business_id, "bill_id": bill_id})).mappings().one_or_none()
    if row is None:
        raise _not_found()

    lines_rows = (await session.execute(text("""
        SELECT id, line_number, description, quantity, unit_price, subtotal,
               expense_account_id, tax_code_id, tax_amount
        FROM amoeba.vendor_bill_lines
        WHERE business_id = :bid AND vendor_bill_id = :bill_id AND archived_at IS NULL
        ORDER BY line_number, id
    """), {"bid": business_id, "bill_id": bill_id})).mappings().all()

    lines = [VendorBillLineSummary.model_validate(dict(r)) for r in lines_rows]

    # Open holds travel with the bill, so a post that could not complete
    # explains itself on the response rather than through a separate lookup.
    review_rows = (await session.execute(text("""
        SELECT id, reason_code, detail, status
        FROM amoeba.accounting_review_items
        WHERE business_id = :bid AND source_type = 'vendor_bill'
          AND source_id = :bill_id AND status = 'open'
        ORDER BY created_at
    """), {"bid": business_id, "bill_id": bill_id})).mappings().all()
    review_items = [ReviewItemSummary.model_validate(dict(r)) for r in review_rows]

    # The credited line of each payment's entry is where the money is booked as
    # having left; it is read from the entry rather than trusted to the bank
    # account, because payments before 0062 recorded no bank account at all.
    payment_rows = (await session.execute(text("""
        SELECT vbp.id, vbp.amount, vbp.payment_date, vbp.payment_method, vbp.reference,
               vbp.bank_account_id, vbp.journal_entry_id,
               credited.ledger_account_id, la.name AS ledger_account_name,
               r.reversal_date AS reversed_on, r.reason AS reversal_reason,
               r.id IS NOT NULL AS reversed
        FROM amoeba.vendor_bill_payments vbp
        LEFT JOIN LATERAL (
            SELECT jl.ledger_account_id
            FROM amoeba.journal_lines jl
            WHERE jl.business_id = vbp.business_id
              AND jl.journal_entry_id = vbp.journal_entry_id
              AND jl.credit > 0
            ORDER BY jl.line_number
            LIMIT 1
        ) credited ON true
        LEFT JOIN amoeba.ledger_accounts la
          ON la.business_id = vbp.business_id AND la.id = credited.ledger_account_id
        LEFT JOIN amoeba.vendor_bill_payment_reversals r
          ON r.business_id = vbp.business_id AND r.vendor_bill_payment_id = vbp.id
        WHERE vbp.business_id = :bid AND vbp.vendor_bill_id = :bill_id
        ORDER BY vbp.payment_date, vbp.created_at
    """), {"bid": business_id, "bill_id": bill_id})).mappings().all()
    payments = [VendorBillPaymentSummary.model_validate(dict(r)) for r in payment_rows]

    status = row["status"]
    return VendorBillDetail(
        id=row["id"],
        business_id=row["business_id"],
        bill_number=row["bill_number"],
        vendor_id=row["vendor_id"],
        vendor_name=row.get("vendor_name"),
        vendor_reference=row.get("vendor_reference"),
        status=status,
        bill_date=row.get("bill_date"),
        due_date=row.get("due_date"),
        currency=row["currency"],
        exchange_rate=row.get("exchange_rate"),
        subtotal=row["subtotal"],
        tax_total=row["tax_total"],
        total=row["total"],
        amount_paid=row["amount_paid"],
        amount_due=row["amount_due"],
        journal_entry_id=row.get("journal_entry_id"),
        version=row["version"],
        created_at=row["created_at"],
        can_post=can_write and status in _POSTABLE,
        can_void=can_write and status in _VOIDABLE,
        can_pay=can_write and status in _PAYABLE,
        can_edit=can_write and status in _EDITABLE,
        can_reset_to_draft=can_write and status in _RESETTABLE,
        lines=lines,
        review_items=review_items,
        payments=payments,
    )


async def _locked_bill(session: AsyncSession, *, business_id: UUID, bill_id: UUID) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT * FROM amoeba.vendor_bills
        WHERE business_id = :bid AND id = :bill_id AND archived_at IS NULL
        FOR UPDATE
    """), {"bid": business_id, "bill_id": bill_id})).mappings().one_or_none()
    if row is None:
        raise _not_found()
    return dict(row)


# ---------------------------------------------------------------------------
# Public service functions
# ---------------------------------------------------------------------------

async def list_bills(
    session: AsyncSession,
    *,
    business_id: UUID,
    status: str | None,
    limit: int,
    cursor: str | None,
    include_void: bool = False,
) -> tuple[list[VendorBillSummary], str | None]:
    decoded = _decode_bill_cursor(cursor)
    params: dict[str, Any] = {
        "bid": business_id,
        "status_filter": status,
        "include_void": include_void,
        "fetch_limit": limit + 1,
        "cursor_ts": decoded[0] if decoded else None,
        "cursor_id": str(decoded[1]) if decoded else None,
    }
    rows = (await session.execute(text("""
        SELECT vb.id, vb.bill_number, vb.vendor_id, vb.status,
               vb.bill_date, vb.due_date, vb.currency, vb.total, vb.amount_due,
               vb.created_at,
               p.display_name AS vendor_name
        FROM amoeba.vendor_bills vb
        LEFT JOIN amoeba.parties p
          ON p.id = vb.vendor_id AND p.business_id = vb.business_id AND p.archived_at IS NULL
        WHERE vb.business_id = :bid
          AND vb.archived_at IS NULL
          AND (CAST(:status_filter AS text) IS NULL OR vb.status = :status_filter)
          -- Void bills stay recorded and readable, but out of the default list.
          AND (
            :include_void = true
            OR CAST(:status_filter AS text) IS NOT NULL
            OR vb.status <> 'void'
          )
          AND (
            CAST(:cursor_ts AS timestamptz) IS NULL
            OR (vb.created_at, vb.id) < (
                CAST(:cursor_ts AS timestamptz),
                CAST(:cursor_id AS uuid)
            )
          )
        ORDER BY vb.created_at DESC, vb.id DESC
        LIMIT :fetch_limit
    """), params)).mappings().all()

    items = [
        VendorBillSummary(
            id=r["id"],
            bill_number=r["bill_number"],
            vendor_id=r["vendor_id"],
            vendor_name=r.get("vendor_name"),
            status=r["status"],
            bill_date=r.get("bill_date"),
            due_date=r.get("due_date"),
            currency=r["currency"],
            total=r["total"],
            amount_due=r["amount_due"],
            created_at=r["created_at"],
        )
        for r in rows
    ]

    has_more = len(items) > limit
    if has_more:
        items = items[:limit]

    next_cursor = _encode_bill_cursor(items[-1]) if has_more else None
    return items, next_cursor


async def get_bill_detail(session: AsyncSession, *, business_id: UUID, bill_id: UUID, can_write: bool = True) -> VendorBillDetail:
    return await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=can_write)


async def create_bill(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    payload: VendorBillCreate,
    principal: Principal | None,
    request_id: str,
    actor_agent_id: UUID | None = None,
) -> VendorBillDetail:
    """Draft a bill. `actor_agent_id` in place of `principal` when an agent
    drafts it as itself (the AP clerk); the audit event then names the agent."""
    business_id = access.business.id

    # Verify vendor exists in this business
    vendor_row = (await session.execute(text("""
        SELECT id FROM amoeba.parties
        WHERE business_id = :bid AND id = :vendor_id AND archived_at IS NULL
    """), {"bid": business_id, "vendor_id": payload.vendor_id})).scalar_one_or_none()
    if vendor_row is None:
        raise _error("vendor-not-found", "Vendor not found", "The vendor does not exist in this business.", 404)

    bill_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="vendor_bills", prefix="BILL-"
    )
    bill_date = payload.bill_date or date.today()

    subtotal = sum((line.quantity * line.unit_price for line in payload.lines), Decimal("0"))
    # Tax is resolved below, once the bill id exists to hang any hold on.
    tax_total = Decimal("0")
    total = subtotal

    bill_id = (await session.execute(text("""
        INSERT INTO amoeba.vendor_bills (
            business_id, vendor_id, bill_number, vendor_reference,
            status, bill_date, due_date, currency,
            subtotal, tax_total, total, amount_paid, amount_due
        ) VALUES (
            :bid, :vendor_id, :bill_number, :vendor_reference,
            'draft', :bill_date, :due_date, :currency,
            :subtotal, :tax_total, :total, 0, :total
        ) RETURNING id
    """), {
        "bid": business_id,
        "vendor_id": payload.vendor_id,
        "bill_number": bill_number,
        "vendor_reference": payload.vendor_reference,
        "bill_date": bill_date,
        "due_date": payload.due_date,
        "currency": payload.currency,
        "subtotal": subtotal,
        "tax_total": tax_total,
        "total": total,
    })).scalar_one()

    for num, line in enumerate(payload.lines, start=1):
        line_subtotal = line.quantity * line.unit_price
        line_tax, snapshot = await _resolve_line_tax(
            session,
            business_id=business_id,
            bill_id=bill_id,
            tax_code_id=line.tax_code_id,
            taxable=line_subtotal,
            on_date=bill_date,
        )
        tax_total += line_tax
        await session.execute(text("""
            INSERT INTO amoeba.vendor_bill_lines (
                business_id, vendor_bill_id, line_number,
                description, quantity, unit_price, subtotal,
                tax_amount, expense_account_id, tax_code_id, source_metadata
            ) VALUES (
                :bid, :bill_id, :line_number,
                :description, :quantity, :unit_price, :subtotal,
                :tax_amount, :expense_account_id, :tax_code_id,
                CAST(:source_metadata AS jsonb)
            )
        """), {
            "bid": business_id,
            "bill_id": bill_id,
            "line_number": num,
            "description": line.description,
            "quantity": line.quantity,
            "unit_price": line.unit_price,
            "subtotal": line_subtotal,
            "tax_amount": line_tax,
            "expense_account_id": line.expense_account_id,
            "tax_code_id": line.tax_code_id,
            # The resolved rate is snapshotted so the draft's stated total stays
            # reproducible even if the rate table is edited later.
            "source_metadata": json.dumps({"tax": snapshot} if snapshot else {}),
        })

    # Totals follow from the lines, so they are written once the tax is known.
    await session.execute(text("""
        UPDATE amoeba.vendor_bills
        SET tax_total = :tax_total, total = :total, amount_due = :total,
            updated_at = now()
        WHERE business_id = :bid AND id = :bill_id
    """), {
        "bid": business_id, "bill_id": bill_id,
        "tax_total": tax_total, "total": subtotal + tax_total,
    })

    detail = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="vendor_bill.created",
        resource_type="vendor_bill",
        resource_id=bill_id,
        before_state=None,
        after_state=detail.model_dump(mode="json"),
        request_id=request_id,
        actor_agent_id=actor_agent_id,
    )
    return detail


async def update_bill(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    bill_id: UUID,
    payload: VendorBillPatch,
    principal: Principal,
    request_id: str,
) -> VendorBillDetail:
    business_id = access.business.id
    current = await _locked_bill(session, business_id=business_id, bill_id=bill_id)
    if current["status"] not in _EDITABLE:
        raise _error("vendor-bill-not-editable", "Vendor bill cannot be edited", "Only draft bills can be edited.")
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    before = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)

    # Build SET clause from provided fields
    updates: dict[str, Any] = {}
    if payload.vendor_id is not None:
        vendor_row = (await session.execute(text("""
            SELECT id FROM amoeba.parties
            WHERE business_id = :bid AND id = :vendor_id AND archived_at IS NULL
        """), {"bid": business_id, "vendor_id": payload.vendor_id})).scalar_one_or_none()
        if vendor_row is None:
            raise _error("vendor-not-found", "Vendor not found", "The vendor does not exist in this business.", 404)
        updates["vendor_id"] = payload.vendor_id
    if payload.bill_date is not None:
        updates["bill_date"] = payload.bill_date
    if payload.due_date is not None:
        updates["due_date"] = payload.due_date
    if payload.currency is not None:
        updates["currency"] = payload.currency
    if payload.vendor_reference is not None:
        updates["vendor_reference"] = payload.vendor_reference

    # Replace lines if provided, recalculating totals
    if payload.lines is not None:
        await session.execute(text("""
            UPDATE amoeba.vendor_bill_lines
            SET archived_at = now()
            WHERE business_id = :bid AND vendor_bill_id = :bill_id AND archived_at IS NULL
        """), {"bid": business_id, "bill_id": bill_id})
        subtotal = Decimal("0")
        tax_total = Decimal("0")
        on_date = payload.bill_date or current.get("bill_date") or date.today()
        for num, line in enumerate(payload.lines, start=1):
            line_subtotal = line.quantity * line.unit_price
            subtotal += line_subtotal
            line_tax, snapshot = await _resolve_line_tax(
                session,
                business_id=business_id,
                bill_id=bill_id,
                tax_code_id=line.tax_code_id,
                taxable=line_subtotal,
                on_date=on_date,
            )
            tax_total += line_tax
            await session.execute(text("""
                INSERT INTO amoeba.vendor_bill_lines (
                    business_id, vendor_bill_id, line_number,
                    description, quantity, unit_price, subtotal,
                    tax_amount, expense_account_id, tax_code_id, source_metadata
                ) VALUES (
                    :bid, :bill_id, :line_number,
                    :description, :quantity, :unit_price, :subtotal,
                    :tax_amount, :expense_account_id, :tax_code_id,
                    CAST(:source_metadata AS jsonb)
                )
            """), {
                "bid": business_id,
                "bill_id": bill_id,
                "line_number": num,
                "description": line.description,
                "quantity": line.quantity,
                "unit_price": line.unit_price,
                "subtotal": line_subtotal,
                "tax_amount": line_tax,
                "expense_account_id": line.expense_account_id,
                "tax_code_id": line.tax_code_id,
                "source_metadata": json.dumps({"tax": snapshot} if snapshot else {}),
            })
        total = subtotal + tax_total
        updates["subtotal"] = subtotal
        updates["tax_total"] = tax_total
        updates["total"] = total
        updates["amount_due"] = total

    if updates:
        set_clause = ", ".join(f"{k} = :{k}" for k in updates)
        params = {"bid": business_id, "bill_id": bill_id, **updates}
        await session.execute(text(f"""
            UPDATE amoeba.vendor_bills
            SET {set_clause}, version = version + 1, updated_at = now()
            WHERE business_id = :bid AND id = :bill_id AND archived_at IS NULL
        """), params)

    detail = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="vendor_bill.updated",
        resource_type="vendor_bill",
        resource_id=bill_id,
        before_state=before.model_dump(mode="json"),
        after_state=detail.model_dump(mode="json"),
        request_id=request_id,
    )
    return detail


async def reset_to_draft(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    bill_id: UUID,
    payload: VendorBillReversal,
    principal: Principal,
    request_id: str,
) -> VendorBillDetail:
    business_id = access.business.id
    current = await _locked_bill(session, business_id=business_id, bill_id=bill_id)
    if current["status"] not in _RESETTABLE:
        raise _error(
            "vendor-bill-not-resettable",
            "Vendor bill cannot be reset to draft",
            "Only posted bills without payments can be reset to draft.",
        )
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    if current["amount_paid"] and current["amount_paid"] > 0:
        raise _error(
            "vendor-bill-has-payments",
            "Vendor bill has payments",
            "Cannot reset a bill to draft once payments have been recorded.",
        )
    before = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)

    # Neutralise the posting with a reversal. The original entry stays
    # `posted` and untouched — `amoeba.protect_posted_journal_entry` rejects
    # any UPDATE of a posted entry, and the append-only ledger forbids it
    # regardless. `void_bill` takes the same path.
    if current.get("journal_entry_id"):
        await _post_reversing_entry(
            session,
            business_id=business_id,
            bill=current,
            principal=principal,
            reason="reset",
            reversal_date=payload.reversal_date,
        )

    await session.execute(text("""
        UPDATE amoeba.vendor_bills
        SET status = 'draft', journal_entry_id = NULL,
            version = version + 1, updated_at = now()
        WHERE business_id = :bid AND id = :bill_id AND version = :expected_version
    """), {
        "bid": business_id,
        "bill_id": bill_id,
        "expected_version": payload.expected_version,
    })

    detail = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="vendor_bill.reset_to_draft",
        resource_type="vendor_bill",
        resource_id=bill_id,
        before_state=before.model_dump(mode="json"),
        after_state=detail.model_dump(mode="json"),
        request_id=request_id,
    )
    return detail


async def post_bill(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    bill_id: UUID,
    payload: VendorBillTransition,
    principal: Principal,
    request_id: str,
) -> VendorBillDetail:
    business_id = access.business.id
    current = await _locked_bill(session, business_id=business_id, bill_id=bill_id)
    if current["status"] not in _POSTABLE:
        raise _error("vendor-bill-not-postable", "Vendor bill cannot be posted", "Only draft bills can be posted.")
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    before = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)

    ap_account_id = await _get_ap_account(session, business_id=business_id)
    fallback_expense_id = await _get_expense_account(session, business_id=business_id)
    journal_id = await _get_purchase_journal(session, business_id=business_id)

    # Load bill lines for per-line expense coding
    bill_lines = await _bill_lines(session, business_id=business_id, bill_id=bill_id)
    entry_date = current.get("bill_date") or date.today()

    # Resolve the period and every line's tax before writing anything. A
    # failure here is a hold, not an error: the bill stays draft, the reason
    # goes to the review queue, and the caller sees it on the detail.
    try:
        period = await tax_periods.resolve_or_create_period(
            session, business_id=business_id, on_date=entry_date
        )
        tax_periods.assert_period_accepts_posting(period)
        taxed = await _resolve_posting_tax(
            session,
            business_id=business_id,
            bill_lines=bill_lines,
            fallback_expense_id=fallback_expense_id,
            on_date=entry_date,
        )
    except tax_service.TaxHold as hold:
        await tax_periods.record_review_item(
            session,
            business_id=business_id,
            source_type="vendor_bill",
            source_id=bill_id,
            hold=hold,
        )
        return await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)

    # DR Expense per line, DR recoverable input tax, DR any nonrecoverable
    # remainder into the cost, CR Accounts Payable for the gross. Assembled in
    # full and balance-checked before a single row is written.
    entry_lines: list[dict[str, Any]] = [
        {
            "ledger_account_id": line["expense_account_id"] or fallback_expense_id,
            "party_id": current["vendor_id"],
            "description": line["description"] or f"Vendor Bill {current['bill_number']}",
            "debit": Decimal(str(line["subtotal"])),
            "credit": Decimal("0"),
        }
        for line in bill_lines
    ]
    for item in taxed:
        if item["recoverable"] != 0:
            entry_lines.append({
                "ledger_account_id": item["recoverable_account_id"],
                "party_id": current["vendor_id"],
                "description": f"Vendor Bill {current['bill_number']} — input tax",
                "debit": item["recoverable"],
                "credit": Decimal("0"),
            })
        if item["nonrecoverable"] != 0:
            entry_lines.append({
                "ledger_account_id": item["nonrecoverable_account_id"] or fallback_expense_id,
                "party_id": current["vendor_id"],
                "description": f"Vendor Bill {current['bill_number']} — irrecoverable tax",
                "debit": item["nonrecoverable"],
                "credit": Decimal("0"),
            })
    entry_lines.append({
        "ledger_account_id": ap_account_id,
        "party_id": current["vendor_id"],
        "description": f"Vendor Bill {current['bill_number']} — payable",
        "debit": Decimal("0"),
        "credit": Decimal(str(current["total"])),
    })

    _assert_balanced(entry_lines, context=f"Posting vendor bill {current['bill_number']}")

    entry_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="journal_entries", prefix="JE-"
    )
    entry_id = (await session.execute(text("""
        INSERT INTO amoeba.journal_entries (
            business_id, journal_id, entry_number, entry_date, status,
            description, currency, source_type, source_id, posted_at, posted_by_user_id
        ) VALUES (
            :bid, :journal_id, :entry_number, :entry_date, 'posted',
            :description, :currency, 'vendor_bill', :bill_id, now(), :user_id
        ) RETURNING id
    """), {
        "bid": business_id,
        "journal_id": journal_id,
        "entry_number": entry_number,
        "entry_date": entry_date,
        "description": f"Vendor Bill {current['bill_number']}",
        "currency": current["currency"],
        "bill_id": bill_id,
        "user_id": principal.profile_id,
    })).scalar_one()

    line_ids = await _insert_journal_lines(
        session, business_id=business_id, entry_id=entry_id, entry_lines=entry_lines
    )

    # One tax transaction per taxed line, carrying the rate that produced it so
    # a later edit to `tax_rates` cannot restate a posted period.
    for item in taxed:
        await tax_service.record_tax_transaction(
            session,
            business_id=business_id,
            tax_period_id=period["id"],
            source_type="vendor_bill",
            source_id=bill_id,
            journal_entry_id=entry_id,
            journal_line_id=line_ids[0] if line_ids else None,
            config=item["config"],
            taxable_amount=item["taxable"],
            tax_amount=item["tax_amount"],
            recoverable_amount=item["recoverable"],
            currency=current["currency"],
            transaction_date=entry_date,
            reporting_metadata={
                "rate": str(item["rate"]),
                "tax_rate_id": str(item["rate_id"]),
                "vendor_bill_line_id": str(item["line_id"]),
            },
        )

    await tax_periods.clear_review_items(
        session,
        business_id=business_id,
        source_type="vendor_bill",
        source_id=bill_id,
        resolution="Posted successfully.",
        principal=principal,
    )

    await session.execute(text("""
        UPDATE amoeba.vendor_bills
        SET status = 'posted', journal_entry_id = :entry_id,
            version = version + 1, updated_at = now()
        WHERE business_id = :bid AND id = :bill_id AND version = :expected_version
    """), {
        "bid": business_id,
        "bill_id": bill_id,
        "entry_id": entry_id,
        "expected_version": payload.expected_version,
    })

    detail = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="vendor_bill.posted",
        resource_type="vendor_bill",
        resource_id=bill_id,
        before_state=before.model_dump(mode="json"),
        after_state=detail.model_dump(mode="json"),
        request_id=request_id,
    )
    return detail


async def record_bill_payment(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    bill_id: UUID,
    payload: VendorBillPayment,
    principal: Principal,
    request_id: str,
) -> VendorBillDetail:
    business_id = access.business.id
    current = await _locked_bill(session, business_id=business_id, bill_id=bill_id)
    if current["status"] not in _PAYABLE:
        raise _error("vendor-bill-not-payable", "Vendor bill cannot receive payment", "Only posted bills can receive payment recording.")
    if current["version"] != payload.expected_version:
        raise _version_conflict()

    # Guard: reject overpayment
    amount_due = Decimal(str(current["amount_due"]))
    if payload.amount > amount_due:
        raise _error(
            "overpayment",
            "Payment exceeds amount due",
            f"Amount due is {amount_due}. Cannot record a payment of {payload.amount}.",
            422,
        )

    before = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)

    ap_account_id = await _get_ap_account(session, business_id=business_id)

    # Resolve the funding account: the named bank's ledger account, as invoice
    # payments do. Without one, the first cash-type account — `asset_cash`
    # covers both bank and cash-on-hand in this taxonomy; `asset_bank` and
    # `asset_liquidity` were queried here but exist neither in the schema nor
    # in any imported data.
    if payload.bank_account_id is not None:
        cash_account_id = (await session.execute(text("""
            SELECT ledger_account_id FROM amoeba.bank_accounts
            WHERE business_id = :bid AND id = :bank_account_id AND archived_at IS NULL
        """), {"bid": business_id, "bank_account_id": payload.bank_account_id})).scalar_one_or_none()
        if cash_account_id is None:
            raise _error(
                "bank-account-not-found",
                "Bank account not found",
                "That bank account does not exist, is archived, or has no ledger account mapped.",
                422,
            )
    else:
        cash_account_id = (await session.execute(text("""
            SELECT id FROM amoeba.ledger_accounts
            WHERE business_id = :bid
              AND account_type = ANY(:account_types)
              AND active = true AND archived_at IS NULL
            ORDER BY array_position(CAST(:account_types AS text[]), account_type), account_code
            LIMIT 1
        """), {
            "bid": business_id,
            "account_types": account_type_values(CASH_AND_BANK_TYPES),
        })).scalar_one_or_none()
    if cash_account_id is None:
        raise _error(
            "no-cash-account",
            "No cash or bank account",
            f"Configure an {LedgerAccountType.ASSET_CASH} ledger account to record bill payments.",
            422,
        )

    # Resolve payment journal (prefer cash/bank, fall back to purchase)
    payment_journal_id = (await session.execute(text("""
        SELECT id FROM amoeba.accounting_journals
        WHERE business_id = :bid AND journal_type IN ('cash', 'bank')
          AND archived_at IS NULL
        ORDER BY journal_code LIMIT 1
    """), {"bid": business_id})).scalar_one_or_none()
    if payment_journal_id is None:
        payment_journal_id = await _get_purchase_journal(session, business_id=business_id)

    # DR Accounts Payable (clears the liability) / CR Cash.
    entry_lines: list[dict[str, Any]] = [
        {
            "ledger_account_id": ap_account_id,
            "party_id": current["vendor_id"],
            "description": f"AP cleared — Bill {current['bill_number']}",
            "debit": payload.amount,
            "credit": Decimal("0"),
        },
        {
            "ledger_account_id": cash_account_id,
            "party_id": current["vendor_id"],
            "description": f"Payment disbursed — Bill {current['bill_number']}",
            "debit": Decimal("0"),
            "credit": payload.amount,
        },
    ]
    _assert_balanced(entry_lines, context=f"Payment for vendor bill {current['bill_number']}")

    entry_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="journal_entries", prefix="JE-"
    )
    entry_id = (await session.execute(text("""
        INSERT INTO amoeba.journal_entries (
            business_id, journal_id, entry_number, entry_date, status,
            description, currency, source_type, source_id, posted_at, posted_by_user_id
        ) VALUES (
            :bid, :journal_id, :entry_number, :entry_date, 'posted',
            :description, :currency, 'vendor_bill_payment', :bill_id, now(), :user_id
        ) RETURNING id
    """), {
        "bid": business_id,
        "journal_id": payment_journal_id,
        "entry_number": entry_number,
        "entry_date": payload.payment_date,
        "description": f"Payment for Bill {current['bill_number']} — {payload.reference or payload.payment_method}",
        "currency": current["currency"],
        "bill_id": bill_id,
        "user_id": principal.profile_id,
    })).scalar_one()

    await _insert_journal_lines(
        session, business_id=business_id, entry_id=entry_id, entry_lines=entry_lines
    )

    new_paid = Decimal(str(current["amount_paid"])) + payload.amount
    new_due = max(Decimal("0"), Decimal(str(current["total"])) - new_paid)
    new_status = "paid" if new_due == 0 else "partial"

    await session.execute(text("""
        UPDATE amoeba.vendor_bills
        SET amount_paid = :amount_paid,
            amount_due = :amount_due,
            status = :new_status,
            version = version + 1,
            updated_at = now()
        WHERE business_id = :bid AND id = :bill_id AND version = :expected_version
    """), {
        "bid": business_id,
        "bill_id": bill_id,
        "expected_version": payload.expected_version,
        "amount_paid": new_paid,
        "amount_due": new_due,
        "new_status": new_status,
    })

    # Record payment in sub-ledger table
    await session.execute(text("""
        INSERT INTO amoeba.vendor_bill_payments
            (business_id, vendor_bill_id, journal_entry_id, amount, payment_date,
             payment_method, reference, bank_account_id)
        VALUES (:bid, :bill_id, :entry_id, :amount, :payment_date,
                :payment_method, :reference, :bank_account_id)
    """), {
        "bid": business_id,
        "bill_id": bill_id,
        "entry_id": entry_id,
        "amount": payload.amount,
        "payment_date": payload.payment_date,
        "payment_method": payload.payment_method,
        "reference": payload.reference,
        "bank_account_id": payload.bank_account_id,
    })

    detail = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="vendor_bill.payment_recorded",
        resource_type="vendor_bill",
        resource_id=bill_id,
        before_state=before.model_dump(mode="json"),
        after_state=detail.model_dump(mode="json"),
        request_id=request_id,
    )
    return detail


async def reverse_bill_payment(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    bill_id: UUID,
    payload: VendorBillPaymentReversal,
    principal: Principal,
    request_id: str,
) -> VendorBillDetail:
    """Undo one payment by posting its mirror image, and reopen the bill.

    A posted entry cannot be edited and a paid bill cannot be voided, so before
    this a payment recorded against the wrong bank, date or amount was simply
    permanent. The reversal swaps every debit and credit of the payment's own
    entry — whatever accounts it actually touched — so it undoes exactly what
    was posted, not what a fresh lookup would post today. It is dated
    `reversal_date` or today, never the payment date, so it cannot reach back
    into a closed period. The payment row stays; a reversal row marks it.
    """
    business_id = access.business.id
    current = await _locked_bill(session, business_id=business_id, bill_id=bill_id)
    if current["version"] != payload.expected_version:
        raise _version_conflict()

    payment = (await session.execute(text("""
        SELECT vbp.id, vbp.amount, vbp.journal_entry_id, je.journal_id,
               EXISTS (
                   SELECT 1 FROM amoeba.vendor_bill_payment_reversals r
                   WHERE r.business_id = vbp.business_id AND r.vendor_bill_payment_id = vbp.id
               ) AS reversed
        FROM amoeba.vendor_bill_payments vbp
        LEFT JOIN amoeba.journal_entries je
          ON je.business_id = vbp.business_id AND je.id = vbp.journal_entry_id
        WHERE vbp.business_id = :bid AND vbp.vendor_bill_id = :bill_id AND vbp.id = :payment_id
    """), {"bid": business_id, "bill_id": bill_id, "payment_id": payload.payment_id})).mappings().one_or_none()
    if payment is None:
        raise _error("payment-not-found", "Payment not found", "This bill has no payment with that id.", 404)
    if payment["reversed"]:
        raise _error("payment-already-reversed", "Payment already reversed", "That payment has already been reversed.")
    if payment["journal_entry_id"] is None:
        raise _error(
            "payment-has-no-entry",
            "Payment has no journal entry",
            "This payment was recorded without a journal entry, so there is nothing to reverse.",
            422,
        )

    before = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)

    original_lines = (await session.execute(text("""
        SELECT ledger_account_id, party_id, description, debit, credit
        FROM amoeba.journal_lines
        WHERE business_id = :bid AND journal_entry_id = :entry_id
        ORDER BY line_number
    """), {"bid": business_id, "entry_id": payment["journal_entry_id"]})).mappings().all()
    entry_lines: list[dict[str, Any]] = [
        {
            "ledger_account_id": line["ledger_account_id"],
            "party_id": line["party_id"],
            "description": f"Payment reversed — {line['description'] or 'Bill ' + current['bill_number']}",
            "debit": Decimal(str(line["credit"])),
            "credit": Decimal(str(line["debit"])),
        }
        for line in original_lines
    ]
    _assert_balanced(entry_lines, context=f"Reversal of a payment on vendor bill {current['bill_number']}")

    reversal_date = payload.reversal_date or date.today()
    entry_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="journal_entries", prefix="JE-"
    )
    entry_id = (await session.execute(text("""
        INSERT INTO amoeba.journal_entries (
            business_id, journal_id, entry_number, entry_date, status,
            description, currency, source_type, source_id, posted_at, posted_by_user_id
        ) VALUES (
            :bid, :journal_id, :entry_number, :entry_date, 'posted',
            :description, :currency, 'vendor_bill_payment_reversal', :bill_id, now(), :user_id
        ) RETURNING id
    """), {
        "bid": business_id,
        "journal_id": payment["journal_id"] or await _get_purchase_journal(session, business_id=business_id),
        "entry_number": entry_number,
        "entry_date": reversal_date,
        "description": f"Payment reversed for Bill {current['bill_number']} — {payload.reason}",
        "currency": current["currency"],
        "bill_id": bill_id,
        "user_id": principal.profile_id,
    })).scalar_one()
    await _insert_journal_lines(
        session, business_id=business_id, entry_id=entry_id, entry_lines=entry_lines
    )

    await session.execute(text("""
        INSERT INTO amoeba.vendor_bill_payment_reversals (
            business_id, vendor_bill_payment_id, journal_entry_id, reversal_date,
            reason, reversed_by_user_id
        ) VALUES (:bid, :payment_id, :entry_id, :reversal_date, :reason, :user_id)
    """), {
        "bid": business_id,
        "payment_id": payment["id"],
        "entry_id": entry_id,
        "reversal_date": reversal_date,
        "reason": payload.reason,
        "user_id": principal.profile_id,
    })

    amount = Decimal(str(payment["amount"]))
    new_paid = max(Decimal("0"), Decimal(str(current["amount_paid"])) - amount)
    new_due = Decimal(str(current["total"])) - new_paid
    new_status = "posted" if new_paid == 0 else "partial"
    await session.execute(text("""
        UPDATE amoeba.vendor_bills
        SET amount_paid = :amount_paid,
            amount_due = :amount_due,
            status = :new_status,
            version = version + 1,
            updated_at = now()
        WHERE business_id = :bid AND id = :bill_id AND version = :expected_version
    """), {
        "bid": business_id,
        "bill_id": bill_id,
        "expected_version": payload.expected_version,
        "amount_paid": new_paid,
        "amount_due": new_due,
        "new_status": new_status,
    })

    detail = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="vendor_bill.payment_reversed",
        resource_type="vendor_bill",
        resource_id=bill_id,
        before_state=before.model_dump(mode="json"),
        after_state=detail.model_dump(mode="json"),
        request_id=request_id,
    )
    return detail


async def void_bill(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    bill_id: UUID,
    payload: VendorBillReversal,
    principal: Principal,
    request_id: str,
) -> VendorBillDetail:
    business_id = access.business.id
    current = await _locked_bill(session, business_id=business_id, bill_id=bill_id)
    if current["status"] not in _VOIDABLE:
        raise _error("vendor-bill-not-voidable", "Vendor bill cannot be voided", "Only draft or posted bills can be voided.")
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    if Decimal(str(current["amount_paid"])) > 0:
        raise _error(
            "vendor-bill-has-payments",
            "Vendor bill has payments",
            "Cannot void a bill once payments have been recorded.",
        )
    before = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)

    # For posted bills, post the reversal before voiding. Shared with
    # `reset_to_draft` — both neutralise a posting the same way.
    if current["status"] == "posted" and current.get("journal_entry_id"):
        await _post_reversing_entry(
            session,
            business_id=business_id,
            bill=current,
            principal=principal,
            reason="void",
            reversal_date=payload.reversal_date,
        )

    # Void keeps the bill on the books. Archiving it here made it 404 on
    # detail and vanish from the list, which is the opposite of what void
    # means in an audit context.
    await session.execute(text("""
        UPDATE amoeba.vendor_bills
        SET status = 'void',
            version = version + 1, updated_at = now()
        WHERE business_id = :bid AND id = :bill_id AND version = :expected_version
    """), {
        "bid": business_id,
        "bill_id": bill_id,
        "expected_version": payload.expected_version,
    })

    detail = await _build_detail(session, business_id=business_id, bill_id=bill_id, can_write=True)

    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="vendor_bill.voided",
        resource_type="vendor_bill",
        resource_id=bill_id,
        before_state=before.model_dump(mode="json"),
        after_state=detail.model_dump(mode="json"),
        request_id=request_id,
    )
    return detail
