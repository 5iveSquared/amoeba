"""Canonical ledger account-type vocabulary.

`amoeba.ledger_accounts.account_type` is a plain `text` column
(`supabase/migrations/0007_accounting_tax_core.sql:8`) with **no** CHECK
constraint and no enum, so the database does not define the vocabulary. The 18
values below follow Odoo 17's `account_account.account_type`, so books imported
from Odoo keep their account types unchanged.

Values that appeared in code or docs but do **not** exist in the schema or the
source data, and must not be reintroduced:

* ``cost_of_revenue``  — was used by the P&L query; COGS is ``expense_direct_cost``.
* ``asset_bank``       — was used by the bill-payment cash lookup; bank accounts
  are ``asset_cash`` in this taxonomy.
* ``asset_liquidity``  — same; a pre-Odoo-17 spelling that never landed here.

This module is the only place these strings are written. Import from here
rather than inlining literals.
"""

from __future__ import annotations

from enum import StrEnum


class LedgerAccountType(StrEnum):
    """Every `ledger_accounts.account_type` value Amoeba recognises."""

    ASSET_RECEIVABLE = "asset_receivable"
    ASSET_CASH = "asset_cash"
    ASSET_CURRENT = "asset_current"
    ASSET_PREPAYMENTS = "asset_prepayments"
    ASSET_FIXED = "asset_fixed"
    ASSET_NON_CURRENT = "asset_non_current"
    LIABILITY_PAYABLE = "liability_payable"
    LIABILITY_CREDIT_CARD = "liability_credit_card"
    LIABILITY_CURRENT = "liability_current"
    LIABILITY_NON_CURRENT = "liability_non_current"
    EQUITY = "equity"
    EQUITY_UNAFFECTED = "equity_unaffected"
    INCOME = "income"
    INCOME_OTHER = "income_other"
    EXPENSE = "expense"
    EXPENSE_DEPRECIATION = "expense_depreciation"
    EXPENSE_DIRECT_COST = "expense_direct_cost"
    OFF_BALANCE = "off_balance"


#: Revenue accounts — the income section of the profit & loss statement.
INCOME_TYPES: tuple[LedgerAccountType, ...] = (
    LedgerAccountType.INCOME,
    LedgerAccountType.INCOME_OTHER,
)

#: Cost accounts — the expense section of the profit & loss statement.
#: ``expense_direct_cost`` is COGS; it is *not* called ``cost_of_revenue``.
EXPENSE_TYPES: tuple[LedgerAccountType, ...] = (
    LedgerAccountType.EXPENSE,
    LedgerAccountType.EXPENSE_DIRECT_COST,
    LedgerAccountType.EXPENSE_DEPRECIATION,
)

#: Every account type that belongs on a profit & loss statement.
PROFIT_LOSS_TYPES: tuple[LedgerAccountType, ...] = INCOME_TYPES + EXPENSE_TYPES

#: Account types a vendor bill line may be coded to, most-preferred first.
EXPENSE_CODING_TYPES: tuple[LedgerAccountType, ...] = (
    LedgerAccountType.EXPENSE,
    LedgerAccountType.EXPENSE_DIRECT_COST,
)

#: Account types that can fund an outbound payment, most-preferred first.
#: Odoo's ``asset_cash`` covers both bank and cash-on-hand.
CASH_AND_BANK_TYPES: tuple[LedgerAccountType, ...] = (
    LedgerAccountType.ASSET_CASH,
)

#: The Accounts Payable control account type.
PAYABLE_TYPES: tuple[LedgerAccountType, ...] = (LedgerAccountType.LIABILITY_PAYABLE,)

#: The Accounts Receivable control account type.
RECEIVABLE_TYPES: tuple[LedgerAccountType, ...] = (LedgerAccountType.ASSET_RECEIVABLE,)


def account_type_values(types: tuple[LedgerAccountType, ...]) -> list[str]:
    """Render a type tuple as plain strings for a SQL ``= ANY(:param)`` bind."""
    return [str(account_type) for account_type in types]


def normal_balance_for(account_type: LedgerAccountType | str) -> str:
    """Derive `normal_balance` from an account type.

    Asset and expense families are debit-normal; everything else is
    credit-normal.
    """
    value = str(account_type)
    return "debit" if value.startswith(("asset", "expense")) else "credit"
