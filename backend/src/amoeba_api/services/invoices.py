"""Transactional tenant-scoped invoice operations."""

import logging
from datetime import date
from decimal import Decimal
import json
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.commerce import DraftLineInput, ResolvedTaxPolicy
from amoeba_api.schemas.invoices import (
    InvoiceCreate,
    InvoiceDetail,
    InvoiceLine,
    InvoiceLineInput,
    InvoicePatch,
    InvoicePaymentRecord,
    InvoiceSummary,
    InvoiceTransition,
)
from amoeba_api.core.config import get_settings
from amoeba_api.services.accounting_types import (
    LedgerAccountType,
    account_type_values,
)
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.calculations import calculate_lines
from amoeba_api.services.document_numbers import allocate_document_number
from amoeba_api.services.gmail_sender import send_invoice_email
from amoeba_api.services.ledger import assert_balanced, insert_journal_lines
from amoeba_api.services import tax as tax_service
from amoeba_api.services import tax_periods


logger = logging.getLogger(__name__)


def _error(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


def _not_found() -> ApplicationError:
    return _error("invoice-not-found", "Invoice not found", "The requested invoice is not available.", 404)


def _version_conflict() -> ApplicationError:
    return _error("invoice-version-conflict", "Invoice version conflict", "The invoice was changed by another request. Refresh and try again.")


def _validate_invoice_payment_amount(*, amount_due: Decimal, amount: Decimal) -> None:
    if amount > amount_due:
        raise _error(
            "overpayment",
            "Payment exceeds amount due",
            f"Amount due is {amount_due}. Cannot record a payment of {amount}.",
            422,
        )


def _require_invoice_cash_account(cash_account_id: UUID | None) -> UUID:
    if cash_account_id is None:
        raise _error(
            "no-cash-account",
            "No cash or bank account",
            f"Configure an {LedgerAccountType.ASSET_CASH} ledger account to record invoice payments.",
            422,
        )
    return cash_account_id


def _require_invoice_tax_account(*, tax_total: Decimal, tax_account_id: UUID | None) -> UUID | None:
    if tax_total > 0 and tax_account_id is None:
        raise _error(
            "no-tax-account",
            "No tax payable account",
            "Configure a liability_current tax payable ledger account to post invoices with tax.",
            422,
        )
    return tax_account_id


_POSTABLE = {"draft"}
_SENDABLE = {"draft", "posted"}
_PAYABLE = {"posted"}
_VOIDABLE = {"draft", "posted"}


#: Cash-like accounts an invoice payment may be posted against, most specific
#: first. Sourced from LedgerAccountType so it cannot drift from the schema's
#: real vocabulary the way the P&L's phantom 'cost_of_revenue' did.
INVOICE_CASH_TYPES = (
    LedgerAccountType.ASSET_CASH,
    LedgerAccountType.ASSET_CURRENT,
)


async def _get_ar_account(session: AsyncSession, *, business_id: UUID) -> UUID:
    row = (await session.execute(text("""
        SELECT id FROM amoeba.ledger_accounts
        WHERE business_id = :business_id AND account_type = :account_type
          AND active = true AND archived_at IS NULL
        ORDER BY account_code LIMIT 1
    """), {"business_id": business_id, "account_type": LedgerAccountType.ASSET_RECEIVABLE})).scalar_one_or_none()
    if row is None:
        raise _error("no-ar-account", "No Accounts Receivable account", "Configure an asset_receivable ledger account to post invoices.", 422)
    return row


async def _get_revenue_account(session: AsyncSession, *, business_id: UUID) -> UUID:
    row = (await session.execute(text("""
        SELECT la.id FROM amoeba.ledger_accounts la
        JOIN amoeba.accounting_journals j
          ON j.default_credit_account_id = la.id AND j.business_id = la.business_id
        WHERE la.business_id = :business_id AND j.journal_type = 'sale'
          AND la.active = true AND la.archived_at IS NULL
        LIMIT 1
    """), {"business_id": business_id})).scalar_one_or_none()
    if row is None:
        row = (await session.execute(text("""
            SELECT id FROM amoeba.ledger_accounts
            WHERE business_id = :business_id AND account_type = :account_type
              AND active = true AND archived_at IS NULL
            ORDER BY account_code LIMIT 1
        """), {"business_id": business_id, "account_type": LedgerAccountType.INCOME})).scalar_one_or_none()
    if row is None:
        raise _error("no-revenue-account", "No revenue account", "Configure an income ledger account to post invoices.", 422)
    return row


async def _get_sale_journal(session: AsyncSession, *, business_id: UUID) -> UUID:
    row = (await session.execute(text("""
        SELECT id FROM amoeba.accounting_journals
        WHERE business_id = :business_id AND journal_type = 'sale'
          AND archived_at IS NULL
        ORDER BY journal_code LIMIT 1
    """), {"business_id": business_id})).scalar_one_or_none()
    if row is None:
        row = (await session.execute(text("""
            SELECT id FROM amoeba.accounting_journals
            WHERE business_id = :business_id AND archived_at IS NULL
            ORDER BY journal_code LIMIT 1
        """), {"business_id": business_id})).scalar_one_or_none()
    if row is None:
        raise _error("no-journal", "No accounting journal", "Configure at least one accounting journal to post invoices.", 422)
    return row


async def _build_detail(session: AsyncSession, *, business_id: UUID, invoice_id: UUID, can_write: bool) -> InvoiceDetail:
    row = (await session.execute(text("""
        SELECT i.*,
               p.display_name AS customer_name,
               pc.value AS customer_email,
               o.order_number
        FROM amoeba.invoices i
        LEFT JOIN amoeba.parties p ON p.id = i.customer_id AND p.business_id = i.business_id AND p.archived_at IS NULL
        LEFT JOIN amoeba.party_contacts pc ON pc.party_id = i.customer_id AND pc.business_id = i.business_id
          AND pc.contact_type = 'email' AND pc.is_primary AND pc.archived_at IS NULL
        LEFT JOIN amoeba.orders o ON o.id = i.order_id AND o.business_id = i.business_id
        WHERE i.business_id = :business_id AND i.id = :invoice_id AND i.archived_at IS NULL
    """), {"business_id": business_id, "invoice_id": invoice_id})).mappings().one_or_none()
    if row is None:
        raise _not_found()
    lines = [InvoiceLine.model_validate(dict(r)) for r in (await session.execute(text("""
        SELECT id, line_number, product_id, description, quantity, unit_price, subtotal, tax_amount, total
        FROM amoeba.invoice_lines
        WHERE business_id = :business_id AND invoice_id = :invoice_id
        ORDER BY line_number, id
    """), {"business_id": business_id, "invoice_id": invoice_id})).mappings().all()]
    status = row["status"]
    return InvoiceDetail(
        id=row["id"], business_id=row["business_id"],
        invoice_number=row["invoice_number"],
        order_id=row.get("order_id"), order_number=row.get("order_number"),
        customer_id=row["customer_id"], customer_name=row.get("customer_name"),
        customer_email=row.get("customer_email"),
        status=status,
        issue_date=row.get("issue_date"), due_date=row.get("due_date"),
        sent_at=row.get("sent_at"), paid_at=row.get("paid_at"),
        currency=row["currency"],
        subtotal=row["subtotal"], tax_total=row["tax_total"],
        total=row["total"], amount_paid=row["amount_paid"], amount_due=row["amount_due"],
        customer_notes=row.get("customer_notes"),
        version=row["version"],
        can_post=can_write and status in _POSTABLE,
        can_send=can_write and status in _SENDABLE,
        can_record_payment=can_write and status in _PAYABLE,
        can_void=can_write and status in _VOIDABLE,
        lines=lines,
    )


async def get_invoice_detail(session: AsyncSession, *, business_id: UUID, invoice_id: UUID, can_write: bool = True) -> InvoiceDetail:
    return await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=can_write)


