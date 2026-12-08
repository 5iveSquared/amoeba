"""Ledger-integrity contracts for the invoice lifecycle.

`test_vendor_bills.py` locked these same guarantees down on the Accounts
Payable side. None of them were ever mirrored to Accounts Receivable, and six
defects survived in `services/invoices.py` as a result:

* `send_invoice` reads `payload.amount`, but it is handed an
  `InvoiceTransition`, which has no such field. Every send raises
  `AttributeError`. Nothing exercised the route, so nothing noticed.
* The overpayment guard `_validate_invoice_payment_amount` is called from
  `send_invoice` instead of `record_invoice_payment`. Overpayment is therefore
  accepted, despite a unit test that calls the guard directly and passes.
* `void_invoice` writes no reversing entry. Revenue and the receivable stay on
  the books forever after a void — the defect `void_bill` was already fixed for.
* `void_invoice` does not refuse an invoice with payments against it. A
  part-paid invoice still has status `posted`, so it is voidable, leaving a
  recorded payment pointing at a cancelled invoice.
* No invoice journal entry is balance-checked. `vendor_bills` asserts balance
  before every write; `invoices` asserted it nowhere.
* A failed invoice email is swallowed by a bare `except Exception: pass`, so a
  send that never reached the customer reports success.

Tests are in two groups, matching the vendor bill file: the first needs only
the source tree, the second needs the local Postgres harness via
`clean_database`.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import date
from decimal import Decimal
import inspect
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
from amoeba_api.services import invoices as service
from amoeba_api.services.accounting_types import LedgerAccountType, normal_balance_for


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")
CUSTOMER_ID = UUID("30000000-0000-0000-0000-000000000002")
ORDER_ID = UUID("80000000-0000-0000-0000-000000000001")

AR_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000011")
REVENUE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000012")
CASH_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000013")
SALE_JOURNAL_ID = UUID("70000000-0000-0000-0000-000000000011")

PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="operator@uat.test",
    display_name="UAT Operator",
)


# ---------------------------------------------------------------------------
# Group 1 — structural guarantees. No database required.
# ---------------------------------------------------------------------------


def test_send_does_not_read_a_payment_amount_off_a_transition() -> None:
    """`send_invoice` took `payload.amount` from a payload that has no amount."""
    source = inspect.getsource(service.send_invoice)
    assert "payload.amount" not in source, (
        "send_invoice is handed an InvoiceTransition, which has no `amount`; "
        "reading one raises AttributeError on every send"
    )


def test_overpayment_guard_runs_on_the_payment_path() -> None:
    """The guard existed but was wired to `send_invoice`, so it guarded nothing."""
    payment_source = inspect.getsource(service.record_invoice_payment)
    assert "_validate_invoice_payment_amount" in payment_source, (
        "record_invoice_payment must reject an amount above amount_due"
    )


def test_void_writes_a_reversing_entry() -> None:
    """A posted entry is never edited, so a void must post its mirror image."""
    source = inspect.getsource(service.void_invoice)
    assert "reversal_of_entry_id" in source or "_post_reversing_entry" in source, (
        "void_invoice must reverse the posting, not merely set status = cancelled"
    )


def test_no_code_path_updates_a_posted_journal_entry() -> None:
    """The core invariant, mirrored from the vendor bill suite."""
    source = " ".join(inspect.getsource(service).split()).lower()
    assert "update amoeba.journal_entries" not in source, (
        "invoices must never UPDATE a journal entry; post a reversal instead"
    )


def test_every_invoice_journal_entry_writer_asserts_balance_first() -> None:
    """`vendor_bills` balance-checks every entry it writes. `invoices` did not."""
    for handler in (service.post_invoice, service.record_invoice_payment):
        source = inspect.getsource(handler)
        assert "assert_balanced" in source, (
            f"{handler.__name__} writes journal lines without asserting balance"
        )


def test_a_failed_invoice_email_is_not_swallowed() -> None:
    """`except Exception: pass` reported success for mail that never sent."""
    source = " ".join(inspect.getsource(service.send_invoice).split())
    assert "except Exception: pass" not in source, (
        "a failed send must be recorded or surfaced, not silently discarded"
    )


# ---------------------------------------------------------------------------
# Group 2 — behaviour against the local Postgres harness.
# ---------------------------------------------------------------------------


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed_invoice_fixture(connection) -> None:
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
            cursor.execute(
                """
                INSERT INTO amoeba.permissions (
                    permission_key, module_key, description, risk_level
                ) VALUES ('invoices.write', 'accounting', 'Manage invoices', 'medium')
                """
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
                WHERE permission_key = 'invoices.write'
                """,
                (UAT_ID, role_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                VALUES (%s, %s, 'organization', 'Beta Customer')
                """,
                (CUSTOMER_ID, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                VALUES (%s, %s, 'customer')
                """,
                (UAT_ID, CUSTOMER_ID),
            )
            for account_id, code, name, account_type in (
                (AR_ACCOUNT_ID, "1100", "Accounts Receivable", LedgerAccountType.ASSET_RECEIVABLE),
                (REVENUE_ACCOUNT_ID, "4000", "Sales Revenue", LedgerAccountType.INCOME),
                (CASH_ACCOUNT_ID, "1000", "Cash", LedgerAccountType.ASSET_CASH),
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
                ) VALUES (%s, %s, 'SAL', 'Sales', 'sale')
                """,
                (SALE_JOURNAL_ID, UAT_ID),
            )
            # A confirmed sale order is the only way an invoice comes into being.
            cursor.execute(
                """
                INSERT INTO amoeba.orders (
                    id, business_id, order_number, customer_id, status,
                    order_date, currency, subtotal, tax_total, total
                ) VALUES (
                    %s, %s, 'SO-0001', %s, 'sale', now(), 'USD', 100, 0, 100
                )
                """,
                (ORDER_ID, UAT_ID, CUSTOMER_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.order_lines (
                    business_id, order_id, line_number, description,
                    quantity, unit_price, subtotal, tax_amount, total
                ) VALUES (%s, %s, 1, 'Consulting', 1, 100, 100, 0, 100)
                """,
                (UAT_ID, ORDER_ID),
            )


