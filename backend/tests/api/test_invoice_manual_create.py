"""Creating an invoice by hand, with no order behind it.

`POST /v1/businesses/{business_id}/invoices` used to require `order_id`, so the
only way to get an invoice was to confirm a sale order first. It now also
accepts a customer, a currency and its own lines.

What these tests pin down:

**The draft is a draft.** Creating it writes no journal entry, no tax
transaction and touches no period. `post_invoice` is still the only thing that
reaches the ledger, and it treats a hand-made draft exactly as it treats one
copied from an order.

**Money is the server's.** Line subtotals, per-line tax and the document totals
are calculated here from the quantity, the unit price and the rate in effect on
the issue date. A client cannot send a subtotal, a tax amount or a total at all.

**One tenant.** A customer, a product or a tax code belonging to another
business is not merely rejected late by a foreign key — it does not resolve.
"""

from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.main import create_app
from amoeba_api.schemas.invoices import InvoiceCreate
from amoeba_api.services.accounting_types import LedgerAccountType, normal_balance_for


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
OTHER_BUSINESS_ID = UUID("20000000-0000-0000-0000-000000000002")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")

CUSTOMER_ID = UUID("30000000-0000-0000-0000-000000000001")
#: A customer that exists, in the wrong business.
OTHER_CUSTOMER_ID = UUID("30000000-0000-0000-0000-000000000002")
#: A customer in this business with no `customer` role.
NON_CUSTOMER_ID = UUID("30000000-0000-0000-0000-000000000003")
#: A customer in this business whose party row is inactive.
INACTIVE_CUSTOMER_ID = UUID("30000000-0000-0000-0000-000000000004")

OUTPUT_TAX_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000031")

#: 8.25% output tax, with an output account, rate in effect across 2026.
CODE_SALES = UUID("90000000-0000-0000-0000-000000000011")
#: Output code whose only rate expired before 2026.
CODE_NO_RATE = UUID("90000000-0000-0000-0000-000000000012")
#: An output code in the *other* business.
CODE_OTHER_TENANT = UUID("90000000-0000-0000-0000-000000000013")