async def list_invoices_for_business(session: AsyncSession, *, business_id: UUID, business_name: str) -> list[InvoiceSummary]:
    rows = (await session.execute(text("""
        SELECT i.id, i.business_id, i.invoice_number, i.status,
               i.issue_date, i.due_date, i.currency, i.total, i.amount_paid, i.amount_due,
               p.display_name AS customer_name,
               o.order_number,
               COALESCE(i.issue_date::timestamptz, i.created_at) AS recency_at
        FROM amoeba.invoices i
        LEFT JOIN amoeba.parties p ON p.id = i.customer_id AND p.business_id = i.business_id AND p.archived_at IS NULL
        LEFT JOIN amoeba.orders o ON o.id = i.order_id AND o.business_id = i.business_id
        WHERE i.business_id = :business_id AND i.archived_at IS NULL
        ORDER BY COALESCE(i.issue_date::timestamptz, i.created_at) DESC, i.id
    """), {"business_id": business_id})).mappings().all()
    return [InvoiceSummary(**dict(r), business_name=business_name) for r in rows]


async def _validated_invoice_customer(
    session: AsyncSession, *, business_id: UUID, customer_id: UUID
) -> None:
    """The customer must be active in this tenant and hold the customer role.

    Same check the order path performs on its own customer, applied here
    because a standalone invoice has no order to have performed it already.
    The query is tenant-scoped, so another business's customer is simply
    absent rather than a cross-tenant reference the FK would later reject.
    """
    row = (await session.execute(text("""
        SELECT p.id FROM amoeba.parties AS p
        WHERE p.business_id = :business_id AND p.id = :customer_id
          AND p.status = 'active' AND p.archived_at IS NULL
          AND EXISTS (
              SELECT 1 FROM amoeba.party_roles AS role
              WHERE role.business_id = p.business_id AND role.party_id = p.id
                AND role.role_key = 'customer' AND role.active
          )
    """), {"business_id": business_id, "customer_id": customer_id})).scalar_one_or_none()
    if row is None:
        raise _error(
            "customer-not-found",
            "Customer not found",
            "The customer must be active and have the customer role.",
            422,
        )


async def _validate_invoice_products(
    session: AsyncSession, *, business_id: UUID, lines: list[InvoiceLineInput]
) -> None:
    product_ids = {line.product_id for line in lines if line.product_id is not None}
    if not product_ids:
        return
    found = set((await session.execute(text("""
        SELECT id FROM amoeba.products
        WHERE business_id = :business_id AND id = ANY(:product_ids)
          AND status = 'active' AND sales_enabled AND archived_at IS NULL
    """), {"business_id": business_id, "product_ids": list(product_ids)})).scalars().all())
    if found != product_ids:
        raise _error(
            "product-not-found",
            "Product not found",
            "Each catalog product must be active, sales-enabled, and belong to this business.",
            422,
        )


