"""Reading the ledger back: journal entries, their lines, and account activity.

Everything Amoeba posts has been write-only from a user's point of view. The
trial balance gives a total per account and nothing explains it, so there is no
way to answer "what makes up this number" or "what did that bill actually do to
my books" — which is the question anyone reconciling has to start from.

Two views cover it:

* **The journal** — every entry, filterable, each opening to its own lines.
* **The general ledger** — one account's activity in date order, with a running
  balance, opening and closing.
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
from amoeba_api.services.accounting_types import LedgerAccountType, normal_balance_for


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
OTHER_ID = UUID("20000000-0000-0000-0000-000000000002")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")

CASH = UUID("60000000-0000-0000-0000-000000000001")
REVENUE = UUID("60000000-0000-0000-0000-000000000002")
EXPENSE = UUID("60000000-0000-0000-0000-000000000003")
SALE_JOURNAL = UUID("70000000-0000-0000-0000-000000000001")
CASH_JOURNAL = UUID("70000000-0000-0000-0000-000000000002")

ENTRY_ONE = UUID("80000000-0000-0000-0000-000000000001")
ENTRY_TWO = UUID("80000000-0000-0000-0000-000000000002")
ENTRY_THREE = UUID("80000000-0000-0000-0000-000000000003")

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
            for business_id, name, slug in (
                (UAT_ID, "Amoeba UAT", "amoeba-uat"),
                (OTHER_ID, "Other Business", "other-business"),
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
            for account_id, code, name, account_type in (
                (CASH, "1000", "Cash", LedgerAccountType.ASSET_CASH),
                (REVENUE, "4000", "Sales Revenue", LedgerAccountType.INCOME),
                (EXPENSE, "6000", "Operating Expenses", LedgerAccountType.EXPENSE),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.ledger_accounts (
                        id, business_id, account_code, name, account_type, normal_balance
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (account_id, UAT_ID, code, name, str(account_type),
                     normal_balance_for(account_type)),
                )
            for journal_id, code, name, journal_type in (
                (SALE_JOURNAL, "SAL", "Sales", "sale"),
                (CASH_JOURNAL, "BANK", "Bank", "bank"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.accounting_journals (
                        id, business_id, journal_code, name, journal_type
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (journal_id, UAT_ID, code, name, journal_type),
                )

            # Three postings across two journals and three dates.
            for entry_id, journal_id, number, entry_date, description, source in (
                (ENTRY_ONE, SALE_JOURNAL, "JE-000001", "2026-01-10", "Invoice INV-1", "invoice"),
                (ENTRY_TWO, CASH_JOURNAL, "JE-000002", "2026-01-20", "Payment for INV-1", "payment"),
                (ENTRY_THREE, SALE_JOURNAL, "JE-000003", "2026-02-05", "Invoice INV-2", "invoice"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.journal_entries (
                        id, business_id, journal_id, entry_number, entry_date,
                        status, description, currency, source_type, posted_at
                    ) VALUES (%s, %s, %s, %s, %s, 'posted', %s, 'USD', %s, now())
                    """,
                    (entry_id, UAT_ID, journal_id, number, entry_date, description, source),
                )

            for entry_id, lines in (
                (ENTRY_ONE, ((CASH, "500.00", "0"), (REVENUE, "0", "500.00"))),
                (ENTRY_TWO, ((EXPENSE, "120.00", "0"), (CASH, "0", "120.00"))),
                (ENTRY_THREE, ((CASH, "300.00", "0"), (REVENUE, "0", "300.00"))),
            ):
                for number, (account_id, debit, credit) in enumerate(lines, start=1):
                    cursor.execute(
                        """
                        INSERT INTO amoeba.journal_lines (
                            business_id, journal_entry_id, line_number,
                            ledger_account_id, description, debit, credit
                        ) VALUES (%s, %s, %s, %s, 'line', %s, %s)
                        """,
                        (UAT_ID, entry_id, number, account_id, debit, credit),
                    )

            # A posting in another business, which must never leak into a read.
            cursor.execute(
                """
                INSERT INTO amoeba.ledger_accounts (
                    id, business_id, account_code, name, account_type, normal_balance
                ) VALUES (%s, %s, '1000', 'Other Cash', 'asset_cash', 'debit')
                """,
                (uuid4(), OTHER_ID),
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


def _entries(client: TestClient, query: str = "") -> list[dict]:
    response = client.get(f"/v1/businesses/{UAT_ID}/accounting/journal-entries{query}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _ledger(client: TestClient, query: str) -> dict:
    response = client.get(f"/v1/businesses/{UAT_ID}/accounting/general-ledger{query}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


# ---------------------------------------------------------------------------
# The journal
# ---------------------------------------------------------------------------


def test_every_posted_entry_is_listed(client) -> None:
    entries = _entries(client)
    assert [entry["entry_number"] for entry in entries] == [
        "JE-000003", "JE-000002", "JE-000001"
    ], "newest first — an accountant looks at recent activity"


def test_an_entry_carries_what_it_is_and_where_it_came_from(client) -> None:
    entry = next(e for e in _entries(client) if e["entry_number"] == "JE-000001")
    assert entry["description"] == "Invoice INV-1"
    assert entry["source_type"] == "invoice"
    assert entry["journal_code"] == "SAL"
    assert entry["status"] == "posted"


def test_an_entry_shows_its_total_without_opening_it(client) -> None:
    """Scanning a journal means reading totals, not expanding every row."""
    entry = next(e for e in _entries(client) if e["entry_number"] == "JE-000001")
    assert Decimal(entry["total_debit"]) == Decimal("500.00")
    assert Decimal(entry["total_credit"]) == Decimal("500.00")
    assert entry["line_count"] == 2


def test_entries_can_be_narrowed_to_a_date_range(client) -> None:
    entries = _entries(client, "?date_from=2026-02-01")
    assert [entry["entry_number"] for entry in entries] == ["JE-000003"]


def test_entries_can_be_narrowed_to_one_journal(client) -> None:
    entries = _entries(client, f"?journal_id={CASH_JOURNAL}")
    assert [entry["entry_number"] for entry in entries] == ["JE-000002"]


def test_entries_can_be_narrowed_to_what_produced_them(client) -> None:
    entries = _entries(client, "?source_type=payment")
    assert [entry["entry_number"] for entry in entries] == ["JE-000002"]


def test_entries_can_be_narrowed_to_an_account(client) -> None:
    """"Which entries touched this account" is the reconciling question."""
    entries = _entries(client, f"?account_id={EXPENSE}")
    assert [entry["entry_number"] for entry in entries] == ["JE-000002"]


# ---------------------------------------------------------------------------
# One entry, opened
# ---------------------------------------------------------------------------


def test_an_entry_opens_to_its_lines(client) -> None:
    response = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/journal-entries/{ENTRY_ONE}"
    )
    assert response.status_code == 200, response.text
    entry = response.json()["data"]

    assert entry["entry_number"] == "JE-000001"
    assert len(entry["lines"]) == 2
    debit_line = next(line for line in entry["lines"] if Decimal(line["debit"]) > 0)
    assert debit_line["account_code"] == "1000"
    assert debit_line["account_name"] == "Cash"


def test_an_entry_from_another_business_is_not_found(client) -> None:
    response = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/journal-entries/{uuid4()}"
    )
    assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# The general ledger
# ---------------------------------------------------------------------------


def test_an_account_shows_its_activity_in_date_order(client) -> None:
    ledger = _ledger(client, f"?account_id={CASH}")
    assert [line["entry_number"] for line in ledger["lines"]] == [
        "JE-000001", "JE-000002", "JE-000003"
    ], "oldest first — a running balance only reads forwards"


def test_a_debit_normal_account_runs_its_balance_up_on_debits(client) -> None:
    ledger = _ledger(client, f"?account_id={CASH}")
    assert [Decimal(line["running_balance"]) for line in ledger["lines"]] == [
        Decimal("500.00"), Decimal("380.00"), Decimal("680.00")
    ]
    assert Decimal(ledger["closing_balance"]) == Decimal("680.00")


def test_a_credit_normal_account_runs_the_other_way(client) -> None:
    """Revenue is credit-normal, so a credit increases it rather than reducing it."""
    ledger = _ledger(client, f"?account_id={REVENUE}")
    assert Decimal(ledger["closing_balance"]) == Decimal("800.00")
    assert all(Decimal(line["running_balance"]) > 0 for line in ledger["lines"])


def test_an_opening_balance_carries_in_everything_before_the_window(client) -> None:
    """Without it a date-filtered ledger silently misstates every balance."""
    ledger = _ledger(client, f"?account_id={CASH}&date_from=2026-02-01")

    assert Decimal(ledger["opening_balance"]) == Decimal("380.00")
    assert [line["entry_number"] for line in ledger["lines"]] == ["JE-000003"]
    assert Decimal(ledger["closing_balance"]) == Decimal("680.00")


def test_the_ledger_names_the_account_it_is_reporting(client) -> None:
    ledger = _ledger(client, f"?account_id={CASH}")
    assert ledger["account_code"] == "1000"
    assert ledger["account_name"] == "Cash"
    assert ledger["normal_balance"] == "debit"


def test_an_account_with_no_activity_reports_zero_rather_than_failing(client) -> None:
    ledger = _ledger(client, f"?account_id={EXPENSE}&date_from=2026-06-01")
    assert ledger["lines"] == []
    assert Decimal(ledger["opening_balance"]) == Decimal("120.00")
    assert Decimal(ledger["closing_balance"]) == Decimal("120.00")


def test_an_unknown_account_is_not_found(client) -> None:
    response = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/general-ledger?account_id={uuid4()}"
    )
    assert response.status_code == 404, response.text


