"""Correctness contracts for the trial balance and profit & loss reports.

The trial balance previously put `je.status = 'posted'` and
`je.entry_date <= :as_of` in a `LEFT JOIN ... ON` clause, where they only
nulled out the `journal_entries` columns and never removed the `journal_lines`
rows. Draft, cancelled and future-dated entries were all counted, so the trial
balance and the (inner-joined, correct) P&L disagreed. Each test below names
the defect it protects against.

Tests are in two groups. The first needs nothing but the source tree and always
runs. The second needs the local Postgres harness via `clean_database`, which
skips with a reason when the harness cannot be built.
"""

from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
import inspect
import re
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.api.v1.endpoints import accounting
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.main import create_app
from amoeba_api.services.accounting_types import (
    CASH_AND_BANK_TYPES,
    EXPENSE_TYPES,
    INCOME_TYPES,
    PROFIT_LOSS_TYPES,
    LedgerAccountType,
    account_type_values,
    normal_balance_for,
)
from amoeba_api.services import vendor_bills as vendor_bills_service


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
OTHER_BUSINESS_ID = UUID("20000000-0000-0000-0000-000000000002")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")

CASH_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000001")
REVENUE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000002")
EXPENSE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000003")
COGS_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000004")
IDLE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000005")
JOURNAL_ID = UUID("70000000-0000-0000-0000-000000000001")

PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="operator@uat.test",
    display_name="UAT Operator",
)


# ---------------------------------------------------------------------------
# Group 1 — vocabulary and query shape. No database required.
# ---------------------------------------------------------------------------

#: The `ledger_accounts.account_type` vocabulary, which follows Odoo 17's
#: `account_account.account_type`. The column has no CHECK constraint, so this
#: set *is* the schema.
SCHEMA_ACCOUNT_TYPES = frozenset({
    "asset_receivable",
    "asset_cash",
    "asset_current",
    "asset_non_current",
    "asset_prepayments",
    "asset_fixed",
    "liability_payable",
    "liability_credit_card",
    "liability_current",
    "liability_non_current",
    "equity",
    "equity_unaffected",
    "income",
    "income_other",
    "expense",
    "expense_depreciation",
    "expense_direct_cost",
    "off_balance",
})


def test_account_type_enum_matches_the_vocabulary_in_the_data() -> None:
    """One StrEnum is the source of truth, and it matches what is stored."""
    assert {str(value) for value in LedgerAccountType} == SCHEMA_ACCOUNT_TYPES


@pytest.mark.parametrize("phantom", ["cost_of_revenue", "asset_bank", "asset_liquidity"])
def test_invented_account_types_are_gone(phantom: str) -> None:
    """These three were queried in code but exist nowhere in the schema.

    `cost_of_revenue` made the P&L silently omit every COGS account, which is
    stored as `expense_direct_cost`.
    """
    assert phantom not in {str(value) for value in LedgerAccountType}
    for module in (accounting, vendor_bills_service):
        source = inspect.getsource(module)
        assert f"'{phantom}'" not in source, f"{module.__name__} still queries {phantom}"
        assert f'"{phantom}"' not in source, f"{module.__name__} still queries {phantom}"


def test_cogs_is_expense_direct_cost_and_lands_in_the_expense_section() -> None:
    assert LedgerAccountType.EXPENSE_DIRECT_COST in EXPENSE_TYPES
    assert LedgerAccountType.EXPENSE_DIRECT_COST in PROFIT_LOSS_TYPES
    assert LedgerAccountType.EXPENSE_DIRECT_COST not in INCOME_TYPES


def test_profit_loss_covers_exactly_the_income_and_expense_families() -> None:
    assert set(PROFIT_LOSS_TYPES) == set(INCOME_TYPES) | set(EXPENSE_TYPES)
    assert set(account_type_values(INCOME_TYPES)) == {"income", "income_other"}
    assert set(account_type_values(EXPENSE_TYPES)) == {
        "expense",
        "expense_direct_cost",
        "expense_depreciation",
    }


def test_cash_and_bank_types_exist_in_the_schema() -> None:
    assert set(account_type_values(CASH_AND_BANK_TYPES)) <= SCHEMA_ACCOUNT_TYPES


@pytest.mark.parametrize(
    ("account_type", "expected"),
    [
        (LedgerAccountType.ASSET_CASH, "debit"),
        (LedgerAccountType.EXPENSE_DIRECT_COST, "debit"),
        (LedgerAccountType.INCOME, "credit"),
        (LedgerAccountType.LIABILITY_PAYABLE, "credit"),
        (LedgerAccountType.EQUITY, "credit"),
    ],
)
def test_normal_balance_matches_the_importer_rule(account_type, expected: str) -> None:
    assert normal_balance_for(account_type) == expected


