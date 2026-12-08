"""Request and response models for sales orders and quote lifecycle."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from amoeba_api.schemas.commerce import DraftLineInput


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: UUID
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    notes: str | None = None
    quote_valid_until: date | None = None
    lines: list[DraftLineInput] = Field(min_length=1, max_length=500)


class OrderTransition(BaseModel):
    """Version-guarded status transition payload."""
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    reason: str | None = None


class OrderSendTransition(BaseModel):
    """Payload for sending a quote — optionally records quote_valid_until."""
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    quote_valid_until: date | None = None


class OrderPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    customer_id: UUID | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    notes: str | None = None
    lines: list[DraftLineInput] | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def requires_change(self) -> "OrderPatch":
        if self.model_fields_set == {"expected_version"}:
            raise ValueError("At least one editable field is required.")
        for field in ("customer_id", "currency", "lines"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null.")
        if "currency" in self.model_fields_set and "lines" not in self.model_fields_set:
            raise ValueError("Replacement lines are required when currency changes.")
        return self


class OrderArchive(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class OrderCustomer(BaseModel):
    id: UUID
    display_name: str


class OrderLine(BaseModel):
    id: UUID
    line_number: int
    product_id: UUID | None = None
    description: str
    quantity: Decimal
    unit_price: Decimal
    discount_amount: Decimal
    tax_code_id: UUID | None = None
    subtotal: Decimal
    tax_amount: Decimal
    total: Decimal


class OrderStatusHistory(BaseModel):
    id: UUID
    from_status: str | None = None
    to_status: str
    changed_at: datetime
    reason: str | None = None


class LinkedInvoice(BaseModel):
    id: UUID
    invoice_number: str
    status: str
    total: Decimal
    currency: str


class OrderSummary(BaseModel):
    id: UUID
    business_id: UUID
    business_name: str
    order_number: str
    customer_name: str | None = None
    status: str
    currency: str
    total: Decimal
    version: int
    is_imported: bool
    can_edit: bool
    order_date: datetime | None = None
    quote_valid_until: date | None = None
    recency_at: datetime = Field(exclude=True)


class OrderDetail(BaseModel):
    id: UUID
    business_id: UUID
    order_number: str
    customer: OrderCustomer | None = None
    status: str
    currency: str
    notes: str | None = None
    quote_valid_until: date | None = None
    sent_at: datetime | None = None
    confirmed_at: datetime | None = None
    cancelled_at: datetime | None = None
    subtotal: Decimal
    discount_total: Decimal
    tax_total: Decimal
    total: Decimal
    version: int
    is_imported: bool
    can_edit: bool
    can_submit_quote: bool = False
    can_send: bool = False
    can_confirm: bool = False
    can_cancel: bool = False
    lines: list[OrderLine]
    status_history: list[OrderStatusHistory]
    linked_invoices: list[LinkedInvoice]


class OrderAttachmentRead(BaseModel):
    id: UUID
    file_object_id: UUID
    relationship: str
    original_filename: str
    content_type: str
    size_bytes: int
    file_url: str
