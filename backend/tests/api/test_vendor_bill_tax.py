"""AP input tax posting, and the hold-for-review model that replaced rejection.

Two behaviours are under test.

**Tax posts correctly.** A taxed bill debits expense, debits recoverable input
tax, debits any nonrecoverable remainder to the cost of the thing bought, and
credits the payable for the gross. One tax transaction is written per taxed
line, and a void negates it.

**Nothing is rejected.** A locked period, a missing rate, two overlapping
rates, or a tax-inclusive rate does not fail the request. The bill stays draft,
a review item explains why in plain language, and no journal entry is written.
The document is never lost and the user is never stuck.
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
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")
VENDOR_ID = UUID("30000000-0000-0000-0000-000000000001")

AP_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000001")
EXPENSE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000002")
INPUT_TAX_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000021")
NONRECOVERABLE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000022")
PURCHASE_JOURNAL_ID = UUID("70000000-0000-0000-0000-000000000001")

#: 20% fully recoverable.
CODE_FULL = UUID("90000000-0000-0000-0000-000000000001")
#: 20% half recoverable, with a nonrecoverable account.
CODE_HALF = UUID("90000000-0000-0000-0000-000000000002")
#: 20% not recoverable at all, with no nonrecoverable account configured.
CODE_NONE = UUID("90000000-0000-0000-0000-000000000003")
#: Has no rate covering 2026.
CODE_NO_RATE = UUID("90000000-0000-0000-0000-000000000004")
#: Two rates both claiming 2026.
CODE_AMBIGUOUS = UUID("90000000-0000-0000-0000-000000000005")
#: A tax-inclusive rate.
CODE_INCLUSIVE = UUID("90000000-0000-0000-0000-000000000006")
#: Input code with no input tax account configured.
CODE_NO_ACCOUNT = UUID("90000000-0000-0000-0000-000000000007")

BILL_DATE = "2026-03-10"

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
            for key in ("vendor_bills.write", "accounting.write"):
                cursor.execute(
                    """
                    INSERT INTO amoeba.permissions (
                        permission_key, module_key, description, risk_level
                    ) VALUES (%s, 'accounting', %s, 'medium')
                    """,
                    (key, f"Manage {key}"),
                )
            membership_id = uuid4()
            role_id = uuid4()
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
            cursor.execute(
                """
                INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id)
                SELECT %s, %s, id FROM amoeba.permissions
                """,
                (UAT_ID, role_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                VALUES (%s, %s, 'organization', 'Acme Supplies')
                """,
                (VENDOR_ID, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                VALUES (%s, %s, 'vendor')
                """,
                (UAT_ID, VENDOR_ID),
            )
            for account_id, code, name, account_type in (
                (AP_ACCOUNT_ID, "2000", "Accounts Payable", LedgerAccountType.LIABILITY_PAYABLE),
                (EXPENSE_ACCOUNT_ID, "6000", "Operating Expenses", LedgerAccountType.EXPENSE),
                (INPUT_TAX_ACCOUNT_ID, "1300", "Input Tax Recoverable", LedgerAccountType.ASSET_CURRENT),
                (NONRECOVERABLE_ACCOUNT_ID, "6100", "Irrecoverable Tax", LedgerAccountType.EXPENSE),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.ledger_accounts (
                        id, business_id, account_code, name, account_type, normal_balance
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        account_id, UAT_ID, code, name,
                        str(account_type), normal_balance_for(account_type),
                    ),
                )
            cursor.execute(
                """
                INSERT INTO amoeba.accounting_journals (
                    id, business_id, journal_code, name, journal_type
                ) VALUES (%s, %s, 'PUR', 'Purchases', 'purchase')
                """,
                (PURCHASE_JOURNAL_ID, UAT_ID),
            )

            for code_id, code, recoverability, input_account, nonrec_account in (
                (CODE_FULL, "VAT-20", 100, INPUT_TAX_ACCOUNT_ID, NONRECOVERABLE_ACCOUNT_ID),
                (CODE_HALF, "VAT-20-H", 50, INPUT_TAX_ACCOUNT_ID, NONRECOVERABLE_ACCOUNT_ID),
                (CODE_NONE, "VAT-20-N", 0, INPUT_TAX_ACCOUNT_ID, None),
                (CODE_NO_RATE, "VAT-OLD", 100, INPUT_TAX_ACCOUNT_ID, None),
                (CODE_AMBIGUOUS, "VAT-AMB", 100, INPUT_TAX_ACCOUNT_ID, None),
                (CODE_INCLUSIVE, "VAT-INC", 100, INPUT_TAX_ACCOUNT_ID, None),
                (CODE_NO_ACCOUNT, "VAT-NOACC", 100, None, None),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.tax_codes (
                        id, business_id, tax_code, name, tax_type, direction,
                        recoverability_percent, input_tax_account_id,
                        nonrecoverable_tax_account_id
                    ) VALUES (%s, %s, %s, %s, 'purchase', 'input', %s, %s, %s)
                    """,
                    (code_id, UAT_ID, code, code, recoverability, input_account, nonrec_account),
                )

            # Rates in effect across 2026 unless the scenario says otherwise.
            for code_id, rate, price_included, effective_from, effective_to in (
                (CODE_FULL, "0.20", False, "2026-01-01", None),
                (CODE_HALF, "0.20", False, "2026-01-01", None),
                (CODE_NONE, "0.20", False, "2026-01-01", None),
                (CODE_NO_ACCOUNT, "0.20", False, "2026-01-01", None),
                # Expired before the bill date.
                (CODE_NO_RATE, "0.175", False, "2020-01-01", "2021-12-31"),
                # Two windows both covering the bill date.
                (CODE_AMBIGUOUS, "0.20", False, "2026-01-01", None),
                (CODE_AMBIGUOUS, "0.15", False, "2026-01-01", None),
                (CODE_INCLUSIVE, "0.20", True, "2026-01-01", None),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.tax_rates (
                        business_id, tax_code_id, name, rate, price_included,
                        effective_from, effective_to
                    ) VALUES (%s, %s, 'standard', %s, %s, %s, %s)
                    """,
                    (UAT_ID, code_id, rate, price_included, effective_from, effective_to),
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_bill(client: TestClient, *, tax_code_id: UUID | None, amount: str = "100") -> dict:
    line: dict = {
        "description": "Widgets",
        "quantity": "1",
        "unit_price": amount,
        "expense_account_id": str(EXPENSE_ACCOUNT_ID),
    }
    if tax_code_id is not None:
        line["tax_code_id"] = str(tax_code_id)
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills",
        json={"vendor_id": str(VENDOR_ID), "bill_date": BILL_DATE, "lines": [line]},
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _post_bill(client: TestClient, bill: dict) -> dict:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/post",
        json={"expected_version": bill["version"]},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _lines_for_account(connection, account_id) -> tuple[Decimal, Decimal]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COALESCE(SUM(debit), 0), COALESCE(SUM(credit), 0) "
            "FROM amoeba.journal_lines WHERE ledger_account_id = %s",
            (account_id,),
        )
        return cursor.fetchone()


def _entry_count(connection) -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM amoeba.journal_entries")
        return cursor.fetchone()[0]


def _tax_rows(connection) -> list[tuple]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT direction, taxable_amount, tax_amount, recoverable_amount "
            "FROM amoeba.tax_transactions ORDER BY created_at, tax_amount DESC"
        )
        return cursor.fetchall()


def _review_items(connection) -> list[tuple]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT reason_code, status, detail FROM amoeba.accounting_review_items "
            "ORDER BY created_at"
        )
        return cursor.fetchall()


def _all_entries_balance(connection) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT journal_entry_id, SUM(debit), SUM(credit) FROM amoeba.journal_lines "
            "GROUP BY journal_entry_id HAVING SUM(debit) <> SUM(credit)"
        )
        return cursor.fetchall() == []


# ---------------------------------------------------------------------------
# Tax is computed by the server
# ---------------------------------------------------------------------------


def test_a_bill_line_gets_tax_from_its_tax_code(client) -> None:
    bill = _create_bill(client, tax_code_id=CODE_FULL)
    assert Decimal(bill["tax_total"]) == Decimal("20.00")
    assert Decimal(bill["total"]) == Decimal("120.00")
    assert Decimal(bill["subtotal"]) == Decimal("100.00")


def test_a_line_without_a_tax_code_carries_no_tax(client) -> None:
    bill = _create_bill(client, tax_code_id=None)
    assert Decimal(bill["tax_total"]) == Decimal("0")
    assert Decimal(bill["total"]) == Decimal("100.00")


def test_the_caller_cannot_supply_its_own_tax_figure(client) -> None:
    """Tax is derived, so a client-supplied amount is a contradiction."""
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills",
        json={
            "vendor_id": str(VENDOR_ID),
            "bill_date": BILL_DATE,
            "tax_total": "999.00",
            "lines": [{"description": "W", "quantity": "1", "unit_price": "100"}],
        },
    )
    assert response.status_code == 422, response.text


# ---------------------------------------------------------------------------
# Posting
# ---------------------------------------------------------------------------


def test_fully_recoverable_tax_posts_to_the_input_tax_account(client, clean_database) -> None:
    bill = _create_bill(client, tax_code_id=CODE_FULL)
    posted = _post_bill(client, bill)

    assert posted["status"] == "posted"
    assert _all_entries_balance(clean_database)

    expense_debit, _ = _lines_for_account(clean_database, EXPENSE_ACCOUNT_ID)
    tax_debit, _ = _lines_for_account(clean_database, INPUT_TAX_ACCOUNT_ID)
    _, payable_credit = _lines_for_account(clean_database, AP_ACCOUNT_ID)

    assert expense_debit == Decimal("100.000000")
    assert tax_debit == Decimal("20.000000")
    assert payable_credit == Decimal("120.000000")


def test_half_recoverable_tax_splits_across_two_accounts(client, clean_database) -> None:
    bill = _create_bill(client, tax_code_id=CODE_HALF)
    _post_bill(client, bill)

    recoverable_debit, _ = _lines_for_account(clean_database, INPUT_TAX_ACCOUNT_ID)
    irrecoverable_debit, _ = _lines_for_account(clean_database, NONRECOVERABLE_ACCOUNT_ID)

    assert recoverable_debit == Decimal("10.000000")
    assert irrecoverable_debit == Decimal("10.000000")
    assert _all_entries_balance(clean_database)


def test_unrecoverable_tax_falls_back_to_the_line_expense_account(client, clean_database) -> None:
    """With no nonrecoverable account, the tax is part of the cost."""
    bill = _create_bill(client, tax_code_id=CODE_NONE)
    _post_bill(client, bill)

    expense_debit, _ = _lines_for_account(clean_database, EXPENSE_ACCOUNT_ID)
    recoverable_debit, _ = _lines_for_account(clean_database, INPUT_TAX_ACCOUNT_ID)

    assert expense_debit == Decimal("120.000000"), "tax should land in the cost"
    assert recoverable_debit == Decimal("0")
    assert _all_entries_balance(clean_database)


def test_posting_writes_one_tax_transaction_per_taxed_line(client, clean_database) -> None:
    bill = _create_bill(client, tax_code_id=CODE_FULL)
    _post_bill(client, bill)

    rows = _tax_rows(clean_database)
    assert len(rows) == 1
    direction, taxable, tax_amount, recoverable = rows[0]
    assert direction == "input"
    assert taxable == Decimal("100.000000")
    assert tax_amount == Decimal("20.000000")
    assert recoverable == Decimal("20.000000")


def test_a_partly_recoverable_line_records_only_what_is_reclaimable(client, clean_database) -> None:
    bill = _create_bill(client, tax_code_id=CODE_HALF)
    _post_bill(client, bill)

    _direction, _taxable, tax_amount, recoverable = _tax_rows(clean_database)[0]
    assert tax_amount == Decimal("20.000000")
    assert recoverable == Decimal("10.000000")


def test_a_period_is_created_on_demand_from_the_bill_date(client, clean_database) -> None:
    """No configuration step: the month of the document is created for it."""
    bill = _create_bill(client, tax_code_id=CODE_FULL)
    _post_bill(client, bill)

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT period_code, status, starts_on, ends_on FROM amoeba.tax_periods"
        )
        rows = cursor.fetchall()
    assert len(rows) == 1
    period_code, status, starts_on, ends_on = rows[0]
    assert period_code == "2026-03"
    assert status == "open"
    assert str(starts_on) == "2026-03-01"
    assert str(ends_on) == "2026-03-31"


# ---------------------------------------------------------------------------
# Holds — nothing is rejected
# ---------------------------------------------------------------------------


def _lock_period(client, clean_database) -> None:
    """Post and void a throwaway bill to create the period, then lock it."""
    response = client.get(f"/v1/businesses/{UAT_ID}/tax-periods")
    assert response.status_code == 200, response.text


def test_posting_into_a_locked_period_holds_instead_of_failing(client, clean_database) -> None:
    seed = _create_bill(client, tax_code_id=CODE_FULL)
    _post_bill(client, seed)

    periods = client.get(f"/v1/businesses/{UAT_ID}/tax-periods").json()["data"]
    period_id = periods[0]["id"]
    locked = client.post(
        f"/v1/businesses/{UAT_ID}/tax-periods/{period_id}/lock", json={}
    )
    assert locked.status_code == 200, locked.text
    assert locked.json()["data"]["status"] == "locked"

    entries_before = _entry_count(clean_database)
    bill = _create_bill(client, tax_code_id=CODE_FULL)
    result = _post_bill(client, bill)

    assert result["status"] == "draft", "a held bill must not post"
    assert _entry_count(clean_database) == entries_before, "nothing may be written"
    reasons = [row[0] for row in _review_items(clean_database)]
    assert "period_locked" in reasons


def test_unlocking_a_period_lets_the_held_bill_post(client, clean_database) -> None:
    seed = _create_bill(client, tax_code_id=CODE_FULL)
    _post_bill(client, seed)
    period_id = client.get(f"/v1/businesses/{UAT_ID}/tax-periods").json()["data"][0]["id"]
    client.post(f"/v1/businesses/{UAT_ID}/tax-periods/{period_id}/lock", json={})

    bill = _create_bill(client, tax_code_id=CODE_FULL)
    held = _post_bill(client, bill)
    assert held["status"] == "draft"

    unlocked = client.post(f"/v1/businesses/{UAT_ID}/tax-periods/{period_id}/unlock", json={})
    assert unlocked.status_code == 200, unlocked.text
    assert unlocked.json()["data"]["status"] == "open"

    posted = _post_bill(client, held)
    assert posted["status"] == "posted"
    assert _all_entries_balance(clean_database)


def test_posting_clears_the_holds_it_resolves(client, clean_database) -> None:
    seed = _create_bill(client, tax_code_id=CODE_FULL)
    _post_bill(client, seed)
    period_id = client.get(f"/v1/businesses/{UAT_ID}/tax-periods").json()["data"][0]["id"]
    client.post(f"/v1/businesses/{UAT_ID}/tax-periods/{period_id}/lock", json={})

    bill = _create_bill(client, tax_code_id=CODE_FULL)
    held = _post_bill(client, bill)
    client.post(f"/v1/businesses/{UAT_ID}/tax-periods/{period_id}/unlock", json={})
    _post_bill(client, held)

    statuses = {row[1] for row in _review_items(clean_database)}
    assert statuses == {"resolved"}


@pytest.mark.parametrize(
    "tax_code_id,expected_reason",
    [
        (CODE_NO_RATE, "no_effective_rate"),
        (CODE_AMBIGUOUS, "ambiguous_rate"),
        (CODE_INCLUSIVE, "tax_inclusive_unsupported"),
        (CODE_NO_ACCOUNT, "no_tax_account"),
    ],
)
def test_an_unresolvable_tax_code_holds_the_bill(
    client, clean_database, tax_code_id, expected_reason
) -> None:
    """None of these refuse the request; each explains itself in the queue."""
    bill = _create_bill(client, tax_code_id=tax_code_id)
    result = _post_bill(client, bill)

    assert result["status"] == "draft"
    assert _entry_count(clean_database) == 0
    reasons = [row[0] for row in _review_items(clean_database)]
    assert expected_reason in reasons


def test_a_hold_explains_itself_in_plain_language(client, clean_database) -> None:
    bill = _create_bill(client, tax_code_id=CODE_NO_RATE)
    _post_bill(client, bill)

    _reason, _status, detail = _review_items(clean_database)[0]
    assert "2026-03-10" in detail
    assert detail.endswith(".")


def test_the_review_queue_is_readable_over_the_api(client) -> None:
    bill = _create_bill(client, tax_code_id=CODE_NO_RATE)
    _post_bill(client, bill)

    response = client.get(f"/v1/businesses/{UAT_ID}/accounting/review-items")
    assert response.status_code == 200, response.text
    items = response.json()["data"]
    assert len(items) == 1
    assert items[0]["reason_code"] == "no_effective_rate"
    assert items[0]["source_type"] == "vendor_bill"


def test_holding_the_same_bill_twice_does_not_duplicate_the_item(client, clean_database) -> None:
    bill = _create_bill(client, tax_code_id=CODE_NO_RATE)
    held = _post_bill(client, bill)
    _post_bill(client, held)

    assert len(_review_items(clean_database)) == 1


# ---------------------------------------------------------------------------
# Reversal
# ---------------------------------------------------------------------------


def test_voiding_a_taxed_bill_negates_its_tax(client, clean_database) -> None:
    bill = _create_bill(client, tax_code_id=CODE_FULL)
    posted = _post_bill(client, bill)

    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{posted['id']}/void",
        json={"expected_version": posted["version"]},
    )
    assert response.status_code == 200, response.text

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT COALESCE(SUM(tax_amount), 0) FROM amoeba.tax_transactions")
        net_tax = cursor.fetchone()[0]
        cursor.execute("SELECT COALESCE(SUM(recoverable_amount), 0) FROM amoeba.tax_transactions")
        net_recoverable = cursor.fetchone()[0]

    assert net_tax == Decimal("0.000000"), "the period must net to zero after a void"
    assert net_recoverable == Decimal("0.000000")
    assert _all_entries_balance(clean_database)


def test_the_void_reversal_mirrors_the_tax_lines(client, clean_database) -> None:
    bill = _create_bill(client, tax_code_id=CODE_FULL)
    posted = _post_bill(client, bill)
    client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{posted['id']}/void",
        json={"expected_version": posted["version"]},
    )

    tax_debit, tax_credit = _lines_for_account(clean_database, INPUT_TAX_ACCOUNT_ID)
    assert tax_debit == tax_credit == Decimal("20.000000")
