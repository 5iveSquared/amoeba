from decimal import Decimal
from uuid import UUID

import pytest
from pydantic import ValidationError

from amoeba_api.schemas.commerce import DraftLineInput, ResolvedTaxPolicy
from amoeba_api.services.calculations import calculate_lines


TAX_ID = UUID("10000000-0000-0000-0000-000000000001")
PRODUCT_ID = UUID("20000000-0000-0000-0000-000000000002")
UNKNOWN_TAX_ID = UUID("30000000-0000-0000-0000-000000000003")
MAX_NUMERIC_20_6 = Decimal("99999999999999.999999")


def active_tax_policy(rate: str = "0.07") -> ResolvedTaxPolicy:
    return ResolvedTaxPolicy(
        rate=Decimal(rate),
        price_included=False,
        applicability="applicable",
    )


def test_calculate_lines_applies_discount_and_tax():
    """A missing discount deduction or tax-rate multiplication changes the total."""
    result = calculate_lines(
        [
            DraftLineInput(
                description="Service",
                quantity="2",
                unit_price="50",
                discount_amount="10",
                tax_code_id=TAX_ID,
            )
        ],
        {TAX_ID: active_tax_policy()},
        currency="USD",
    )

    assert result.subtotal == Decimal("90.000000")
    assert result.tax_total == Decimal("6.300000")
    assert result.total == Decimal("96.300000")


def test_calculate_lines_preserves_catalog_line_and_quantizes_totals():
    """Dropping a catalog ID or returning unquantized money breaks document persistence."""
    result = calculate_lines(
        [
            DraftLineInput(
                product_id=PRODUCT_ID,
                description="Catalog service",
                quantity="3",
                unit_price="19.9999999",
            ),
            DraftLineInput(description="Custom service", quantity="1", unit_price="0.1"),
        ],
        {},
        currency="USD",
    )

    assert result.lines[0].product_id == PRODUCT_ID
    assert result.lines[0].subtotal == Decimal("60.000000")
    assert result.lines[1].tax_amount == Decimal("0.000000")
    assert result.subtotal == Decimal("60.100000")
    assert result.tax_total == Decimal("0.000000")
    assert result.total == Decimal("60.100000")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("description", "   "),
        ("quantity", "0"),
        ("quantity", "-1"),
        ("unit_price", "-0.01"),
        ("discount_amount", "-0.01"),
        ("currency", "usd"),
        ("currency", "US"),
    ],
)
def test_draft_line_rejects_invalid_values(field, value):
    """Relaxing a line boundary allows malformed client values into financial writes."""
    line = {
        "description": "Service",
        "quantity": "1",
        "unit_price": "10",
        "discount_amount": "0",
        "currency": "USD",
    }
    line[field] = value

    with pytest.raises(ValidationError):
        DraftLineInput(**line)


def test_calculate_lines_rejects_discount_larger_than_gross():
    """Allowing an oversized discount creates a negative line subtotal."""
    with pytest.raises(ValueError, match="Discount amount cannot exceed the line gross amount"):
        calculate_lines(
            [
                DraftLineInput(
                    description="Service",
                    quantity="2",
                    unit_price="50",
                    discount_amount="100.01",
                )
            ],
            {},
            currency="USD",
        )


def test_calculate_lines_rejects_a_discount_above_gross_before_rounding():
    """Rounding first must not turn an oversized submitted discount into a valid one."""
    with pytest.raises(ValueError, match="Discount amount cannot exceed the line gross amount"):
        calculate_lines(
            [
                DraftLineInput(
                    description="Service",
                    quantity="1",
                    unit_price="1",
                    discount_amount="1.0000004",
                )
            ],
            {},
            currency="USD",
        )


def test_calculate_lines_quantizes_quantity_before_calculating():
    """A stored six-decimal quantity must agree with the amount the server calculated."""
    result = calculate_lines(
        [
            DraftLineInput(
                description="Service",
                quantity="1.0000004",
                unit_price="1.25",
            )
        ],
        {},
        currency="USD",
    )

    assert result.lines[0].quantity == Decimal("1.000000")
    assert result.subtotal == Decimal("1.250000")