ISSUE_DATE = "2026-03-10"
DUE_DATE = "2026-04-09"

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
                INSERT INTO amoeba.business_settings (business_id, namespace, settings)
                VALUES (%s, 'environment', '{"kind":"uat"}'::jsonb)
                """,
                (UAT_ID,),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.permissions (
                    permission_key, module_key, description, risk_level
                ) VALUES ('invoices.write', 'commerce', 'Manage invoices', 'medium')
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
                """,
                (UAT_ID, role_id),
            )

            for party_id, business_id, name, status, role in (
                (CUSTOMER_ID, UAT_ID, "Northwind Trading", "active", "customer"),
                (OTHER_CUSTOMER_ID, OTHER_BUSINESS_ID, "Other Tenant Co", "active", "customer"),
                (NON_CUSTOMER_ID, UAT_ID, "Supplier Only", "active", "vendor"),
                (INACTIVE_CUSTOMER_ID, UAT_ID, "Former Client", "inactive", "customer"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.parties (
                        id, business_id, party_type, display_name, status
                    ) VALUES (%s, %s, 'organization', %s, %s)
                    """,
                    (party_id, business_id, name, status),
                )
                cursor.execute(
                    """
                    INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                    VALUES (%s, %s, %s)
                    """,
                    (business_id, party_id, role),
                )

            cursor.execute(
                """
                INSERT INTO amoeba.ledger_accounts (
                    id, business_id, account_code, name, account_type, normal_balance
                ) VALUES (%s, %s, '2200', 'Sales Tax Payable', %s, %s)
                """,
                (
                    OUTPUT_TAX_ACCOUNT_ID,
                    UAT_ID,
                    str(LedgerAccountType.LIABILITY_CURRENT),
                    normal_balance_for(LedgerAccountType.LIABILITY_CURRENT),
                ),
            )

            for code_id, business_id, code, output_account in (
                (CODE_SALES, UAT_ID, "ST-825", OUTPUT_TAX_ACCOUNT_ID),
                (CODE_NO_RATE, UAT_ID, "ST-OLD", OUTPUT_TAX_ACCOUNT_ID),
                (CODE_OTHER_TENANT, OTHER_BUSINESS_ID, "ST-OTHER", None),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.tax_codes (
                        id, business_id, tax_code, name, tax_type, direction,
                        recoverability_percent, output_tax_account_id
                    ) VALUES (%s, %s, %s, %s, 'sale', 'output', 0, %s)
                    """,
                    (code_id, business_id, code, code, output_account),
                )

            for code_id, business_id, rate, effective_from, effective_to in (
                (CODE_SALES, UAT_ID, "0.0825", "2026-01-01", None),
                (CODE_OTHER_TENANT, OTHER_BUSINESS_ID, "0.0825", "2026-01-01", None),
                # Expired long before the issue date under test.
                (CODE_NO_RATE, UAT_ID, "0.0700", "2019-01-01", "2020-12-31"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.tax_rates (
                        business_id, tax_code_id, name, rate, price_included,
                        effective_from, effective_to
                    ) VALUES (%s, %s, 'standard', %s, false, %s, %s)
                    """,
                    (business_id, code_id, rate, effective_from, effective_to),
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
    app.state.test_engine = engine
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


def _manual_payload(**overrides) -> dict:
    payload = {
        "customer_id": str(CUSTOMER_ID),
        "currency": "USD",
        "issue_date": ISSUE_DATE,
        "due_date": DUE_DATE,
        "lines": [
            {
                "description": "Consulting",
                "quantity": "3",
                "unit_price": "100.00",
                "tax_code_id": str(CODE_SALES),
            },
            {
                "description": "Shipping",
                "quantity": "1",
                "unit_price": "19.99",
            },
        ],
    }
    payload.update(overrides)
    return payload


def _post(client: TestClient, payload: dict, business_id: UUID = UAT_ID):
    return client.post(f"/v1/businesses/{business_id}/invoices", json=payload)


def _rows(client: TestClient, sql: str) -> list[tuple]:
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall()


# ── The happy path ────────────────────────────────────────────────────────────


def test_manual_invoice_creates_a_draft_with_server_computed_tax(client):
    """Tax is 8.25% of the taxed line only, and the totals are the sum."""
    response = _post(client, _manual_payload())

    assert response.status_code == 201, response.text
    body = response.json()["data"]
    assert body["invoice_number"] == "INV-000001"
    assert body["status"] == "draft"
    assert body["customer_id"] == str(CUSTOMER_ID)
    assert body["customer_name"] == "Northwind Trading"
    assert body["currency"] == "USD"
    assert body["issue_date"] == ISSUE_DATE
    assert body["due_date"] == DUE_DATE
    # No order behind it. `response_model_exclude_none` drops the key entirely.
    assert body.get("order_id") is None
    assert body.get("order_number") is None

    # 3 × 100.00 = 300.000000, taxed at 0.0825 → 24.750000. Shipping is untaxed.
    assert body["subtotal"] == "319.990000"
    assert body["tax_total"] == "24.750000"
    assert body["total"] == "344.740000"
    assert body["amount_paid"] == "0.000000"
    assert body["amount_due"] == "344.740000"

    lines = body["lines"]
    assert [line["line_number"] for line in lines] == [1, 2]
    assert lines[0]["subtotal"] == "300.000000"
    assert lines[0]["tax_amount"] == "24.750000"
    assert lines[0]["total"] == "324.750000"
    assert lines[1]["tax_amount"] == "0.000000"
    assert lines[1]["total"] == "19.990000"


def test_manual_invoice_defaults_the_issue_date_and_allows_no_due_date(client):
    response = _post(
        client,
        {
            "customer_id": str(CUSTOMER_ID),
            "currency": "USD",
            "lines": [{"description": "Retainer", "quantity": "1", "unit_price": "50"}],
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()["data"]
    assert body["issue_date"] is not None
    assert body.get("due_date") is None
    assert body["total"] == "50.000000"


def test_manual_invoice_is_a_draft_and_posts_nothing(client):
    """Creating is not posting: no journal entry, no tax transaction."""
    assert _post(client, _manual_payload()).status_code == 201

    assert _rows(client, "SELECT count(*) FROM amoeba.journal_entries") == [(0,)]
    assert _rows(client, "SELECT count(*) FROM amoeba.journal_lines") == [(0,)]
    assert _rows(client, "SELECT count(*) FROM amoeba.tax_transactions") == [(0,)]
    assert _rows(client, "SELECT count(*) FROM amoeba.tax_periods") == [(0,)]
    assert _rows(
        client, "SELECT status, journal_entry_id FROM amoeba.invoices"
    ) == [("draft", None)]


def test_manual_invoice_persists_the_line_tax_code_for_posting_to_route_by(client):
    """`post_invoice` routes each line's tax by its own code, so it must be stored."""
    assert _post(client, _manual_payload()).status_code == 201

    assert _rows(
        client,
        "SELECT line_number, tax_code_id, order_line_id FROM amoeba.invoice_lines "
        "ORDER BY line_number",
    ) == [(1, CODE_SALES, None), (2, None, None)]


def test_manual_invoices_take_successive_numbers_from_the_business_sequence(client):
    """Document numbers come from `business_sequences`, not from a count."""
    first = _post(client, _manual_payload())
    second = _post(client, _manual_payload())

    assert [first.json()["data"]["invoice_number"], second.json()["data"]["invoice_number"]] == [
        "INV-000001",
        "INV-000002",
    ]


def test_manual_invoice_writes_one_audit_event(client):
    assert _post(client, _manual_payload()).status_code == 201

    assert _rows(
        client,
        "SELECT action_key, resource_type FROM amoeba.audit_events",
    ) == [("invoice.created", "invoice")]


# ── Money stays the server's ──────────────────────────────────────────────────


@pytest.mark.parametrize("field", ("subtotal", "tax_amount", "total"))
def test_a_line_cannot_carry_client_supplied_money(client, field):
    """A client-sent figure would be a total nobody calculated."""
    payload = _manual_payload()
    payload["lines"][0][field] = "1.00"

    response = _post(client, payload)

    assert response.status_code == 422, response.text


@pytest.mark.parametrize("field", ("subtotal", "tax_total", "total", "amount_paid"))
def test_the_document_cannot_carry_client_supplied_totals(client, field):
    response = _post(client, _manual_payload(**{field: "1.00"}))

    assert response.status_code == 422, response.text


def test_a_line_discount_is_refused_rather_than_silently_dropped(client):
    """`amoeba.invoice_lines` has no discount column, so there is nowhere to put one."""
    payload = _manual_payload()
    payload["lines"][0]["discount_amount"] = "10.00"

    response = _post(client, payload)

    assert response.status_code == 422, response.text


# ── One tenant ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "customer_id",
    (OTHER_CUSTOMER_ID, NON_CUSTOMER_ID, INACTIVE_CUSTOMER_ID),
    ids=("other-tenant", "not-a-customer", "inactive"),
)
def test_the_customer_must_be_an_active_customer_of_this_business(client, customer_id):
    response = _post(client, _manual_payload(customer_id=str(customer_id)))

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("customer-not-found")
    assert _rows(client, "SELECT count(*) FROM amoeba.invoices") == [(0,)]


def test_a_tax_code_from_another_business_does_not_resolve(client):
    payload = _manual_payload()
    payload["lines"][0]["tax_code_id"] = str(CODE_OTHER_TENANT)

    response = _post(client, payload)

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("tax-policy-unresolved")
    assert _rows(client, "SELECT count(*) FROM amoeba.invoices") == [(0,)]


def test_a_tax_code_with_no_rate_in_effect_is_refused_before_anything_is_written(client):
    """Nothing exists yet to hold for review, so the form is told instead."""
    payload = _manual_payload()
    payload["lines"][0]["tax_code_id"] = str(CODE_NO_RATE)

    response = _post(client, payload)

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("tax-policy-unresolved")
    assert _rows(client, "SELECT count(*) FROM amoeba.invoices") == [(0,)]
    assert _rows(client, "SELECT count(*) FROM amoeba.accounting_review_items") == [(0,)]


def test_creating_in_an_unauthorized_business_is_not_found(client):
    response = _post(client, _manual_payload(), business_id=OTHER_BUSINESS_ID)

    assert response.status_code in (403, 404), response.text
    assert _rows(client, "SELECT count(*) FROM amoeba.invoices") == [(0,)]


def test_a_tax_code_that_resolves_is_offered_by_the_picker(client):
    """The picker lists only codes a line can actually be taxed under."""
    response = client.get(f"/v1/businesses/{UAT_ID}/tax-codes?direction=output")

    assert response.status_code == 200, response.text
    codes = response.json()["data"]
    # ST-OLD has no rate in effect; ST-OTHER belongs to the other business.
    assert [code["tax_code"] for code in codes] == ["ST-825"]
    assert codes[0]["id"] == str(CODE_SALES)
    assert codes[0]["direction"] == "output"


def test_the_picker_does_not_leak_another_business_tax_codes(client):
    response = client.get(f"/v1/businesses/{OTHER_BUSINESS_ID}/tax-codes")

    assert response.status_code in (403, 404), response.text


@pytest.mark.asyncio
async def test_invoice_writes_run_as_the_tenant_application_role(client):
    """RLS is only in force under `amoeba_app` with the tenant GUC set."""
    assert _post(client, _manual_payload()).status_code == 201

    async with AsyncSession(client.app.state.test_engine) as session:
        await session.execute(
            text("SELECT set_config('app.business_id', :b, true)"), {"b": str(UAT_ID)}
        )
        await session.execute(text("SET LOCAL ROLE amoeba_app"))
        # `SET LOCAL` outside a transaction is a silent no-op; prove it took.
        assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"

        visible = (await session.execute(
            text("SELECT count(*) FROM amoeba.invoices")
        )).scalar_one()
        assert visible == 1

        await session.execute(
            text("SELECT set_config('app.business_id', :b, true)"),
            {"b": str(OTHER_BUSINESS_ID)},
        )
        hidden = (await session.execute(
            text("SELECT count(*) FROM amoeba.invoices")
        )).scalar_one()
        assert hidden == 0
        await session.rollback()


# ── The payload contract, without a database ──────────────────────────────────


def test_order_sourced_creation_is_still_the_shape_it_was():
    """The from-order path must keep working with nothing but an order id."""
    payload = InvoiceCreate.model_validate({"order_id": str(uuid4())})

    assert payload.order_id is not None
    assert payload.customer_id is None
    assert payload.lines is None


@pytest.mark.parametrize("field", ("customer_id", "currency", "lines"))
def test_an_order_cannot_be_mixed_with_standalone_fields(field):
    """Sending both means the caller and the server disagree about the figures."""
    values = {
        "customer_id": str(uuid4()),
        "currency": "USD",
        "lines": [{"description": "x", "quantity": "1", "unit_price": "1"}],
    }

    with pytest.raises(ValidationError):
        InvoiceCreate.model_validate({"order_id": str(uuid4()), field: values[field]})


@pytest.mark.parametrize("missing", ("customer_id", "currency", "lines"))
def test_standalone_creation_requires_customer_currency_and_lines(missing):
    payload = {
        "customer_id": str(uuid4()),
        "currency": "USD",
        "lines": [{"description": "x", "quantity": "1", "unit_price": "1"}],
    }
    del payload[missing]

    with pytest.raises(ValidationError):
        InvoiceCreate.model_validate(payload)


def test_a_due_date_before_the_issue_date_is_rejected():
    with pytest.raises(ValidationError):
        InvoiceCreate.model_validate(
            {
                "customer_id": str(uuid4()),
                "currency": "USD",
                "issue_date": "2026-03-10",
                "due_date": "2026-03-09",
                "lines": [{"description": "x", "quantity": "1", "unit_price": "1"}],
            }
        )


@pytest.mark.parametrize(
    "line",
    (
        {"description": "   ", "quantity": "1", "unit_price": "1"},
        {"description": "x", "quantity": "0", "unit_price": "1"},
        {"description": "x", "quantity": "-1", "unit_price": "1"},
        {"description": "x", "quantity": "1", "unit_price": "-1"},
    ),
    ids=("blank-description", "zero-quantity", "negative-quantity", "negative-price"),
)
def test_a_line_must_describe_a_positive_quantity_of_something(line):
    with pytest.raises(ValidationError):
        InvoiceCreate.model_validate(
            {"customer_id": str(uuid4()), "currency": "USD", "lines": [line]}
        )


def test_at_least_one_line_is_required():
    with pytest.raises(ValidationError):
        InvoiceCreate.model_validate(
            {"customer_id": str(uuid4()), "currency": "USD", "lines": []}
        )
