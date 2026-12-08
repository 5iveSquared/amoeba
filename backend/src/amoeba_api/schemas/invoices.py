"""Request and response models for invoices."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class InvoiceLineInput(BaseModel):
    """A client-supplied invoice line before server calculation.

    Deliberately narrower than `DraftLineInput`: `amoeba.invoice_lines` has no
    discount column, so a discount field here would accept a figure the row
    cannot hold. `subtotal`, `tax_amount` and `total` are server-owned and are
    not accepted from the client at all.
    """

    model_config = ConfigDict(extra="forbid")

    product_id: UUID | None = None
    description: str = Field(max_length=2_000)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    tax_code_id: UUID | None = None

    @field_validator("description")
    @classmethod
    def reject_blank_description(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Description cannot be blank.")
        return value


class InvoiceCreate(BaseModel):
    """Create an invoice either from a confirmed order, or standalone.

    Exactly one source: `order_id` copies the order's customer, currency and
    already-calculated lines; otherwise `customer_id`, `currency` and `lines`
    describe a standalone draft the server calculates itself. Mixing the two
    is rejected rather than silently preferring one — a caller that sent both
    an order and its own lines does not agree with the server about which
    figures the invoice carries.
    """

    model_config = ConfigDict(extra="forbid")

    order_id: UUID | None = None
    customer_id: UUID | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    issue_date: date | None = None
    due_date: date | None = None
    customer_notes: str | None = None
    lines: list[InvoiceLineInput] | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def exactly_one_source(self) -> "InvoiceCreate":
        if self.order_id is not None:
            for field in ("customer_id", "currency", "lines"):
                if getattr(self, field) is not None:
                    raise ValueError(
                        f"{field} cannot be sent with order_id — the order supplies it."
                    )
            return self
        missing = [
            field
            for field in ("customer_id", "currency", "lines")
            if getattr(self, field) is None
        ]
        if missing:
            raise ValueError(
                "Either order_id, or customer_id, currency and lines, are required. "
                f"Missing: {', '.join(missing)}."
            )
        return self

    @model_validator(mode="after")
    def due_date_not_before_issue_date(self) -> "InvoiceCreate":
        if (
            self.issue_date is not None
            and self.due_date is not None
            and self.due_date < self.issue_date
        ):
            raise ValueError("Due date cannot be before the issue date.")
        return self


class InvoicePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    issue_date: date | None = None
    due_date: date | None = None
    customer_notes: str | None = None


class InvoiceTransition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    reason: str | None = None


class InvoicePaymentRecord(BaseModel):
    """Record a payment against a posted invoice."""
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    amount: Decimal = Field(gt=0)
    payment_date: date
    payment_method: str | None = None
    reference: str | None = None
    bank_account_id: UUID | None = None


class InvoiceLine(BaseModel):
    id: UUID
    line_number: int
    product_id: UUID | None = None
    description: str
    quantity: Decimal
    unit_price: Decimal
    subtotal: Decimal
    tax_amount: Decimal
    total: Decimal


class InvoiceDetail(BaseModel):
    id: UUID
    business_id: UUID
    invoice_number: str
    order_id: UUID | None = None
    order_number: str | None = None
    customer_id: UUID
    customer_name: str | None = None
    customer_email: str | None = None
    status: str
    issue_date: date | None = None
    due_date: date | None = None
    sent_at: datetime | None = None
    paid_at: datetime | None = None
    currency: str
    subtotal: Decimal
    tax_total: Decimal
    total: Decimal
    amount_paid: Decimal
    amount_due: Decimal
    customer_notes: str | None = None
    version: int
    can_post: bool = False
    can_send: bool = False
    can_record_payment: bool = False
    can_void: bool = False
    lines: list[InvoiceLine]


class InvoiceSummary(BaseModel):
    id: UUID
    business_id: UUID
    business_name: str
    invoice_number: str
    order_number: str | None = None
    customer_name: str | None = None
    status: str
    issue_date: date | None = None
    due_date: date | None = None
    currency: str
    total: Decimal
    amount_paid: Decimal
    amount_due: Decimal
    recency_at: datetime = Field(exclude=True)