def test_calculate_lines_rejects_a_quantity_that_rounds_to_zero():
    """A positive high-precision quantity must not persist as a zero quantity."""
    with pytest.raises(ValueError, match="Quantity must remain positive after quantization"):
        calculate_lines(
            [
                DraftLineInput(
                    description="Service",
                    quantity="0.0000004",
                    unit_price="1",
                )
            ],
            {},
            currency="USD",
        )


def test_calculate_lines_rejects_an_unknown_or_inactive_tax_code():
    """Using a tax ID outside the resolved tenant policy map must not omit tax."""
    with pytest.raises(ValueError, match="Tax code is unknown, inactive, or unresolved"):
        calculate_lines(
            [
                DraftLineInput(
                    description="Service",
                    quantity="1",
                    unit_price="50",
                    tax_code_id=UNKNOWN_TAX_ID,
                )
            ],
            {TAX_ID: active_tax_policy()},
            currency="USD",
        )


def test_calculate_lines_requires_an_authoritative_header_currency():
    """A document without its header currency could silently combine currencies."""
    with pytest.raises(TypeError, match="currency"):
        calculate_lines(
            [DraftLineInput(description="Service", quantity="1", unit_price="50")],
            {},
        )


def test_calculate_lines_applies_the_header_currency_to_an_omitted_line_currency():
    """A line without a currency must inherit the document currency, not USD."""
    result = calculate_lines(
        [DraftLineInput(description="Service", quantity="1", unit_price="50")],
        {},
        currency="EUR",
    )

    assert result.currency == "EUR"
    assert result.lines[0].currency == "EUR"


def test_calculate_lines_rejects_an_invalid_header_currency():
    """The authoritative document currency must use the same ISO format as a line."""
    with pytest.raises(ValueError, match="Document currency must match"):
        calculate_lines(
            [DraftLineInput(description="Service", quantity="1", unit_price="50")],
            {},
            currency="eur",
        )


def test_calculate_lines_rejects_mixed_or_mismatched_line_currencies():
    """A line in another currency must not contribute to a EUR document total."""
    with pytest.raises(ValueError, match="Line currency must match the document currency"):
        calculate_lines(
            [
                DraftLineInput(
                    description="EUR service",
                    quantity="1",
                    unit_price="50",
                    currency="EUR",
                ),
                DraftLineInput(
                    description="USD service",
                    quantity="1",
                    unit_price="50",
                    currency="USD",
                ),
            ],
            {},
            currency="EUR",
        )


def test_draft_line_forbids_client_calculated_fields():
    """Accepting client subtotal data would undermine server-owned financial totals."""
    with pytest.raises(ValidationError):
        DraftLineInput(
            description="Service",
            quantity="1",
            unit_price="50",
            subtotal="0",
        )


def test_calculated_document_serializes_quantized_decimals_as_strings():
    """API JSON must retain six-decimal canonical totals without float conversion."""
    result = calculate_lines(
        [DraftLineInput(description="Service", quantity="1", unit_price="50")],
        {},
        currency="EUR",
    )

    body = result.model_dump(mode="json")
    assert body["currency"] == "EUR"
    assert body["subtotal"] == "50.000000"
    assert body["discount_total"] == "0.000000"
    assert body["tax_total"] == "0.000000"
    assert body["total"] == "50.000000"
    assert body["lines"][0]["quantity"] == "1.000000"
    assert body["lines"][0]["unit_price"] == "50.000000"
    assert body["lines"][0]["discount_amount"] == "0.000000"
    assert body["lines"][0]["gross_amount"] == "50.000000"
    assert body["lines"][0]["subtotal"] == "50.000000"
    assert body["lines"][0]["tax_amount"] == "0.000000"
    assert body["lines"][0]["total"] == "50.000000"


@pytest.mark.parametrize(
    "applicability",
    ["inactive", "archived", "not_yet_effective", "expired", "unresolved_multiple"],
)
def test_calculate_lines_rejects_non_applicable_tax_policies(applicability):
    """Lifecycle or unresolved-rate policies must fail rather than tax ambiguously."""
    with pytest.raises(ValueError, match="Tax code is unknown, inactive, or unresolved"):
        calculate_lines(
            [
                DraftLineInput(
                    description="Service",
                    quantity="1",
                    unit_price="50",
                    tax_code_id=TAX_ID,
                )
            ],
            {
                TAX_ID: ResolvedTaxPolicy(
                    rate=Decimal("0.07"),
                    price_included=False,
                    applicability=applicability,
                )
            },
            currency="USD",
        )