async def _invoice_tax_policies(
    session: AsyncSession, *, business_id: UUID, lines: list[InvoiceLineInput], on_date: date
) -> dict[UUID, ResolvedTaxPolicy]:
    """Resolve each line's tax code to the one rate in effect on `on_date`.

    Resolution goes through `tax_service`, so a standalone invoice is taxed by
    the same code lookup and effective-date rules as a posting — including the
    refusals for an archived code, no rate, overlapping rates and a
    tax-inclusive rate.

    A `TaxHold` becomes a 422 here rather than a review item. The review queue
    holds a document that already exists; this call has not created one yet, so
    there is nothing to hold and the caller is a person filling in a form who
    can pick another code. The order path answers the same way.
    """
    policies: dict[UUID, ResolvedTaxPolicy] = {}
    for tax_code_id in {line.tax_code_id for line in lines if line.tax_code_id is not None}:
        try:
            await tax_service.load_tax_code(
                session, business_id=business_id, tax_code_id=tax_code_id
            )
            rate, _rate_id = await tax_service.resolve_tax_rate(
                session, business_id=business_id, tax_code_id=tax_code_id, on_date=on_date
            )
        except tax_service.TaxHold as hold:
            raise _error(
                "tax-policy-unresolved", "Tax policy is unresolved", hold.detail, 422
            ) from hold
        policies[tax_code_id] = ResolvedTaxPolicy(
            rate=rate, price_included=False, applicability="applicable"
        )
    return policies


async def create_standalone_invoice(
    session: AsyncSession, *, access: BusinessAccess, payload: InvoiceCreate, principal: Principal, request_id: str
) -> InvoiceDetail:
    """Create a draft invoice from lines the caller supplied, with no order.

    The invoice is a draft and nothing is posted: no journal entry, no tax
    transaction, no period touched. `post_invoice` remains the only thing that
    writes to the ledger, and it treats this draft exactly as it treats one
    copied from an order.

    Money is calculated here and never taken from the client. `calculate_lines`
    is the same Decimal arithmetic the order path uses, so a line's subtotal,
    its tax at the resolved rate, and the document totals come out identical
    whichever screen created them.
    """
    business_id = access.business.id
    # `InvoiceCreate.exactly_one_source` has already established these three
    # are present; re-reading them as locals narrows the optionals rather than
    # asserting, which `python -O` would strip out of the deployed image.
    customer_id, currency, lines = payload.customer_id, payload.currency, payload.lines
    if customer_id is None or currency is None or lines is None:
        raise _error(
            "invalid-invoice-lines",
            "Invalid invoice",
            "A standalone invoice requires a customer, a currency and at least one line.",
            422,
        )

    issue_date = payload.issue_date or date.today()
    await _validated_invoice_customer(
        session, business_id=business_id, customer_id=customer_id
    )
    await _validate_invoice_products(session, business_id=business_id, lines=lines)
    policies = await _invoice_tax_policies(
        session, business_id=business_id, lines=lines, on_date=issue_date
    )
    try:
        calculated = calculate_lines(
            [
                DraftLineInput(
                    product_id=line.product_id,
                    description=line.description,
                    quantity=line.quantity,
                    unit_price=line.unit_price,
                    discount_amount=Decimal("0"),
                    tax_code_id=line.tax_code_id,
                )
                for line in lines
            ],
            policies,
            currency=currency,
        )
    except ValueError as error:
        raise _error("invalid-invoice-lines", "Invalid invoice lines", str(error), 422) from error

    number = await allocate_document_number(
        session, business_id=business_id, sequence_key="invoices", prefix="INV-"
    )
    invoice_id = (await session.execute(text("""
        INSERT INTO amoeba.invoices (
            business_id, invoice_number, customer_id, order_id, status,
            issue_date, due_date, currency, subtotal, tax_total, total,
            amount_paid, amount_due, customer_notes
        ) VALUES (
            :business_id, :invoice_number, :customer_id, NULL, 'draft',
            :issue_date, :due_date, :currency, :subtotal, :tax_total, :total,
            0, :total, :customer_notes
        ) RETURNING id
    """), {
        "business_id": business_id, "invoice_number": number,
        "customer_id": customer_id,
        "issue_date": issue_date, "due_date": payload.due_date,
        "currency": calculated.currency,
        "subtotal": calculated.subtotal, "tax_total": calculated.tax_total,
        "total": calculated.total,
        "customer_notes": payload.customer_notes,
    })).scalar_one()

    for num, line in enumerate(calculated.lines, start=1):
        await session.execute(text("""
            INSERT INTO amoeba.invoice_lines (
                business_id, invoice_id, line_number, order_line_id,
                product_id, description, quantity, unit_price,
                subtotal, tax_amount, total, tax_code_id
            ) VALUES (
                :business_id, :invoice_id, :line_number, NULL,
                :product_id, :description, :quantity, :unit_price,
                :subtotal, :tax_amount, :total, :tax_code_id
            )
        """), {
            "business_id": business_id, "invoice_id": invoice_id, "line_number": num,
            "product_id": line.product_id, "description": line.description,
            "quantity": line.quantity, "unit_price": line.unit_price,
            "subtotal": line.subtotal, "tax_amount": line.tax_amount,
            "total": line.total, "tax_code_id": line.tax_code_id,
        })

    detail = await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=True)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="invoice.created", resource_type="invoice", resource_id=invoice_id, before_state=None, after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def create_invoice(
    session: AsyncSession, *, access: BusinessAccess, payload: InvoiceCreate, principal: Principal, request_id: str
) -> InvoiceDetail:
    """Create an invoice from an order, or standalone from supplied lines."""
    if payload.order_id is not None:
        return await create_invoice_from_order(
            session, access=access, payload=payload, principal=principal, request_id=request_id
        )
    return await create_standalone_invoice(
        session, access=access, payload=payload, principal=principal, request_id=request_id
    )