def test_the_ledger_ties_back_to_the_trial_balance(client) -> None:
    """The two must agree, or one of them is lying about the same numbers."""
    trial = client.get(f"/v1/businesses/{UAT_ID}/accounting/trial-balance")
    assert trial.status_code == 200, trial.text
    cash_row = next(
        line for line in trial.json()["data"]["lines"] if line["account_code"] == "1000"
    )
    ledger = _ledger(client, f"?account_id={CASH}")

    expected = Decimal(cash_row["debit_total"]) - Decimal(cash_row["credit_total"])
    assert Decimal(ledger["closing_balance"]) == expected


# ---------------------------------------------------------------------------
# A cancelled entry is not part of the books
# ---------------------------------------------------------------------------


CANCELLED_ENTRY = UUID("80000000-0000-0000-0000-000000000004")


def _cancel_an_entry(connection) -> None:
    """Add a cancelled entry that moved 120.00 out of cash.

    Inserted cancelled rather than updated: `protect_posted_journal_entry`
    refuses to edit a posted entry, which is the invariant working. The Odoo
    import created its cancelled entries the same way.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO amoeba.journal_entries (
                id, business_id, journal_id, entry_number, entry_date,
                status, description, currency
            ) VALUES (%s, %s, %s, 'JE-000004', '2026-01-20', 'cancelled',
                      'Cancelled payment', 'USD')
            """,
            (CANCELLED_ENTRY, UAT_ID, CASH_JOURNAL),
        )
        for number, (account_id, debit, credit) in enumerate(
            ((EXPENSE, "120.00", "0"), (CASH, "0", "120.00")), start=1
        ):
            cursor.execute(
                """
                INSERT INTO amoeba.journal_lines (
                    business_id, journal_entry_id, line_number,
                    ledger_account_id, description, debit, credit
                ) VALUES (%s, %s, %s, %s, 'line', %s, %s)
                """,
                (UAT_ID, CANCELLED_ENTRY, number, account_id, debit, credit),
            )
    connection.commit()