@pytest.fixture()
def client(clean_database) -> Iterator[TestClient]:
    _seed_invoice_fixture(clean_database)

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


def _create_invoice(client: TestClient) -> dict:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices",
        json={"order_id": str(ORDER_ID)},
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _post_invoice(client: TestClient, invoice: dict) -> dict:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{invoice['id']}/post",
        json={"expected_version": invoice["version"]},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _entries(connection, *, source_type: str | None = None) -> list[tuple]:
    with connection.cursor() as cursor:
        if source_type is None:
            cursor.execute(
                "SELECT id, source_type, status FROM amoeba.journal_entries ORDER BY entry_number"
            )
        else:
            cursor.execute(
                "SELECT id, source_type, status FROM amoeba.journal_entries "
                "WHERE source_type = %s ORDER BY entry_number",
                (source_type,),
            )
        return cursor.fetchall()


def _entry_totals(connection, entry_id) -> tuple[Decimal, Decimal]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COALESCE(SUM(debit), 0), COALESCE(SUM(credit), 0) "
            "FROM amoeba.journal_lines WHERE journal_entry_id = %s",
            (entry_id,),
        )
        return cursor.fetchone()


def _account_balance(connection, account_id) -> tuple[Decimal, Decimal]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COALESCE(SUM(debit), 0), COALESCE(SUM(credit), 0) "
            "FROM amoeba.journal_lines WHERE ledger_account_id = %s",
            (account_id,),
        )
        return cursor.fetchone()


def test_sending_an_invoice_succeeds(client) -> None:
    """The whole route raised AttributeError before this existed."""
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)

    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/send",
        json={"expected_version": posted["version"]},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["sent_at"] is not None


def test_payment_above_amount_due_is_rejected(client) -> None:
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)

    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/record-payment",
        json={
            "expected_version": posted["version"],
            "amount": "500.00",
            "payment_date": str(date(2026, 2, 1)),
        },
    )

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("/overpayment")