def test_calculate_lines_rejects_price_inclusive_tax_policies():
    """Inclusive taxes need separate arithmetic and must not be treated as exclusive."""
    with pytest.raises(ValueError, match="Price-inclusive tax policies are not supported"):
        calculate_lines(
            [
                DraftLineInput(
                    description="Service",
                    quantity="1",
                    unit_price="107",
                    tax_code_id=TAX_ID,
                )
            ],
            {
                TAX_ID: ResolvedTaxPolicy(
                    rate=Decimal("0.07"),
                    price_included=True,
                    applicability="applicable",
                )
            },
            currency="USD",
        )


def test_calculate_lines_rejects_a_mutated_negative_tax_policy_rate():
    """A policy changed after Pydantic construction must not produce a negative tax."""
    policy = active_tax_policy()
    policy.rate = Decimal("-0.01")

    with pytest.raises(ValueError, match=r"Tax rate must be a finite numeric\(20,6\) value"):
        calculate_lines(
            [
                DraftLineInput(
                    description="Service",
                    quantity="1",
                    unit_price="50",
                    tax_code_id=TAX_ID,
                )
            ],
            {TAX_ID: policy},
            currency="USD",
        )


def test_calculate_lines_rejects_a_bare_tax_rate_mapping():
    """Bare rates cannot represent tax lifecycle or price-inclusion policy."""
    with pytest.raises(ValueError, match="Tax policy must be a resolved tax policy"):
        calculate_lines(
            [
                DraftLineInput(
                    description="Service",
                    quantity="1",
                    unit_price="50",
                    tax_code_id=TAX_ID,
                )
            ],
            {TAX_ID: Decimal("0.07")},
            currency="USD",
        )


def test_calculate_lines_allows_the_numeric_20_6_boundary_after_rounding():
    """A valid maximum persisted amount must not be rejected before normalization."""
    result = calculate_lines(
        [
            DraftLineInput(
                description="Boundary service",
                quantity="1",
                unit_price="99999999999999.9999994",
            )
        ],
        {},
        currency="USD",
    )

    assert result.total == MAX_NUMERIC_20_6


@pytest.mark.parametrize(
    ("line", "tax_policies"),
    [
        (
            DraftLineInput(
                description="Product overflow",
                quantity="2",
                unit_price=MAX_NUMERIC_20_6,
            ),
            {},
        ),
        (
            DraftLineInput(
                description="Rate overflow",
                quantity="1",
                unit_price=MAX_NUMERIC_20_6,
                tax_code_id=TAX_ID,
            ),
            {TAX_ID: active_tax_policy("2")},
        ),
    ],
)
def test_calculate_lines_rejects_derived_numeric_20_6_overflow(line, tax_policies):
    """Line products and rate-derived tax amounts must fit their persisted columns."""
    with pytest.raises(ValueError, match=r"exceeds numeric\(20,6\) range"):
        calculate_lines([line], tax_policies, currency="USD")


def test_calculate_lines_rejects_aggregate_numeric_20_6_overflow():
    """A document total must be range-checked after summing valid individual lines."""
    line = DraftLineInput(
        description="Boundary service",
        quantity="1",
        unit_price=MAX_NUMERIC_20_6,
    )
    with pytest.raises(ValueError, match=r"exceeds numeric\(20,6\) range"):
        calculate_lines([line, line], {}, currency="USD")


@pytest.mark.parametrize(
    ("line", "tax_policies"),
    [
        (
            DraftLineInput(description="Extreme", quantity="1E+1000", unit_price="1"),
            {},
        ),
        (
            DraftLineInput(
                description="Extreme rate",
                quantity="1",
                unit_price="1",
                tax_code_id=TAX_ID,
            ),
            {TAX_ID: active_tax_policy("1E+1000")},
        ),
    ],
)
def test_calculate_lines_converts_extreme_decimal_inputs_to_validation_errors(line, tax_policies):
    """Extreme exponents must become client validation failures, never Decimal 500s."""
    with pytest.raises(ValueError, match=r"must be a finite numeric\(20,6\) value"):
        calculate_lines([line], tax_policies, currency="USD")