def test_trial_balance_does_not_left_join_journal_entries() -> None:
    """The original defect, asserted structurally.

    A `LEFT JOIN amoeba.journal_entries ... AND je.status = 'posted'` cannot
    exclude a `journal_lines` row; it only nulls the `je` columns. The posting
    filters must sit in a subquery that the aggregate is built from.
    """
    source = inspect.getsource(accounting.get_trial_balance)
    assert "LEFT JOIN amoeba.journal_entries" not in source
    assert re.search(
        r"JOIN\s+amoeba\.journal_entries\s+je", source
    ), "journal_entries must be inner-joined inside the aggregate subquery"
    assert "je.status = 'posted'" in source
    assert "je.entry_date <= :as_of" in source


def test_both_reports_filter_on_currency() -> None:
    """`currency` was accepted, echoed, and never used."""
    for handler in (accounting.get_trial_balance, accounting.get_profit_loss):
        assert "je.currency = :currency" in inspect.getsource(handler)


def test_trial_balance_reports_the_balancing_invariant() -> None:
    fields = accounting.TrialBalanceReport.model_fields
    assert "is_balanced" in fields
    assert "difference" in fields


def test_report_handlers_use_the_standard_tenant_dependency() -> None:
    """Hand-rolled authorize + establish_tenant_context is one typo from an
    RLS bypass; every handler must take the dependency instead."""
    for handler in (
        accounting.get_chart_of_accounts,
        accounting.get_trial_balance,
        accounting.get_profit_loss,
    ):
        source = inspect.getsource(handler)
        assert "get_tenant_business_access" in source
        assert "establish_tenant_context" not in source
        assert "authorize_business_access" not in source


# ---------------------------------------------------------------------------
# Group 2 — behaviour against a real ledger.
#
# `clean_database` comes from `tests/conftest.py`; it skips with a reason when
# the local PostgreSQL harness cannot be built, so an unavailable database is
# reported as "not run" rather than as a pass.
# ---------------------------------------------------------------------------


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed_reporting_fixture(connection) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.user_profiles (
                    id, auth_user_id, display_name, primary_email, status
                ) VALUES (%s, %s, 'UAT Operator', 'operator@uat.test', 'active')
                """,
                (PROFILE_ID, AUTH_USER_ID),
            )
            for business_id, name, slug in (
                (UAT_ID, "Amoeba UAT", "amoeba-uat"),
                (OTHER_BUSINESS_ID, "Other Business", "other-business"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.businesses (
                        id, legal_name, display_name, slug, status, base_currency
                    ) VALUES (%s, %s, %s, %s, 'active', 'USD')
                    """,
                    (business_id, name, name, slug),
                )
            cursor.execute(
                """
                INSERT INTO amoeba.business_memberships (
                    id, business_id, user_id, status, joined_at
                ) VALUES (%s, %s, %s, 'active', now())
                """,
                (uuid4(), UAT_ID, PROFILE_ID),
            )
            for account_id, code, name, account_type in (
                (CASH_ACCOUNT_ID, "1000", "Cash", LedgerAccountType.ASSET_CASH),
                (REVENUE_ACCOUNT_ID, "4000", "Product Sales", LedgerAccountType.INCOME),
                (EXPENSE_ACCOUNT_ID, "6000", "Rent", LedgerAccountType.EXPENSE),
                (COGS_ACCOUNT_ID, "5000", "Cost of Goods Sold", LedgerAccountType.EXPENSE_DIRECT_COST),
                (IDLE_ACCOUNT_ID, "1900", "Unused Suspense", LedgerAccountType.ASSET_CURRENT),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.ledger_accounts (
                        id, business_id, account_code, name, account_type, normal_balance
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        account_id,
                        UAT_ID,
                        code,
                        name,
                        str(account_type),
                        normal_balance_for(account_type),
                    ),
                )
            cursor.execute(
                """
                INSERT INTO amoeba.accounting_journals (
                    id, business_id, journal_code, name, journal_type
                ) VALUES (%s, %s, 'GEN', 'General', 'general')
                """,
                (JOURNAL_ID, UAT_ID),
            )


