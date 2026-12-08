"""Shared request and calculated response models for commerce documents."""

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DraftLineInput(BaseModel):
    """A client-supplied catalog or custom line before server calculation."""

    model_config = ConfigDict(extra="forbid")

    product_id: UUID | None = None
    description: str = Field(max_length=2_000)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0)
    tax_code_id: UUID | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")

    @field_validator("description")
    @classmethod
    def reject_blank_description(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Description cannot be blank.")
        return value


class CalculatedLine(DraftLineInput):
    """A draft line annotated with server-owned financial values."""

    currency: str = Field(pattern=r"^[A-Z]{3}$")
    gross_amount: Decimal
    subtotal: Decimal
    tax_amount: Decimal
    total: Decimal


class CalculatedDocument(BaseModel):
    """Canonical totals for the document and each of its active lines."""

    currency: str = Field(pattern=r"^[A-Z]{3}$")
    lines: list[CalculatedLine]
    subtotal: Decimal
    discount_total: Decimal
    tax_total: Decimal
    total: Decimal


class ResolvedTaxPolicy(BaseModel):
    """The single tax policy resolved for a line in its tenant and effective date."""

    model_config = ConfigDict(extra="forbid")

    rate: Decimal = Field(ge=0)
    price_included: bool
    applicability: Literal[
        "applicable",
        "inactive",
        "archived",
        "not_yet_effective",
        "expired",
        "unresolved_multiple",
    ]