def test_payment_up_to_amount_due_is_accepted(client) -> None:
    """The guard must not overshoot and refuse an exact settlement."""
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)

    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/record-payment",
        json={
            "expected_version": posted["version"],
            "amount": "100.00",
            "payment_date": str(date(2026, 2, 1)),
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "paid"


def test_voiding_a_posted_invoice_reverses_the_ledger(client, clean_database) -> None:
    """Revenue and the receivable must not survive a void."""
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)

    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/void",
        json={"expected_version": posted["version"]},
    )
    assert response.status_code == 200, response.text

    revenue_debit, revenue_credit = _account_balance(clean_database, REVENUE_ACCOUNT_ID)
    receivable_debit, receivable_credit = _account_balance(clean_database, AR_ACCOUNT_ID)
    assert revenue_debit == revenue_credit, "revenue survived the void"
    assert receivable_debit == receivable_credit, "the receivable survived the void"


def test_void_reversal_is_itself_balanced(client, clean_database) -> None:
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)
    client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/void",
        json={"expected_version": posted["version"]},
    )

    for entry_id, _source, _status in _entries(clean_database):
        debits, credits = _entry_totals(clean_database, entry_id)
        assert debits == credits, f"entry {entry_id} does not balance"


def test_void_leaves_the_original_entry_posted(client, clean_database) -> None:
    """An append-only ledger corrects by reversal, never by editing."""
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)
    client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/void",
        json={"expected_version": posted["version"]},
    )

    original = _entries(clean_database, source_type="invoice")
    assert len(original) == 1
    assert original[0][2] == "posted", "the original posting was edited rather than reversed"


def test_a_part_paid_invoice_cannot_be_voided(client) -> None:
    """A part-paid invoice stays `posted`, which made it voidable."""
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)

    paid = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/record-payment",
        json={
            "expected_version": posted["version"],
            "amount": "40.00",
            "payment_date": str(date(2026, 2, 1)),
        },
    )
    assert paid.status_code == 200, paid.text

    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/void",
        json={"expected_version": paid.json()["data"]["version"]},
    )

    assert response.status_code == 409, response.text
    assert response.json()["type"].endswith("/invoice-has-payments")


def test_posting_an_invoice_writes_a_balanced_entry(client, clean_database) -> None:
    invoice = _create_invoice(client)
    _post_invoice(client, invoice)

    entries = _entries(clean_database, source_type="invoice")
    assert len(entries) == 1
    debits, credits = _entry_totals(clean_database, entries[0][0])
    assert debits == credits == Decimal("100.000000")


def test_recording_a_payment_writes_a_balanced_entry(client, clean_database) -> None:
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)
    client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/record-payment",
        json={
            "expected_version": posted["version"],
            "amount": "100.00",
            "payment_date": str(date(2026, 2, 1)),
        },
    )

    entries = _entries(clean_database, source_type="payment")
    assert len(entries) == 1
    debits, credits = _entry_totals(clean_database, entries[0][0])
    assert debits == credits == Decimal("100.000000")


def test_voiding_a_draft_invoice_writes_no_entry(client, clean_database) -> None:
    """A draft was never posted, so there is nothing to reverse."""
    invoice = _create_invoice(client)

    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{invoice['id']}/void",
        json={"expected_version": invoice["version"]},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "cancelled"
    assert _entries(clean_database) == []


def test_a_fully_paid_invoice_cannot_be_voided(client) -> None:
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)
    paid = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/record-payment",
        json={
            "expected_version": posted["version"],
            "amount": "100.00",
            "payment_date": str(date(2026, 2, 1)),
        },
    )
    assert paid.status_code == 200, paid.text

    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/void",
        json={"expected_version": paid.json()["data"]["version"]},
    )

    # `paid` is outside _VOIDABLE, so the status guard refuses it first.
    assert response.status_code == 409, response.text


# ---------------------------------------------------------------------------
# Output tax reaches the tax records, not just the ledger
# ---------------------------------------------------------------------------


TAX_PAYABLE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000031")
OUTPUT_CODE_ID = UUID("90000000-0000-0000-0000-000000000011")