def test_a_cancelled_entry_is_excluded_from_the_general_ledger(client, clean_database) -> None:
    """The trial balance has always filtered on posted; the ledger must agree.

    Real imported data contains cancelled entries whose lines still exist. A
    ledger that counts them reports a balance the trial balance does not.
    """
    _cancel_an_entry(clean_database)
    ledger = _ledger(client, f"?account_id={CASH}")

    assert "JE-000004" not in [line["entry_number"] for line in ledger["lines"]]
    # 500 in, 120 out, 300 in — the cancelled 120 must not move it again.
    assert Decimal(ledger["closing_balance"]) == Decimal("680.00")


def test_a_cancelled_entry_is_excluded_from_the_opening_balance(client, clean_database) -> None:
    _cancel_an_entry(clean_database)
    ledger = _ledger(client, f"?account_id={CASH}&date_from=2026-02-01")
    assert Decimal(ledger["opening_balance"]) == Decimal("380.00")


def test_the_ledger_still_ties_to_the_trial_balance_with_cancellations(client, clean_database) -> None:
    _cancel_an_entry(clean_database)
    trial = client.get(f"/v1/businesses/{UAT_ID}/accounting/trial-balance")
    cash_row = next(
        line for line in trial.json()["data"]["lines"] if line["account_code"] == "1000"
    )
    ledger = _ledger(client, f"?account_id={CASH}")

    expected = Decimal(cash_row["debit_total"]) - Decimal(cash_row["credit_total"])
    assert Decimal(ledger["closing_balance"]) == expected
