"""Where each bank account actually stands against its ledger.

The Odoo import brought bank transactions across already linked to journal
entries, but no `reconciliations` row was ever written — the links exist and the
proof does not. Before any matching UI is worth building, the first question is
simply: which accounts tie, which do not, and by how much.

This is read-only on purpose. It writes nothing to real business data; it
reports. Deciding what a reconciliation *closes* against for imported history is
a separate question and deliberately not answered here.
"""

from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.main import create_app


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")

BANK_LEDGER = UUID("60000000-0000-0000-0000-000000000001")
REVENUE = UUID("60000000-0000-0000-0000-000000000002")
CASH_LEDGER = UUID("60000000-0000-0000-0000-000000000003")

TIED_ACCOUNT = UUID("a0000000-0000-0000-0000-000000000001")
CASH_ACCOUNT = UUID("a0000000-0000-0000-0000-000000000002")
JOURNAL = UUID("70000000-0000-0000-0000-000000000001")

PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="operator@uat.test",
    display_name="UAT Operator",
)


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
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
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status, base_currency
                ) VALUES (%s, 'Amoeba UAT', 'Amoeba UAT', 'amoeba-uat', 'active', 'USD')
                """,
                (UAT_ID,),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.business_settings (business_id, namespace, settings)
                VALUES (%s, 'environment', '{"kind":"uat"}'::jsonb)
                """,
                (UAT_ID,),
            )
            membership_id, role_id = uuid4(), uuid4()
            cursor.execute(
                """
                INSERT INTO amoeba.business_memberships (
                    id, business_id, user_id, status, joined_at
                ) VALUES (%s, %s, %s, 'active', now())
                """,
                (membership_id, UAT_ID, PROFILE_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.business_roles (
                    id, business_id, role_key, name, risk_ceiling
                ) VALUES (%s, %s, 'uat_operator', 'UAT Operator', 'medium')
                """,
                (role_id, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id)
                VALUES (%s, %s, %s)
                """,
                (UAT_ID, membership_id, role_id),
            )
            for account_id, code, name, account_type, normal in (
                (BANK_LEDGER, "1100", "Checking", "asset_cash", "debit"),
                (REVENUE, "4000", "Revenue", "income", "credit"),
                (CASH_LEDGER, "1000", "Petty Cash", "asset_cash", "debit"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.ledger_accounts (
                        id, business_id, account_code, name, account_type, normal_balance
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (account_id, UAT_ID, code, name, account_type, normal),
                )
            cursor.execute(
                """
                INSERT INTO amoeba.accounting_journals (
                    id, business_id, journal_code, name, journal_type
                ) VALUES (%s, %s, 'BANK', 'Bank', 'bank')
                """,
                (JOURNAL, UAT_ID),
            )
            for bank_id, name, ledger_id in (
                (TIED_ACCOUNT, "Checking", BANK_LEDGER),
                # Book activity, and no statement will ever exist for it.
                (CASH_ACCOUNT, "Petty Cash", CASH_LEDGER),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.bank_accounts (
                        id, business_id, account_name, currency, ledger_account_id
                    ) VALUES (%s, %s, %s, 'USD', %s)
                    """,
                    (bank_id, UAT_ID, name, ledger_id),
                )

            # Three postings against the checking account. Two have a matching
            # statement line; the third does not, and is the difference.
            for index, (amount, has_statement) in enumerate(
                ((Decimal("500.00"), True), (Decimal("250.00"), True), (Decimal("61.98"), False)),
                start=1,
            ):
                entry_id = uuid4()
                cursor.execute(
                    """
                    INSERT INTO amoeba.journal_entries (
                        id, business_id, journal_id, entry_number, entry_date,
                        status, description, currency, posted_at
                    ) VALUES (%s, %s, %s, %s, %s, 'posted', %s, 'USD', now())
                    """,
                    (entry_id, UAT_ID, JOURNAL, f"JE-{index:06d}",
                     f"2026-01-{10 + index:02d}", f"Deposit {index}"),
                )
                cursor.execute(
                    """
                    INSERT INTO amoeba.journal_lines (
                        business_id, journal_entry_id, line_number,
                        ledger_account_id, description, debit, credit
                    ) VALUES (%s, %s, 1, %s, 'bank', %s, 0)
                    """,
                    (UAT_ID, entry_id, BANK_LEDGER, amount),
                )
                cursor.execute(
                    """
                    INSERT INTO amoeba.journal_lines (
                        business_id, journal_entry_id, line_number,
                        ledger_account_id, description, debit, credit
                    ) VALUES (%s, %s, 2, %s, 'revenue', 0, %s)
                    """,
                    (UAT_ID, entry_id, REVENUE, amount),
                )
                if has_statement:
                    cursor.execute(
                        """
                        INSERT INTO amoeba.bank_transactions (
                            business_id, bank_account_id, transaction_date,
                            description, amount, currency, journal_entry_id
                        ) VALUES (%s, %s, %s, %s, %s, 'USD', %s)
                        """,
                        (UAT_ID, TIED_ACCOUNT, f"2026-01-{10 + index:02d}",
                         f"Deposit {index}", amount, entry_id),
                    )

            # One posting against petty cash, with no statement line at all.
            entry_id = uuid4()
            cursor.execute(
                """
                INSERT INTO amoeba.journal_entries (
                    id, business_id, journal_id, entry_number, entry_date,
                    status, description, currency, posted_at
                ) VALUES (%s, %s, %s, 'JE-000009', '2026-01-15', 'posted', 'Petty', 'USD', now())
                """,
                (entry_id, UAT_ID, JOURNAL),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.journal_lines (
                    business_id, journal_entry_id, line_number,
                    ledger_account_id, description, debit, credit
                ) VALUES (%s, %s, 1, %s, 'petty', 40.00, 0)
                """,
                (UAT_ID, entry_id, CASH_LEDGER),
            )


@pytest.fixture()
def client(clean_database) -> Iterator[TestClient]:
    _seed(clean_database)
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


def _status(client: TestClient) -> list[dict]:
    response = client.get(f"/v1/businesses/{UAT_ID}/accounting/reconciliation-status")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _account(rows: list[dict], name: str) -> dict:
    return next(row for row in rows if row["account_name"] == name)


# ---------------------------------------------------------------------------


def test_every_bank_account_is_reported(client) -> None:
    rows = _status(client)
    assert {row["account_name"] for row in rows} == {"Checking", "Petty Cash"}


def test_an_account_reports_its_ledger_balance(client) -> None:
    checking = _account(_status(client), "Checking")
    assert Decimal(checking["ledger_balance"]) == Decimal("811.98")


def test_an_account_reports_what_the_statement_says(client) -> None:
    checking = _account(_status(client), "Checking")
    assert Decimal(checking["statement_total"]) == Decimal("750.00")


def test_the_difference_is_stated_rather_than_left_to_arithmetic(client) -> None:
    """The number someone has to explain is the point of the whole report."""
    checking = _account(_status(client), "Checking")
    assert Decimal(checking["difference"]) == Decimal("61.98")


def test_unmatched_book_lines_are_counted(client) -> None:
    checking = _account(_status(client), "Checking")
    assert checking["book_lines"] == 3
    assert checking["matched_book_lines"] == 2
    assert checking["unmatched_book_lines"] == 1


def test_an_account_that_ties_says_so(client, clean_database) -> None:
    with clean_database.cursor() as cursor:
        # Give the third posting its statement line, so nothing is outstanding.
        cursor.execute(
            """
            INSERT INTO amoeba.bank_transactions (
                business_id, bank_account_id, transaction_date,
                description, amount, currency, journal_entry_id
            )
            SELECT %s, %s, je.entry_date, je.description, 61.98, 'USD', je.id
            FROM amoeba.journal_entries je
            WHERE je.business_id = %s AND je.entry_number = 'JE-000003'
            """,
            (UAT_ID, TIED_ACCOUNT, UAT_ID),
        )
    clean_database.commit()

    checking = _account(_status(client), "Checking")
    assert Decimal(checking["difference"]) == Decimal("0")
    assert checking["ties"] is True


def test_an_account_with_no_statement_is_distinguished_from_one_that_ties(client) -> None:
    """Zero statement lines is not the same as a reconciled account.

    Petty cash has book activity and no statement, and will never have one.
    Reporting it as "ties" would claim a reconciliation that never happened.
    """
    petty = _account(_status(client), "Petty Cash")
    assert petty["statement_lines"] == 0
    assert petty["ties"] is False
    assert petty["has_statement_data"] is False


def test_an_account_with_statements_is_marked_as_having_them(client) -> None:
    checking = _account(_status(client), "Checking")
    assert checking["has_statement_data"] is True


def test_the_report_names_the_ledger_account_behind_each_bank_account(client) -> None:
    """A bank account mapped to the wrong ledger account reconciles to the wrong
    balance forever, so the pairing has to be visible."""
    checking = _account(_status(client), "Checking")
    assert checking["ledger_account_code"] == "1100"
    assert checking["ledger_account_name"] == "Checking"


def test_the_report_is_read_only(client, clean_database) -> None:
    """Phase 0 measures; it must not write to real business data."""
    with clean_database.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM amoeba.reconciliations")
        before_reconciliations = cursor.fetchone()[0]
        cursor.execute("SELECT count(*) FROM amoeba.reconciliation_items")
        before_items = cursor.fetchone()[0]

    _status(client)

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM amoeba.reconciliations")
        assert cursor.fetchone()[0] == before_reconciliations
        cursor.execute("SELECT count(*) FROM amoeba.reconciliation_items")
        assert cursor.fetchone()[0] == before_items
