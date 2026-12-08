from decimal import Decimal

import pytest

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import invoices


def test_invoice_payment_rejects_amount_above_amount_due() -> None:
    with pytest.raises(ApplicationError) as raised:
        invoices._validate_invoice_payment_amount(
            amount_due=Decimal("100.00"), amount=Decimal("100.01")
        )

    assert raised.value.problem_type == "overpayment"


def test_invoice_payment_requires_a_cash_account() -> None:
    with pytest.raises(ApplicationError) as raised:
        invoices._require_invoice_cash_account(None)

    assert raised.value.problem_type == "no-cash-account"


def test_invoice_posting_requires_tax_account_when_tax_is_present() -> None:
    with pytest.raises(ApplicationError) as raised:
        invoices._require_invoice_tax_account(
            tax_total=Decimal("8.25"), tax_account_id=None
        )

    assert raised.value.problem_type == "no-tax-account"
