"""Arithmetic and routing contracts for tax computation.

These need no database. They pin down the three things that are easy to get
subtly wrong and expensive to discover later: rounding direction, the
recoverable/nonrecoverable split summing to the tax exactly, and where a
nonrecoverable amount is posted when the tax code does not name an account.
"""

from decimal import Decimal
from uuid import UUID

import pytest

from amoeba_api.services import tax


EXPENSE_ACCOUNT = UUID("60000000-0000-0000-0000-000000000002")
INPUT_ACCOUNT = UUID("60000000-0000-0000-0000-000000000021")
NONRECOVERABLE_ACCOUNT = UUID("60000000-0000-0000-0000-000000000022")


def _code(**overrides) -> tax.TaxCodeConfig:
    defaults = dict(
        id=UUID("90000000-0000-0000-0000-000000000001"),
        tax_code="VAT-20",
        direction="input",
        recoverability_percent=Decimal("100"),
        input_tax_account_id=INPUT_ACCOUNT,
        output_tax_account_id=None,
        nonrecoverable_tax_account_id=NONRECOVERABLE_ACCOUNT,
        jurisdiction="GB",
        reporting_category=None,
    )
    defaults.update(overrides)
    return tax.TaxCodeConfig(**defaults)


# ---------------------------------------------------------------------------
# Rounding
# ---------------------------------------------------------------------------


def test_tax_is_rounded_to_two_places() -> None:
    assert tax.compute_tax(Decimal("100.00"), Decimal("0.2")) == Decimal("20.00")


def test_rounding_is_half_up_not_bankers() -> None:
    """Python's default is ROUND_HALF_EVEN, which would give 0.02 here."""
    assert tax.compute_tax(Decimal("0.25"), Decimal("0.1")) == Decimal("0.03")


def test_a_zero_rate_produces_no_tax() -> None:
    assert tax.compute_tax(Decimal("100.00"), Decimal("0")) == Decimal("0.00")


# ---------------------------------------------------------------------------
# The recoverable split
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("percent", ["0", "33.33", "50", "66.67", "100"])
def test_the_split_always_sums_back_to_the_tax(percent: str) -> None:
    """The nonrecoverable share is the remainder, never a second rounding."""
    total = Decimal("19.99")
    recoverable, nonrecoverable = tax.split_recoverable(total, Decimal(percent))
    assert recoverable + nonrecoverable == total


def test_full_recoverability_leaves_nothing_behind() -> None:
    recoverable, nonrecoverable = tax.split_recoverable(Decimal("20.00"), Decimal("100"))
    assert recoverable == Decimal("20.00")
    assert nonrecoverable == Decimal("0.00")


def test_zero_recoverability_moves_the_whole_tax_to_cost() -> None:
    recoverable, nonrecoverable = tax.split_recoverable(Decimal("20.00"), Decimal("0"))
    assert recoverable == Decimal("0.00")
    assert nonrecoverable == Decimal("20.00")


def test_half_recoverability_splits_evenly() -> None:
    recoverable, nonrecoverable = tax.split_recoverable(Decimal("20.00"), Decimal("50"))
    assert recoverable == Decimal("10.00")
    assert nonrecoverable == Decimal("10.00")


def test_a_negative_tax_splits_the_same_way() -> None:
    """A reversal negates the tax; the split must follow it, not flip sign."""
    recoverable, nonrecoverable = tax.split_recoverable(Decimal("-20.00"), Decimal("50"))
    assert recoverable == Decimal("-10.00")
    assert nonrecoverable == Decimal("-10.00")
    assert recoverable + nonrecoverable == Decimal("-20.00")


# ---------------------------------------------------------------------------
# Account routing
# ---------------------------------------------------------------------------


def test_nonrecoverable_tax_uses_the_configured_account() -> None:
    _recoverable, nonrecoverable = tax.input_tax_routing(
        _code(), line_expense_account_id=EXPENSE_ACCOUNT
    )
    assert nonrecoverable == NONRECOVERABLE_ACCOUNT