def _write_entry(
    connection,
    *,
    status: str,
    entry_date: str,
    debit_account: UUID,
    credit_account: UUID,
    amount: str,
    currency: str = "USD",
) -> UUID:
    """Insert a two-line journal entry directly, at the requested status."""
    entry_id = uuid4()
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.journal_entries (
                    id, business_id, journal_id, entry_number, entry_date,
                    status, currency
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (entry_id, UAT_ID, JOURNAL_ID, f"JE-{entry_id}", entry_date, status, currency),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.journal_lines (
                    business_id, journal_entry_id, line_number,
                    ledger_account_id, debit, credit
                ) VALUES
                    (%s, %s, 1, %s, %s, 0),
                    (%s, %s, 2, %s, 0, %s)
                """,
                (
                    UAT_ID, entry_id, debit_account, amount,
                    UAT_ID, entry_id, credit_account, amount,
                ),
            )
    return entry_id


@pytest.fixture()
def client(clean_database) -> Iterator[TestClient]:
    _seed_reporting_fixture(clean_database)

    engine = create_async_engine(_async_database_url(clean_database), poolclass=NullPool)
    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        uat_business_id=UAT_ID,
    )
    app = create_app(settings)
    app.state.test_database = clean_database
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _trial_balance(client: TestClient, **params) -> dict:
    response = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/trial-balance", params=params
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _profit_loss(client: TestClient, **params) -> dict:
    response = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/profit-loss", params=params
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _line_for(report: dict, account_code: str) -> dict | None:
    for line in report["lines"]:
        if line["account_code"] == account_code:
            return line
    return None


def test_trial_balance_excludes_draft_entries(client) -> None:
    _write_entry(
        client.app.state.test_database,
        status="draft",
        entry_date="2026-01-15",
        debit_account=CASH_ACCOUNT_ID,
        credit_account=REVENUE_ACCOUNT_ID,
        amount="10000",
    )
    report = _trial_balance(client, as_of="2026-12-31")
    assert report["lines"] == []
    assert Decimal(report["total_debits"]) == 0


def test_trial_balance_excludes_cancelled_entries(client) -> None:
    _write_entry(
        client.app.state.test_database,
        status="cancelled",
        entry_date="2026-01-15",
        debit_account=CASH_ACCOUNT_ID,
        credit_account=REVENUE_ACCOUNT_ID,
        amount="750",
    )
    report = _trial_balance(client, as_of="2026-12-31")
    assert report["lines"] == []


def test_trial_balance_excludes_entries_after_as_of(client) -> None:
    _write_entry(
        client.app.state.test_database,
        status="posted",
        entry_date="2026-11-30",
        debit_account=CASH_ACCOUNT_ID,
        credit_account=REVENUE_ACCOUNT_ID,
        amount="500",
    )
    report = _trial_balance(client, as_of="2026-06-30")
    assert report["lines"] == []

    later = _trial_balance(client, as_of="2026-12-31")
    assert Decimal(_line_for(later, "1000")["debit_total"]) == Decimal("500")


def test_trial_balance_balances_for_balanced_entries(client) -> None:
    _write_entry(
        client.app.state.test_database,
        status="posted",
        entry_date="2026-03-01",
        debit_account=CASH_ACCOUNT_ID,
        credit_account=REVENUE_ACCOUNT_ID,
        amount="1200",
    )
    _write_entry(
        client.app.state.test_database,
        status="posted",
        entry_date="2026-04-01",
        debit_account=EXPENSE_ACCOUNT_ID,
        credit_account=CASH_ACCOUNT_ID,
        amount="300",
    )
    report = _trial_balance(client, as_of="2026-12-31")
    assert Decimal(report["total_debits"]) == Decimal(report["total_credits"])
    assert report["is_balanced"] is True
    assert Decimal(report["difference"]) == 0


def test_trial_balance_reports_is_balanced_false_for_broken_data(client) -> None:
    """A one-sided posted entry must be surfaced, not silently absorbed."""
    entry_id = uuid4()
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.journal_entries (
                    id, business_id, journal_id, entry_number, entry_date,
                    status, currency
                ) VALUES (%s, %s, %s, %s, '2026-02-01', 'posted', 'USD')
                """,
                (entry_id, UAT_ID, JOURNAL_ID, f"JE-{entry_id}"),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.journal_lines (
                    business_id, journal_entry_id, line_number,
                    ledger_account_id, debit, credit
                ) VALUES (%s, %s, 1, %s, 99, 0)
                """,
                (UAT_ID, entry_id, CASH_ACCOUNT_ID),
            )

    report = _trial_balance(client, as_of="2026-12-31")
    assert report["is_balanced"] is False
    assert Decimal(report["difference"]) == Decimal("99")


def test_trial_balance_include_zero_balance_flag(client) -> None:
    _write_entry(
        client.app.state.test_database,
        status="posted",
        entry_date="2026-03-01",
        debit_account=CASH_ACCOUNT_ID,
        credit_account=REVENUE_ACCOUNT_ID,
        amount="100",
    )
    default = _trial_balance(client, as_of="2026-12-31")
    assert _line_for(default, "1900") is None

    expanded = _trial_balance(client, as_of="2026-12-31", include_zero_balance=True)
    idle = _line_for(expanded, "1900")
    assert idle is not None
    assert Decimal(idle["debit_total"]) == 0
    assert Decimal(idle["credit_total"]) == 0
    # Showing idle accounts must not disturb the totals.
    assert Decimal(expanded["total_debits"]) == Decimal(default["total_debits"])


def test_profit_loss_and_trial_balance_agree_on_income_and_expense(client) -> None:
    """The reports disagreed because only one of them filtered on status."""
    database = client.app.state.test_database
    _write_entry(
        database, status="posted", entry_date="2026-03-01",
        debit_account=CASH_ACCOUNT_ID, credit_account=REVENUE_ACCOUNT_ID, amount="1000",
    )
    _write_entry(
        database, status="posted", entry_date="2026-04-01",
        debit_account=COGS_ACCOUNT_ID, credit_account=CASH_ACCOUNT_ID, amount="400",
    )
    _write_entry(
        database, status="posted", entry_date="2026-05-01",
        debit_account=EXPENSE_ACCOUNT_ID, credit_account=CASH_ACCOUNT_ID, amount="150",
    )
    # Noise the trial balance used to count and the P&L never did.
    _write_entry(
        database, status="draft", entry_date="2026-05-02",
        debit_account=EXPENSE_ACCOUNT_ID, credit_account=CASH_ACCOUNT_ID, amount="9999",
    )
    _write_entry(
        database, status="cancelled", entry_date="2026-05-03",
        debit_account=CASH_ACCOUNT_ID, credit_account=REVENUE_ACCOUNT_ID, amount="8888",
    )

    balance = _trial_balance(client, as_of="2026-12-31")
    pnl = _profit_loss(client, date_from="2026-01-01", date_to="2026-12-31")

    assert Decimal(pnl["income"]["total"]) == Decimal("1000")
    assert Decimal(pnl["expenses"]["total"]) == Decimal("550")
    assert Decimal(pnl["net_profit"]) == Decimal("450")

    assert Decimal(_line_for(balance, "4000")["balance"]) == Decimal(pnl["income"]["total"])
    trial_expenses = sum(
        Decimal(_line_for(balance, code)["balance"]) for code in ("5000", "6000")
    )
    assert trial_expenses == Decimal(pnl["expenses"]["total"])

    # COGS must appear — it is `expense_direct_cost`, never `cost_of_revenue`.
    cogs = [line for line in pnl["expenses"]["lines"] if line["account_code"] == "5000"]
    assert cogs and cogs[0]["account_type"] == "expense_direct_cost"


def test_reports_filter_by_currency(client) -> None:
    database = client.app.state.test_database
    _write_entry(
        database, status="posted", entry_date="2026-03-01",
        debit_account=CASH_ACCOUNT_ID, credit_account=REVENUE_ACCOUNT_ID,
        amount="1000", currency="USD",
    )
    _write_entry(
        database, status="posted", entry_date="2026-03-02",
        debit_account=CASH_ACCOUNT_ID, credit_account=REVENUE_ACCOUNT_ID,
        amount="4000", currency="EUR",
    )

    usd = _trial_balance(client, as_of="2026-12-31")
    assert usd["currency"] == "USD"
    assert Decimal(usd["total_debits"]) == Decimal("1000")

    eur = _trial_balance(client, as_of="2026-12-31", currency="EUR")
    assert eur["currency"] == "EUR"
    assert Decimal(eur["total_debits"]) == Decimal("4000")

    usd_pnl = _profit_loss(client, date_from="2026-01-01", date_to="2026-12-31")
    assert Decimal(usd_pnl["income"]["total"]) == Decimal("1000")


def test_reports_reject_unauthorized_business(client) -> None:
    for path in ("chart-of-accounts", "trial-balance", "profit-loss"):
        response = client.get(f"/v1/businesses/{OTHER_BUSINESS_ID}/accounting/{path}")
        assert response.status_code == 404, path
        assert response.json()["type"].endswith("/business-not-found")
