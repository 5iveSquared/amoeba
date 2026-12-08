"""Request and response models for vendor bills."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class VendorBillLineInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str
    quantity: Decimal = Field(default=Decimal("1"), gt=0)
    unit_price: Decimal
    expense_account_id: UUID | None = None
    #: The tax treatment for this line. The server resolves the rate in effect
    #: on the bill date and computes the tax itself, so no amount is accepted
    #: here — a client-supplied figure could contradict the code's own rate.
    tax_code_id: UUID | None = None


class VendorBillCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor_id: UUID
    bill_date: date | None = None
    due_date: date | None = None
    currency: str = "USD"
    vendor_reference: str | None = None
    #: `tax_total` is deliberately absent: it is derived from the lines. Both
    #: models forbid extra fields, so a client still sending it gets an
    #: explicit error rather than silent acceptance.
    lines: list[VendorBillLineInput] = Field(min_length=1)


class VendorBillPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    vendor_id: UUID | None = None
    bill_date: date | None = None
    due_date: date | None = None
    currency: str | None = None
    vendor_reference: str | None = None
    lines: list[VendorBillLineInput] | None = None


class VendorBillTransition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class VendorBillReversal(VendorBillTransition):
    """A transition that writes a reversing journal entry (void, reset)."""

    #: Ledger date for the reversal. Defaults to today so a reversal is never
    #: silently backdated into a closed period.
    reversal_date: date | None = None


class VendorBillPayment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    amount: Decimal = Field(gt=0)
    payment_date: date
    payment_method: str = "bank_transfer"
    reference: str | None = None
    #: The bank account the money left. Credits that account's ledger account;
    #: left out, the payment falls back to the first cash-type account, which
    #: is right only for a business with one.
    bank_account_id: UUID | None = None


class VendorBillPaymentReversal(BaseModel):
    """Undo one payment: post its mirror image and reopen what it paid."""

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    payment_id: UUID
    reason: str = Field(min_length=1, max_length=1000)
    #: Ledger date for the reversal. Defaults to today, like a void, so an
    #: old payment cannot be undone back into a closed period.
    reversal_date: date | None = None


class VendorBillPaymentSummary(BaseModel):
    id: UUID
    amount: Decimal
    payment_date: date
    payment_method: str
    reference: str | None = None
    bank_account_id: UUID | None = None
    #: The ledger account the payment credited — where the money is booked as
    #: having left, whichever bank was named.
    ledger_account_id: UUID | None = None
    ledger_account_name: str | None = None
    journal_entry_id: UUID | None = None
    reversed: bool = False
    reversed_on: date | None = None
    reversal_reason: str | None = None


class ReviewItemSummary(BaseModel):
    """An open hold explaining why a document has not posted."""

    id: UUID
    reason_code: str
    detail: str
    status: str


class VendorBillLineSummary(BaseModel):
    id: UUID
    line_number: int
    description: str
    quantity: Decimal
    unit_price: Decimal
    subtotal: Decimal
    expense_account_id: UUID | None = None
    tax_code_id: UUID | None = None
    tax_amount: Decimal = Decimal("0")


class VendorBillSummary(BaseModel):
    id: UUID
    bill_number: str
    vendor_id: UUID
    vendor_name: str | None = None
    status: str
    bill_date: date | None = None
    due_date: date | None = None
    currency: str
    total: Decimal
    amount_due: Decimal
    created_at: datetime


class VendorBillDetail(BaseModel):
    id: UUID
    business_id: UUID
    bill_number: str
    vendor_id: UUID
    vendor_name: str | None = None
    vendor_reference: str | None = None
    status: str
    bill_date: date | None = None
    due_date: date | None = None
    currency: str
    exchange_rate: Decimal | None = None
    subtotal: Decimal
    tax_total: Decimal
    total: Decimal
    amount_paid: Decimal
    amount_due: Decimal
    journal_entry_id: UUID | None = None
    version: int
    created_at: datetime
    can_post: bool = False
    can_void: bool = False
    can_pay: bool = False
    can_edit: bool = False
    can_reset_to_draft: bool = False
    inbox_sender_email: str | None = None
    lines: list[VendorBillLineSummary]
    #: Every payment recorded against the bill, reversed ones included.
    payments: list[VendorBillPaymentSummary] = Field(default_factory=list)
