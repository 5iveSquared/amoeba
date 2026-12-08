"""Decimal-safe, server-owned calculations for commerce document lines."""

from collections.abc import Mapping, Sequence
from decimal import Decimal, DecimalException, ROUND_HALF_UP
import re
from uuid import UUID

from amoeba_api.schemas.commerce import (
    CalculatedDocument,
    CalculatedLine,
    DraftLineInput,
    ResolvedTaxPolicy,
)


MONEY_QUANTUM = Decimal("0.000001")
MAX_NUMERIC_20_6 = Decimal("99999999999999.999999")
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")


def _money(value: Decimal, *, label: str) -> Decimal:
    """Normalize a persisted financial value without leaking Decimal exceptions."""
    try:
        if not value.is_finite():
            raise ValueError
        normalized = value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
    except (AttributeError, DecimalException, ValueError) as error:
        raise ValueError(f"{label} must be a finite numeric(20,6) value.") from error

    if abs(normalized) > MAX_NUMERIC_20_6:
        raise ValueError(f"{label} exceeds numeric(20,6) range.")
    return normalized


def _document_currency(currency: str) -> str:
    if not isinstance(currency, str) or not CURRENCY_PATTERN.fullmatch(currency):
        raise ValueError("Document currency must match ^[A-Z]{3}$.")
    return currency


def _resolved_tax_rate(
    tax_code_id: UUID, tax_policies: Mapping[UUID, ResolvedTaxPolicy]
) -> Decimal:
    try:
        policy = tax_policies[tax_code_id]
    except KeyError as error:
        raise ValueError("Tax code is unknown, inactive, or unresolved.") from error

    if not isinstance(policy, ResolvedTaxPolicy):
        raise ValueError("Tax policy must be a resolved tax policy.")
    if policy.applicability != "applicable":
        raise ValueError("Tax code is unknown, inactive, or unresolved.")
    if policy.price_included:
        raise ValueError("Price-inclusive tax policies are not supported.")

    try:
        if (
            not policy.rate.is_finite()
            or policy.rate < 0
            or policy.rate > MAX_NUMERIC_20_6
        ):
            raise ValueError
    except (AttributeError, DecimalException, ValueError) as error:
        raise ValueError("Tax rate must be a finite numeric(20,6) value.") from error
    return policy.rate


def calculate_lines(
    lines: Sequence[DraftLineInput],
    tax_policies: Mapping[UUID, ResolvedTaxPolicy],
    *,
    currency: str,
) -> CalculatedDocument:
    """Calculate canonical, six-decimal line and document totals.

    ``currency`` is the required header currency. Lines may omit currency and
    inherit it, but an explicit line currency must match. ``tax_policies`` is
    resolved by the caller for one tenant and effective date; this function
    accepts only a single applicable, exclusive-price policy per tax code.
    """
    currency = _document_currency(currency)
    calculated_lines: list[CalculatedLine] = []
    subtotal = Decimal("0")
    discount_total = Decimal("0")
    tax_total = Decimal("0")

    for line in lines:
        if line.currency is not None and line.currency != currency:
            raise ValueError("Line currency must match the document currency.")

        quantity = _money(line.quantity, label="Quantity")
        if quantity <= 0:
            raise ValueError("Quantity must remain positive after quantization.")
        unit_price = _money(line.unit_price, label="Unit price")
        discount_amount = _money(line.discount_amount, label="Discount amount")

        if line.discount_amount > line.quantity * line.unit_price:
            raise ValueError("Discount amount cannot exceed the line gross amount.")

        gross_amount = _money(quantity * unit_price, label="Gross amount")
        if discount_amount > gross_amount:
            raise ValueError("Discount amount cannot exceed the line gross amount.")

        line_subtotal = _money(gross_amount - discount_amount, label="Line subtotal")
        tax_amount = _money(
            line_subtotal * _resolved_tax_rate(line.tax_code_id, tax_policies)
            if line.tax_code_id is not None
            else Decimal("0"),
            label="Tax amount",
        )
        line_total = _money(line_subtotal + tax_amount, label="Line total")

        calculated_lines.append(
            CalculatedLine(
                product_id=line.product_id,
                description=line.description,
                quantity=quantity,
                unit_price=unit_price,
                discount_amount=discount_amount,
                tax_code_id=line.tax_code_id,
                currency=currency,
                gross_amount=gross_amount,
                subtotal=line_subtotal,
                tax_amount=tax_amount,
                total=line_total,
            )
        )
        subtotal += line_subtotal
        discount_total += discount_amount
        tax_total += tax_amount

    subtotal = _money(subtotal, label="Document subtotal")
    discount_total = _money(discount_total, label="Document discount total")
    tax_total = _money(tax_total, label="Document tax total")
    return CalculatedDocument(
        currency=currency,
        lines=calculated_lines,
        subtotal=subtotal,
        discount_total=discount_total,
        tax_total=tax_total,
        total=_money(subtotal + tax_total, label="Document total"),
    )