def _seed_output_tax(connection) -> None:
    """Give the seeded order tax, and a code that says where it posts."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.ledger_accounts (
                    id, business_id, account_code, name, account_type, normal_balance
                ) VALUES (%s, %s, '2200', 'Tax Payable', 'liability_current', 'credit')
                """,
                (TAX_PAYABLE_ACCOUNT_ID, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.tax_codes (
                    id, business_id, tax_code, name, tax_type, direction,
                    recoverability_percent, output_tax_account_id
                ) VALUES (%s, %s, 'VAT-OUT', 'VAT-OUT', 'sale', 'output', 100, %s)
                """,
                (OUTPUT_CODE_ID, UAT_ID, TAX_PAYABLE_ACCOUNT_ID),
            )
            cursor.execute(
                """
                UPDATE amoeba.order_lines
                SET tax_amount = 20, total = 120, tax_code_id = %s
                WHERE business_id = %s
                """,
                (OUTPUT_CODE_ID, UAT_ID),
            )
            cursor.execute(
                "UPDATE amoeba.orders SET tax_total = 20, total = 120 WHERE business_id = %s",
                (UAT_ID,),
            )


def test_output_tax_posts_to_the_account_the_tax_code_names(client, clean_database) -> None:
    """Not the account whose name happens to contain 'tax payable'."""
    _seed_output_tax(clean_database)
    invoice = _create_invoice(client)
    _post_invoice(client, invoice)

    _debit, credit = _account_balance(clean_database, TAX_PAYABLE_ACCOUNT_ID)
    assert credit == Decimal("20.000000")


def test_posting_an_invoice_records_an_output_tax_transaction(client, clean_database) -> None:
    _seed_output_tax(clean_database)
    invoice = _create_invoice(client)
    _post_invoice(client, invoice)

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT direction, taxable_amount, tax_amount FROM amoeba.tax_transactions"
        )
        rows = cursor.fetchall()

    assert len(rows) == 1
    direction, taxable, tax_amount = rows[0]
    assert direction == "output"
    assert taxable == Decimal("100.000000")
    assert tax_amount == Decimal("20.000000")


def test_an_invoice_with_tax_still_balances(client, clean_database) -> None:
    _seed_output_tax(clean_database)
    invoice = _create_invoice(client)
    _post_invoice(client, invoice)

    for entry_id, _source, _status in _entries(clean_database):
        debits, credits = _entry_totals(clean_database, entry_id)
        assert debits == credits


def test_voiding_a_taxed_invoice_negates_its_output_tax(client, clean_database) -> None:
    _seed_output_tax(clean_database)
    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)
    response = client.post(
        f"/v1/businesses/{UAT_ID}/invoices/{posted['id']}/void",
        json={"expected_version": posted["version"]},
    )
    assert response.status_code == 200, response.text

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT COALESCE(SUM(tax_amount), 0) FROM amoeba.tax_transactions")
        assert cursor.fetchone()[0] == Decimal("0.000000")

    debit, credit = _account_balance(clean_database, TAX_PAYABLE_ACCOUNT_ID)
    assert debit == credit == Decimal("20.000000")


def test_an_invoice_whose_tax_has_no_code_still_posts(client, clean_database) -> None:
    """Imported data has tax with no tax code; it must not become unpostable."""
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.ledger_accounts (
                    id, business_id, account_code, name, account_type, normal_balance
                ) VALUES (%s, %s, '2200', 'Tax Payable', 'liability_current', 'credit')
                """,
                (TAX_PAYABLE_ACCOUNT_ID, UAT_ID),
            )
            cursor.execute(
                "UPDATE amoeba.order_lines SET tax_amount = 20, total = 120 WHERE business_id = %s",
                (UAT_ID,),
            )
            cursor.execute(
                "UPDATE amoeba.orders SET tax_total = 20, total = 120 WHERE business_id = %s",
                (UAT_ID,),
            )

    invoice = _create_invoice(client)
    posted = _post_invoice(client, invoice)
    assert posted["status"] == "posted"

    _debit, credit = _account_balance(clean_database, TAX_PAYABLE_ACCOUNT_ID)
    assert credit == Decimal("20.000000"), "the legacy name lookup must still work"