def test_nonrecoverable_tax_falls_back_to_the_line_expense_account() -> None:
    """Unrecoverable tax is part of the cost of the thing bought."""
    _recoverable, nonrecoverable = tax.input_tax_routing(
        _code(nonrecoverable_tax_account_id=None),
        line_expense_account_id=EXPENSE_ACCOUNT,
    )
    assert nonrecoverable == EXPENSE_ACCOUNT


def test_recoverable_tax_uses_the_input_account() -> None:
    recoverable, _nonrecoverable = tax.input_tax_routing(
        _code(), line_expense_account_id=EXPENSE_ACCOUNT
    )
    assert recoverable == INPUT_ACCOUNT


def test_a_missing_input_account_is_a_hold_reason_not_a_crash() -> None:
    """Nothing rejects outright; the caller turns this into a review item."""
    with pytest.raises(tax.TaxConfigurationIncomplete) as raised:
        tax.input_tax_routing(
            _code(input_tax_account_id=None),
            line_expense_account_id=EXPENSE_ACCOUNT,
        )
    assert raised.value.reason_code == "no_tax_account"


# ---------------------------------------------------------------------------
# Period naming
# ---------------------------------------------------------------------------


def test_a_monthly_period_covers_its_whole_month() -> None:
    from datetime import date

    starts_on, ends_on, code = tax.monthly_period_bounds(date(2026, 2, 14))
    assert starts_on == date(2026, 2, 1)
    assert ends_on == date(2026, 2, 28)
    assert code == "2026-02"


def test_a_monthly_period_handles_a_leap_year() -> None:
    from datetime import date

    _starts_on, ends_on, _code = tax.monthly_period_bounds(date(2028, 2, 3))
    assert ends_on == date(2028, 2, 29)


def test_a_december_period_does_not_roll_into_the_next_year() -> None:
    from datetime import date

    starts_on, ends_on, code = tax.monthly_period_bounds(date(2026, 12, 9))
    assert starts_on == date(2026, 12, 1)
    assert ends_on == date(2026, 12, 31)
    assert code == "2026-12"


# ---------------------------------------------------------------------------
# US sales tax — the non-recoverable case
# ---------------------------------------------------------------------------
#
# VAT and US sales tax are not the same shape. Under VAT, tax paid on a
# purchase is reclaimable, so it belongs in an asset account until it is
# reclaimed. US sales tax paid on a purchase is generally NOT reclaimable: it
# is part of the cost of the thing bought, and the business never has an "input
# tax recoverable" account at all.
#
# The engine has to serve both, so a fully non-recoverable code must not demand
# an account that a US business has no reason to create.


def test_a_fully_nonrecoverable_code_needs_no_recoverable_account() -> None:
    """The normal US sales-tax case: nothing is reclaimable, so nothing is asked for."""
    recoverable_account, nonrecoverable_account = tax.input_tax_routing(
        _code(recoverability_percent=Decimal("0"), input_tax_account_id=None,
              nonrecoverable_tax_account_id=None),
        line_expense_account_id=EXPENSE_ACCOUNT,
    )
    assert recoverable_account is None, "nothing is reclaimable, so nothing posts there"
    assert nonrecoverable_account == EXPENSE_ACCOUNT, "the tax is part of the cost"


def test_a_partly_recoverable_code_still_needs_the_account() -> None:
    """If any of it is reclaimable, it has to have somewhere to go."""
    with pytest.raises(tax.TaxConfigurationIncomplete) as raised:
        tax.input_tax_routing(
            _code(recoverability_percent=Decimal("50"), input_tax_account_id=None),
            line_expense_account_id=EXPENSE_ACCOUNT,
        )
    assert raised.value.reason_code == "no_tax_account"


def test_us_sales_tax_puts_the_whole_charge_into_cost() -> None:
    tax_amount = tax.compute_tax(Decimal("100.00"), Decimal("0.08875"))
    recoverable, nonrecoverable = tax.split_recoverable(tax_amount, Decimal("0"))
    assert tax_amount == Decimal("8.88")
    assert recoverable == Decimal("0.00")
    assert nonrecoverable == Decimal("8.88")