async def create_invoice_from_order(
    session: AsyncSession, *, access: BusinessAccess, payload: InvoiceCreate, principal: Principal, request_id: str
) -> InvoiceDetail:
    business_id = access.business.id
    order_row = (await session.execute(text("""
        SELECT o.*, p.display_name AS customer_name
        FROM amoeba.orders o
        LEFT JOIN amoeba.parties p ON p.id = o.customer_id AND p.business_id = o.business_id
        WHERE o.business_id = :business_id AND o.id = :order_id AND o.archived_at IS NULL
        FOR SHARE OF o
    """), {"business_id": business_id, "order_id": payload.order_id})).mappings().one_or_none()
    if order_row is None:
        raise _error("order-not-found", "Order not found", "The order does not exist in this business.", 404)
    if order_row["status"] != "sale":
        raise _error("order-not-confirmed", "Order not confirmed", "Only confirmed sale orders can be invoiced.", 422)
    if order_row["customer_id"] is None:
        raise _error("order-no-customer", "Order has no customer", "The order must have a customer to create an invoice.", 422)

    order_lines = (await session.execute(text("""
        SELECT id, line_number, product_id, description, quantity, unit_price,
               discount_amount, subtotal, tax_amount, total, tax_code_id
        FROM amoeba.order_lines
        WHERE business_id = :business_id AND order_id = :order_id
          AND archived_at IS NULL
        ORDER BY line_number, id
    """), {"business_id": business_id, "order_id": payload.order_id})).mappings().all()

    number = await allocate_document_number(session, business_id=business_id, sequence_key="invoices", prefix="INV-")
    issue_date = payload.issue_date or date.today()

    invoice_id = (await session.execute(text("""
        INSERT INTO amoeba.invoices (
            business_id, invoice_number, customer_id, order_id, status,
            issue_date, due_date, currency, subtotal, tax_total, total,
            amount_paid, amount_due, customer_notes
        ) VALUES (
            :business_id, :invoice_number, :customer_id, :order_id, 'draft',
            :issue_date, :due_date, :currency, :subtotal, :tax_total, :total,
            0, :total, :customer_notes
        ) RETURNING id
    """), {
        "business_id": business_id, "invoice_number": number,
        "customer_id": order_row["customer_id"], "order_id": payload.order_id,
        "issue_date": issue_date, "due_date": payload.due_date,
        "currency": order_row["currency"],
        "subtotal": order_row["subtotal"], "tax_total": order_row["tax_total"], "total": order_row["total"],
        "customer_notes": payload.customer_notes,
    })).scalar_one()

    for num, line in enumerate(order_lines, start=1):
        await session.execute(text("""
            INSERT INTO amoeba.invoice_lines (
                business_id, invoice_id, line_number, order_line_id,
                product_id, description, quantity, unit_price,
                subtotal, tax_amount, total, tax_code_id
            ) VALUES (
                :business_id, :invoice_id, :line_number, :order_line_id,
                :product_id, :description, :quantity, :unit_price,
                :subtotal, :tax_amount, :total, :tax_code_id
            )
        """), {
            "business_id": business_id, "invoice_id": invoice_id, "line_number": num,
            "order_line_id": line["id"], "product_id": line["product_id"],
            "description": line["description"], "quantity": line["quantity"],
            "unit_price": line["unit_price"], "subtotal": line["subtotal"],
            "tax_amount": line["tax_amount"], "total": line["total"],
            "tax_code_id": line["tax_code_id"],
        })

    detail = await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=True)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="invoice.created", resource_type="invoice", resource_id=invoice_id, before_state=None, after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def _locked_invoice(session: AsyncSession, *, business_id: UUID, invoice_id: UUID) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT * FROM amoeba.invoices
        WHERE business_id = :business_id AND id = :invoice_id AND archived_at IS NULL
        FOR UPDATE
    """), {"business_id": business_id, "invoice_id": invoice_id})).mappings().one_or_none()
    if row is None:
        raise _not_found()
    return dict(row)


async def update_invoice(session: AsyncSession, *, access: BusinessAccess, invoice_id: UUID, payload: InvoicePatch, principal: Principal, request_id: str) -> InvoiceDetail:
    business_id = access.business.id
    current = await _locked_invoice(session, business_id=business_id, invoice_id=invoice_id)
    if current["status"] != "draft":
        raise _error("invoice-not-draft", "Invoice is not a draft", "Only draft invoices can be edited.", 409)
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    before = await get_invoice_detail(session, business_id=business_id, invoice_id=invoice_id)
    await session.execute(text("""
        UPDATE amoeba.invoices
        SET issue_date = COALESCE(:issue_date, issue_date),
            due_date = :due_date,
            customer_notes = :customer_notes,
            version = version + 1,
            updated_at = now()
        WHERE business_id = :business_id AND id = :invoice_id AND version = :expected_version
    """), {
        "business_id": business_id, "invoice_id": invoice_id,
        "expected_version": payload.expected_version,
        "issue_date": payload.issue_date,
        "due_date": payload.due_date,
        "customer_notes": payload.customer_notes,
    })
    detail = await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=True)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="invoice.updated", resource_type="invoice", resource_id=invoice_id, before_state=before.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def _taxed_invoice_lines(
    session: AsyncSession, *, business_id: UUID, invoice_id: UUID
) -> list[dict[str, Any]]:
    """Invoice lines carrying tax, with their tax code where they have one."""
    rows = (await session.execute(text("""
        SELECT id, subtotal, tax_amount, tax_code_id
        FROM amoeba.invoice_lines
        WHERE business_id = :business_id AND invoice_id = :invoice_id
          AND tax_amount <> 0
        ORDER BY line_number, id
    """), {"business_id": business_id, "invoice_id": invoice_id})).mappings().all()
    return [dict(row) for row in rows]


async def _legacy_tax_account(session: AsyncSession, *, business_id: UUID) -> UUID | None:
    """The pre-tax-code lookup, kept only for lines with no tax code.

    Imported invoices carry tax with no `tax_code_id`. Routing those by account
    name is wrong in principle but it is what they were posted under, and
    making them unpostable would be worse than keeping the fallback.
    """
    return (await session.execute(text("""
        SELECT id FROM amoeba.ledger_accounts
        WHERE business_id = :business_id
          AND (account_type = :tax_account_type OR name ILIKE '%tax payable%')
          AND name ILIKE '%tax%' AND active = true AND archived_at IS NULL
        ORDER BY account_code LIMIT 1
    """), {
        "business_id": business_id,
        "tax_account_type": LedgerAccountType.LIABILITY_CURRENT,
    })).scalar_one_or_none()


async def post_invoice(session: AsyncSession, *, access: BusinessAccess, invoice_id: UUID, payload: InvoiceTransition, principal: Principal, request_id: str) -> InvoiceDetail:
    """Finalize a draft invoice: create journal entry and lock it."""
    business_id = access.business.id
    current = await _locked_invoice(session, business_id=business_id, invoice_id=invoice_id)
    if current["status"] not in _POSTABLE:
        raise _error("invoice-not-postable", "Invoice cannot be posted", "Only draft invoices can be posted.")
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    before = await get_invoice_detail(session, business_id=business_id, invoice_id=invoice_id)

    ar_account_id = await _get_ar_account(session, business_id=business_id)
    revenue_account_id = await _get_revenue_account(session, business_id=business_id)
    journal_id = await _get_sale_journal(session, business_id=business_id)

    # DR Accounts Receivable for the total / CR Revenue for the subtotal, plus
    # CR Tax Payable when the invoice carries tax. The entry is assembled in
    # full and balance-checked before a single row is written — the AP side has
    # done this since its own remediation, and this side never did.
    #
    # The tax credit is built per line below rather than from the invoice's
    # `tax_total`, so each line's own tax code decides where its tax posts.
    entry_lines: list[dict[str, Any]] = [
        {
            "ledger_account_id": ar_account_id,
            "party_id": current["customer_id"],
            "description": f"Invoice {current['invoice_number']} — receivable",
            "debit": Decimal(str(current["total"])),
            "credit": Decimal("0"),
        },
        {
            "ledger_account_id": revenue_account_id,
            "party_id": None,
            "description": f"Invoice {current['invoice_number']} — revenue",
            "debit": Decimal("0"),
            "credit": Decimal(str(current["subtotal"])),
        },
    ]
    # Tax credits route to the account the line's own tax code names. One
    # journal line per distinct code keeps the compact entry shape invoices
    # already post; the per-line detail lives in the tax transactions below.
    taxed_lines = await _taxed_invoice_lines(
        session, business_id=business_id, invoice_id=invoice_id
    )
    by_account: dict[UUID, Decimal] = {}
    recordable: list[dict[str, Any]] = []
    held: tax_service.TaxHold | None = None

    for line in taxed_lines:
        line_tax = Decimal(str(line["tax_amount"]))
        if line["tax_code_id"] is None:
            # Imported data: no code to route by, so fall back to the old
            # name lookup and record no tax transaction — there is no code to
            # attribute it to.
            account_id = await _legacy_tax_account(session, business_id=business_id)
            _require_invoice_tax_account(tax_total=line_tax, tax_account_id=account_id)
        else:
            try:
                config = await tax_service.load_tax_code(
                    session, business_id=business_id, tax_code_id=line["tax_code_id"]
                )
                account_id = tax_service.output_tax_routing(config)
            except tax_service.TaxHold as hold:
                held = hold
                break
            recordable.append({
                "config": config,
                "taxable": Decimal(str(line["subtotal"])),
                "tax_amount": line_tax,
            })
        by_account[account_id] = by_account.get(account_id, Decimal("0")) + line_tax

    if held is not None:
        await tax_periods.record_review_item(
            session,
            business_id=business_id,
            source_type="invoice",
            source_id=invoice_id,
            hold=held,
        )
        return await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=True)

    for account_id, amount in by_account.items():
        entry_lines.append({
            "ledger_account_id": account_id,
            "party_id": None,
            "description": f"Invoice {current['invoice_number']} — tax",
            "debit": Decimal("0"),
            "credit": amount,
        })

    assert_balanced(entry_lines, context=f"Posting invoice {current['invoice_number']}")

    entry_number = await allocate_document_number(session, business_id=business_id, sequence_key="journal_entries", prefix="JE-")
    entry_id = (await session.execute(text("""
        INSERT INTO amoeba.journal_entries (
            business_id, journal_id, entry_number, entry_date, status,
            description, currency, source_type, source_id, posted_at, posted_by_user_id
        ) VALUES (
            :business_id, :journal_id, :entry_number, CURRENT_DATE, 'posted',
            :description, :currency, 'invoice', :invoice_id, now(), :user_id
        ) RETURNING id
    """), {
        "business_id": business_id, "journal_id": journal_id,
        "entry_number": entry_number,
        "description": f"Invoice {current['invoice_number']}",
        "currency": current["currency"],
        "invoice_id": invoice_id,
        "user_id": principal.profile_id,
    })).scalar_one()

    line_ids = await insert_journal_lines(
        session, business_id=business_id, entry_id=entry_id, entry_lines=entry_lines
    )

    # The tax point is the invoice's own date, not the entry date.
    if recordable:
        tax_point = current.get("issue_date") or date.today()
        period = await tax_periods.resolve_or_create_period(
            session, business_id=business_id, on_date=tax_point
        )
        for item in recordable:
            await tax_service.record_tax_transaction(
                session,
                business_id=business_id,
                tax_period_id=period["id"],
                source_type="invoice",
                source_id=invoice_id,
                journal_entry_id=entry_id,
                journal_line_id=line_ids[0] if line_ids else None,
                config=item["config"],
                taxable_amount=item["taxable"],
                tax_amount=item["tax_amount"],
                # Output tax is collected on the state's behalf, never
                # reclaimed, so nothing here is recoverable.
                recoverable_amount=Decimal("0"),
                currency=current["currency"],
                transaction_date=tax_point,
            )

    await session.execute(text("""
        UPDATE amoeba.invoices
        SET status = 'posted', journal_entry_id = :entry_id, version = version + 1, updated_at = now()
        WHERE business_id = :business_id AND id = :invoice_id AND version = :expected_version
    """), {
        "business_id": business_id, "invoice_id": invoice_id,
        "entry_id": entry_id, "expected_version": payload.expected_version,
    })

    detail = await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=True)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="invoice.posted", resource_type="invoice", resource_id=invoice_id, before_state=before.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def send_invoice(session: AsyncSession, *, access: BusinessAccess, invoice_id: UUID, payload: InvoiceTransition, principal: Principal, request_id: str) -> InvoiceDetail:
    """Mark invoice as sent to customer (sets sent_at, does not change status)."""
    business_id = access.business.id
    current = await _locked_invoice(session, business_id=business_id, invoice_id=invoice_id)
    if current["status"] not in _SENDABLE:
        raise _error("invoice-not-sendable", "Invoice cannot be sent", "Only draft or posted invoices can be marked as sent.")
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    before = await get_invoice_detail(session, business_id=business_id, invoice_id=invoice_id)

    # Best-effort Gmail send — a mail failure must not roll back the state
    # transition, but it must not be invisible either. The bare `except:
    # pass` that used to sit here reported a successful send for mail that
    # never left the building.
    delivery_error: str | None = None
    if before.customer_email:
        try:
            await send_invoice_email(
                session,
                get_settings(),
                business_id=business_id,
                invoice_number=before.invoice_number,
                customer_email=before.customer_email,
                customer_name=before.customer_name,
                amount_due=str(before.amount_due),
                currency=before.currency,
                due_date=before.due_date,
            )
        except Exception as exc:
            delivery_error = f"{type(exc).__name__}: {exc}"
            logger.exception(
                "Invoice %s was marked sent but the email failed",
                before.invoice_number,
            )

    await session.execute(text("""
        UPDATE amoeba.invoices
        SET sent_at = now(), version = version + 1, updated_at = now()
        WHERE business_id = :business_id AND id = :invoice_id AND version = :expected_version
    """), {"business_id": business_id, "invoice_id": invoice_id, "expected_version": payload.expected_version})
    detail = await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=True)
    sent_state = detail.model_dump(mode="json")
    if delivery_error is not None:
        # The transition stands, but the audit trail records that the customer
        # was never actually reached.
        sent_state["delivery_error"] = delivery_error
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="invoice.sent", resource_type="invoice", resource_id=invoice_id, before_state=before.model_dump(mode="json"), after_state=sent_state, request_id=request_id)
    return detail


async def record_invoice_payment(session: AsyncSession, *, access: BusinessAccess, invoice_id: UUID, payload: InvoicePaymentRecord, principal: Principal, request_id: str) -> InvoiceDetail:
    """Record payment, create payment journal entry, mark invoice paid."""
    business_id = access.business.id
    current = await _locked_invoice(session, business_id=business_id, invoice_id=invoice_id)
    if current["status"] not in _PAYABLE:
        raise _error("invoice-not-payable", "Invoice cannot receive payment", "Only posted invoices can receive payment recording.")
    if current["version"] != payload.expected_version:
        raise _version_conflict()

    # The overpayment guard was written and unit-tested, then called from
    # `send_invoice` instead of here, so it never actually guarded a payment.
    _validate_invoice_payment_amount(
        amount_due=Decimal(str(current["amount_due"])),
        amount=payload.amount,
    )

    before = await get_invoice_detail(session, business_id=business_id, invoice_id=invoice_id)

    ar_account_id = await _get_ar_account(session, business_id=business_id)

    # Resolve cash/bank account
    if payload.bank_account_id is not None:
        cash_account_id = (await session.execute(text("""
            SELECT ledger_account_id FROM amoeba.bank_accounts
            WHERE business_id = :business_id AND id = :bank_account_id AND archived_at IS NULL
        """), {"business_id": business_id, "bank_account_id": payload.bank_account_id})).scalar_one_or_none()
        if cash_account_id is None:
            raise _error("bank-account-not-found", "Bank account not found", "The specified bank account does not exist.", 422)
    else:
        cash_account_id = (await session.execute(text("""
            SELECT id FROM amoeba.ledger_accounts
            WHERE business_id = :business_id
              AND account_type = ANY(:cash_account_types)
              AND active = true AND archived_at IS NULL
            ORDER BY array_position(CAST(:cash_account_types AS text[]), account_type), account_code
            LIMIT 1
        """), {"business_id": business_id, "cash_account_types": account_type_values(INVOICE_CASH_TYPES)})).scalar_one_or_none()
        cash_account_id = _require_invoice_cash_account(cash_account_id)

    cash_journal_id = (await session.execute(text("""
        SELECT id FROM amoeba.accounting_journals
        WHERE business_id = :business_id AND journal_type IN ('cash','bank')
          AND archived_at IS NULL
        ORDER BY journal_code LIMIT 1
    """), {"business_id": business_id})).scalar_one_or_none()
    if cash_journal_id is None:
        cash_journal_id = await _get_sale_journal(session, business_id=business_id)

    # DR Cash/Bank / CR Accounts Receivable.
    entry_lines: list[dict[str, Any]] = [
        {
            "ledger_account_id": cash_account_id,
            "party_id": current["customer_id"],
            "description": f"Payment received — Invoice {current['invoice_number']}",
            "debit": payload.amount,
            "credit": Decimal("0"),
        },
        {
            "ledger_account_id": ar_account_id,
            "party_id": current["customer_id"],
            "description": f"AR cleared — Invoice {current['invoice_number']}",
            "debit": Decimal("0"),
            "credit": payload.amount,
        },
    ]
    assert_balanced(entry_lines, context=f"Payment for invoice {current['invoice_number']}")

    entry_number = await allocate_document_number(session, business_id=business_id, sequence_key="journal_entries", prefix="JE-")
    entry_id = (await session.execute(text("""
        INSERT INTO amoeba.journal_entries (
            business_id, journal_id, entry_number, entry_date, status,
            description, currency, source_type, source_id, posted_at, posted_by_user_id
        ) VALUES (
            :business_id, :journal_id, :entry_number, :entry_date, 'posted',
            :description, :currency, 'payment', :invoice_id, now(), :user_id
        ) RETURNING id
    """), {
        "business_id": business_id, "journal_id": cash_journal_id,
        "entry_number": entry_number, "entry_date": payload.payment_date,
        "description": f"Payment for Invoice {current['invoice_number']} — {payload.reference or payload.payment_method or 'manual'}",
        "currency": current["currency"], "invoice_id": invoice_id,
        "user_id": principal.profile_id,
    })).scalar_one()

    await insert_journal_lines(
        session, business_id=business_id, entry_id=entry_id, entry_lines=entry_lines
    )

    new_paid = Decimal(str(current["amount_paid"])) + payload.amount
    new_due = max(Decimal("0"), Decimal(str(current["total"])) - new_paid)
    new_status = "paid" if new_due == 0 else "posted"

    payment_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="payments", prefix="PAY-"
    )
    payment_id = (await session.execute(text("""
        INSERT INTO amoeba.payments (
            business_id, payment_number, party_id, direction, status,
            payment_date, currency, amount, journal_entry_id, source_metadata
        ) VALUES (
            :business_id, :payment_number, :customer_id, 'inbound', 'posted',
            :payment_date, :currency, :amount, :entry_id, CAST(:source_metadata AS jsonb)
        ) RETURNING id
    """), {
        "business_id": business_id,
        "payment_number": payment_number,
        "customer_id": current["customer_id"],
        "payment_date": payload.payment_date,
        "currency": current["currency"],
        "amount": payload.amount,
        "entry_id": entry_id,
        "source_metadata": json.dumps({
            "source": "invoice_payment",
            "payment_method": payload.payment_method,
            "reference": payload.reference,
        }),
    })).scalar_one()
    await session.execute(text("""
        INSERT INTO amoeba.payment_allocations (
            business_id, payment_id, invoice_id, amount
        ) VALUES (:business_id, :payment_id, :invoice_id, :amount)
    """), {
        "business_id": business_id,
        "payment_id": payment_id,
        "invoice_id": invoice_id,
        "amount": payload.amount,
    })

    await session.execute(text("""
        UPDATE amoeba.invoices
        SET amount_paid = :amount_paid, amount_due = :amount_due,
            status = :new_status,
            paid_at = CASE WHEN :new_status = 'paid' THEN now() ELSE paid_at END,
            version = version + 1, updated_at = now()
        WHERE business_id = :business_id AND id = :invoice_id AND version = :expected_version
    """), {
        "business_id": business_id, "invoice_id": invoice_id,
        "expected_version": payload.expected_version,
        "amount_paid": new_paid, "amount_due": new_due, "new_status": new_status,
    })

    detail = await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=True)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="invoice.payment_recorded", resource_type="invoice", resource_id=invoice_id, before_state=before.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail


async def _post_reversing_entry(
    session: AsyncSession,
    *,
    business_id: UUID,
    invoice: dict[str, Any],
    principal: Principal,
) -> UUID:
    """Post a reversal of the invoice's journal entry.

    A posted entry is never edited — `amoeba.protect_posted_journal_entry`
    rejects that at the database level and the append-only ledger forbids it in
    principle — so the only correct way to undo one is to post its mirror
    image. `void_bill` has worked this way since the AP remediation;
    `void_invoice` set `status = 'cancelled'` and left the revenue and the
    receivable standing on the books.

    The reversal is dated today, never the original `issue_date`, so voiding an
    old invoice cannot reach back into a closed period.
    """
    invoice_id = invoice["id"]
    ar_account_id = await _get_ar_account(session, business_id=business_id)
    revenue_account_id = await _get_revenue_account(session, business_id=business_id)
    journal_id = await _get_sale_journal(session, business_id=business_id)

    # CR Accounts Receivable / DR Revenue — the exact mirror of the posting.
    tax_total = Decimal(str(invoice["tax_total"] or 0))
    entry_lines: list[dict[str, Any]] = [
        {
            "ledger_account_id": ar_account_id,
            "party_id": invoice["customer_id"],
            "description": f"Void — Invoice {invoice['invoice_number']} — receivable reversed",
            "debit": Decimal("0"),
            "credit": Decimal(str(invoice["total"])),
        },
        {
            "ledger_account_id": revenue_account_id,
            "party_id": None,
            "description": f"Void — Invoice {invoice['invoice_number']} — revenue reversed",
            "debit": Decimal(str(invoice["subtotal"])),
            "credit": Decimal("0"),
        },
    ]
    # Mirror the tax exactly as posted. Where tax transactions exist they are
    # the record of what was posted; a fresh lookup could pick up a tax code
    # edited since and reverse a different figure.
    posted_tax = (await session.execute(text("""
        SELECT tt.id, tt.tax_code_id, tt.taxable_amount, tt.tax_amount,
               tt.tax_period_id, tt.direction, tc.output_tax_account_id
        FROM amoeba.tax_transactions tt
        JOIN amoeba.tax_codes tc
          ON tc.id = tt.tax_code_id AND tc.business_id = tt.business_id
        WHERE tt.business_id = :business_id AND tt.source_type = 'invoice'
          AND tt.source_id = :invoice_id
    """), {"business_id": business_id, "invoice_id": invoice_id})).mappings().all()

    if posted_tax:
        for row in posted_tax:
            entry_lines.append({
                "ledger_account_id": row["output_tax_account_id"],
                "party_id": None,
                "description": f"Void — Invoice {invoice['invoice_number']} — tax reversed",
                "debit": Decimal(str(row["tax_amount"])),
                "credit": Decimal("0"),
            })
    elif tax_total > 0:
        # Legacy invoice: tax with no code, posted under the name lookup.
        tax_account_id = await _legacy_tax_account(session, business_id=business_id)
        _require_invoice_tax_account(tax_total=tax_total, tax_account_id=tax_account_id)
        entry_lines.append({
            "ledger_account_id": tax_account_id,
            "party_id": None,
            "description": f"Void — Invoice {invoice['invoice_number']} — tax reversed",
            "debit": tax_total,
            "credit": Decimal("0"),
        })

    assert_balanced(entry_lines, context=f"Reversal of invoice {invoice['invoice_number']}")

    entry_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="journal_entries", prefix="JE-"
    )
    entry_id = (await session.execute(text("""
        INSERT INTO amoeba.journal_entries (
            business_id, journal_id, entry_number, entry_date, status,
            description, currency, source_type, source_id,
            reversal_of_entry_id, posted_at, posted_by_user_id
        ) VALUES (
            :business_id, :journal_id, :entry_number, CURRENT_DATE, 'posted',
            :description, :currency, 'invoice_void', :invoice_id,
            :reversal_of_entry_id, now(), :user_id
        ) RETURNING id
    """), {
        "business_id": business_id,
        "journal_id": journal_id,
        "entry_number": entry_number,
        "description": f"Void — Invoice {invoice['invoice_number']}",
        "currency": invoice["currency"],
        "invoice_id": invoice_id,
        "reversal_of_entry_id": invoice.get("journal_entry_id"),
        "user_id": principal.profile_id,
    })).scalar_one()

    await insert_journal_lines(
        session, business_id=business_id, entry_id=entry_id, entry_lines=entry_lines
    )

    for row in posted_tax:
        await session.execute(text("""
            INSERT INTO amoeba.tax_transactions (
                business_id, tax_period_id, source_type, source_id,
                journal_entry_id, tax_code_id, direction,
                taxable_amount, tax_amount, recoverable_amount,
                currency, transaction_date, reporting_metadata
            ) VALUES (
                :business_id, :period_id, 'invoice_void', :invoice_id,
                :entry_id, :tax_code_id, :direction,
                -CAST(:taxable AS numeric), -CAST(:tax AS numeric), 0,
                :currency, CURRENT_DATE, CAST(:metadata AS jsonb)
            )
        """), {
            "business_id": business_id,
            "period_id": row["tax_period_id"],
            "invoice_id": invoice_id,
            "entry_id": entry_id,
            "tax_code_id": row["tax_code_id"],
            "direction": row["direction"],
            "taxable": row["taxable_amount"],
            "tax": row["tax_amount"],
            "currency": invoice["currency"],
            "metadata": json.dumps({"reverses_tax_transaction_id": str(row["id"])}),
        })

    return entry_id


async def void_invoice(session: AsyncSession, *, access: BusinessAccess, invoice_id: UUID, payload: InvoiceTransition, principal: Principal, request_id: str) -> InvoiceDetail:
    business_id = access.business.id
    current = await _locked_invoice(session, business_id=business_id, invoice_id=invoice_id)
    if current["status"] not in _VOIDABLE:
        raise _error("invoice-not-voidable", "Invoice cannot be voided", "Only draft or posted invoices can be voided.")
    if current["version"] != payload.expected_version:
        raise _version_conflict()
    # A part-paid invoice keeps status `posted`, which made it voidable and
    # left a recorded payment pointing at a cancelled invoice. `void_bill`
    # refuses the same situation.
    if Decimal(str(current["amount_paid"] or 0)) > 0:
        raise _error(
            "invoice-has-payments",
            "Invoice has payments",
            "Cannot void an invoice once payments have been recorded.",
        )
    before = await get_invoice_detail(session, business_id=business_id, invoice_id=invoice_id)

    # For posted invoices, reverse the posting before voiding.
    if current["status"] == "posted" and current.get("journal_entry_id"):
        await _post_reversing_entry(
            session,
            business_id=business_id,
            invoice=current,
            principal=principal,
        )

    await session.execute(text("""
        UPDATE amoeba.invoices
        SET status = 'cancelled', version = version + 1, updated_at = now()
        WHERE business_id = :business_id AND id = :invoice_id AND version = :expected_version
    """), {"business_id": business_id, "invoice_id": invoice_id, "expected_version": payload.expected_version})
    detail = await _build_detail(session, business_id=business_id, invoice_id=invoice_id, can_write=True)
    await append_audit_event(session, business_id=business_id, principal=principal, action_key="invoice.voided", resource_type="invoice", resource_id=invoice_id, before_state=before.model_dump(mode="json"), after_state=detail.model_dump(mode="json"), request_id=request_id)
    return detail
