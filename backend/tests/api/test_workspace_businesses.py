from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from amoeba_api.auth.claims import Principal, TokenClaims
from amoeba_api.auth.dependencies import get_principal, get_token_claims
from amoeba_api.api.dependencies import establish_tenant_context
from amoeba_api.db.dependencies import get_session


PROFILE_ID = UUID("00000000-0000-0000-0000-000000000001")
AUTH_USER_ID = UUID("00000000-0000-0000-0000-000000000002")
FIRST_BUSINESS_ID = UUID("10000000-0000-0000-0000-000000000001")
SECOND_BUSINESS_ID = UUID("20000000-0000-0000-0000-000000000002")
INACTIVE_BUSINESS_ID = UUID("30000000-0000-0000-0000-000000000003")


PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="owner@example.com",
    display_name="Owner",
)


def _business_row(business_id: UUID, name: str, *, membership_id: UUID):
    return {
        "membership_id": membership_id,
        "id": business_id,
        "legal_name": f"{name} LLC",
        "display_name": name,
        "slug": name.lower().replace(" ", "-"),
        "business_type": "services",
        "country_code": "US",
        "timezone": "America/New_York",
        "base_currency": "USD",
        "status": "active",
    }


FIRST_BUSINESS = _business_row(
    FIRST_BUSINESS_ID,
    "First Business",
    membership_id=UUID("11000000-0000-0000-0000-000000000001"),
)
SECOND_BUSINESS = _business_row(
    SECOND_BUSINESS_ID,
    "Second Business",
    membership_id=UUID("22000000-0000-0000-0000-000000000002"),
)


class FakeMappings:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows

    def one_or_none(self):
        if not self.rows:
            return None
        assert len(self.rows) == 1
        return self.rows[0]


class FakeResult:
    def __init__(self, rows=(), scalar=None):
        self.rows = list(rows)
        self.scalar = scalar

    def mappings(self):
        return FakeMappings(self.rows)

    def scalar_one_or_none(self):
        return self.scalar


class ScriptedSession:
    def __init__(self, results):
        self.results = list(results)
        self.calls: list[tuple[str, dict | None]] = []

    async def execute(self, statement, parameters=None):
        self.calls.append((" ".join(str(statement).split()), parameters))
        assert self.results, f"Unexpected SQL: {statement}"
        return self.results.pop(0)


def _override_session(app, session: ScriptedSession) -> None:
    async def provide_session() -> AsyncIterator[ScriptedSession]:
        yield session

    app.dependency_overrides[get_session] = provide_session


def _client_with_principal(app, session: ScriptedSession) -> TestClient:
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL
    _override_session(app, session)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.asyncio
async def test_tenant_context_switches_subsequent_reads_to_the_rls_app_role():
    session = ScriptedSession([FakeResult(), FakeResult()])

    await establish_tenant_context(session, FIRST_BUSINESS_ID)

    assert len(session.calls) == 2
    assert "set_config('app.business_id', :business_id, true)" in session.calls[0][0]
    assert session.calls[0][1] == {"business_id": str(FIRST_BUSINESS_ID)}
    assert session.calls[1] == ("SET LOCAL ROLE amoeba_app", None)


@pytest.mark.parametrize(
    "path",
    [
        "/v1/me/businesses",
        "/v1/businesses",
        f"/v1/businesses/{FIRST_BUSINESS_ID}",
        "/v1/workspace/home?business_id=all",
    ],
)
def test_workspace_reads_reject_missing_bearer_token(test_client, path):
    response = test_client.get(path)

    assert response.status_code == 401
    assert response.headers["content-type"].startswith(
        "application/problem+json"
    )
    assert response.headers["www-authenticate"] == "Bearer"


def test_business_list_rejects_an_unadmitted_profile(app):
    session = ScriptedSession([FakeResult()])
    app.dependency_overrides[get_token_claims] = lambda: TokenClaims(
        subject=AUTH_USER_ID
    )
    _override_session(app, session)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/v1/businesses", headers={"Authorization": "Bearer test-token"}
        )

    assert response.status_code == 403
    assert response.headers["content-type"].startswith(
        "application/problem+json"
    )
    assert response.json()["type"].endswith("/amoeba-admission-required")


def test_me_businesses_returns_only_active_memberships(app):
    session = ScriptedSession([FakeResult([FIRST_BUSINESS])])

    with _client_with_principal(app, session) as client:
        response = client.get("/v1/me/businesses")

    assert response.status_code == 200
    assert response.json() == {
        "data": [
            {
                "membership_id": "11000000-0000-0000-0000-000000000001",
                "business": {
                    "id": str(FIRST_BUSINESS_ID),
                    "legal_name": "First Business LLC",
                    "display_name": "First Business",
                    "slug": "first-business",
                    "business_type": "services",
                    "country_code": "US",
                    "timezone": "America/New_York",
                    "base_currency": "USD",
                    "status": "active",
                },
            }
        ]
    }
    membership_sql = session.calls[0][0]
    assert "FROM amoeba.authorized_business_directory" in membership_sql
    assert "amoeba.business_memberships" not in membership_sql


def test_business_list_returns_authorized_businesses(app):
    session = ScriptedSession([FakeResult([FIRST_BUSINESS, SECOND_BUSINESS])])

    with _client_with_principal(app, session) as client:
        response = client.get("/v1/businesses")

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["data"]] == [
        str(FIRST_BUSINESS_ID),
        str(SECOND_BUSINESS_ID),
    ]


@pytest.mark.parametrize("_membership_state", ["missing", "inactive"])
def test_business_detail_hides_missing_or_inactive_membership(
    app, _membership_state
):
    session = ScriptedSession([FakeResult()])

    with _client_with_principal(app, session) as client:
        response = client.get(f"/v1/businesses/{INACTIVE_BUSINESS_ID}")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith(
        "application/problem+json"
    )
    assert response.json()["type"].endswith("/business-not-found")
    assert len(session.calls) == 1


def test_business_detail_authorizes_then_sets_transaction_local_tenant_context(app):
    session = ScriptedSession(
        [
            FakeResult([FIRST_BUSINESS]),
            FakeResult(),
            FakeResult(),
            FakeResult([FIRST_BUSINESS]),
        ]
    )

    with _client_with_principal(app, session) as client:
        response = client.get(f"/v1/businesses/{FIRST_BUSINESS_ID}")

    assert response.status_code == 200
    assert response.json()["data"]["id"] == str(FIRST_BUSINESS_ID)
    assert len(session.calls) == 4
    membership_sql, tenant_context_sql, tenant_role_sql, tenant_business_sql = [
        call[0] for call in session.calls
    ]
    assert "FROM amoeba.authorized_business_directory" in membership_sql
    assert session.calls[0][1] == {
        "user_id": PROFILE_ID,
        "business_id": FIRST_BUSINESS_ID,
    }
    assert (
        "set_config('app.business_id', :business_id, true)"
        in tenant_context_sql
    )
    assert tenant_role_sql == "SET LOCAL ROLE amoeba_app"
    assert "FROM amoeba.businesses" in tenant_business_sql
    assert session.calls[1][1] == {"business_id": str(FIRST_BUSINESS_ID)}


def test_business_detail_does_not_bypass_an_empty_tenant_scoped_read(app):
    session = ScriptedSession(
        [FakeResult([FIRST_BUSINESS]), FakeResult(), FakeResult(), FakeResult()]
    )

    with _client_with_principal(app, session) as client:
        response = client.get(f"/v1/businesses/{FIRST_BUSINESS_ID}")

    assert response.status_code == 404
    assert response.json()["type"].endswith("/business-not-found")


def test_cross_business_workspace_scope_is_denied_before_tenant_sql(app):
    session = ScriptedSession([FakeResult()])

    with _client_with_principal(app, session) as client:
        response = client.get(
            f"/v1/workspace/home?business_id={INACTIVE_BUSINESS_ID}"
        )

    assert response.status_code == 404
    assert response.json()["type"].endswith("/business-not-found")
    assert len(session.calls) == 1


def test_workspace_home_all_rolls_up_only_active_memberships(app):
    created_at = datetime(2026, 7, 31, 12, 0, tzinfo=UTC)
    first_metrics = {
        "product_count": 2,
        "order_count": 1,
        "open_invoice_count": 1,
        "pending_approval_count": 1,
    }
    second_metrics = {
        "product_count": 3,
        "order_count": 4,
        "open_invoice_count": 0,
        "pending_approval_count": 2,
    }
    recent_order = {
        "id": UUID("12000000-0000-0000-0000-000000000001"),
        "business_id": FIRST_BUSINESS_ID,
        "order_number": "ORD-100",
        "status": "draft",
        "order_date": created_at,
        "recency_at": created_at,
        "currency": "USD",
        "total": Decimal("125.50"),
    }
    pending_approval = {
        "id": UUID("13000000-0000-0000-0000-000000000001"),
        "business_id": FIRST_BUSINESS_ID,
        "resource_type": "invoice",
        "action_key": "send",
        "risk_level": "medium",
        "created_at": created_at,
    }
    activity = {
        "id": UUID("14000000-0000-0000-0000-000000000001"),
        "business_id": FIRST_BUSINESS_ID,
        "occurred_at": created_at,
        "actor_type": "user",
        "action_key": "order.created",
        "resource_type": "order",
        "risk_level": "low",
    }
    session = ScriptedSession(
        [
                FakeResult([FIRST_BUSINESS, SECOND_BUSINESS]),
                FakeResult(),
                FakeResult(),
                FakeResult([first_metrics]),
                FakeResult([recent_order]),
                FakeResult([pending_approval]),
                FakeResult([activity]),
                FakeResult(),
                FakeResult(),
                FakeResult([second_metrics]),
            FakeResult(),
            FakeResult(),
            FakeResult(),
            # The person's saved sidebar arrangement, read last. None: never arranged.
            FakeResult(),
        ]
    )

    with _client_with_principal(app, session) as client:
        response = client.get("/v1/workspace/home?business_id=all")

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["scope"] == {
        "business_id": "all",
        "business_count": 2,
    }
    assert payload["metrics"] == {
        "products": 5,
        "orders": 5,
        "open_invoices": 1,
        "pending_approvals": 3,
    }
    assert [item["id"] for item in payload["businesses"]] == [
        str(FIRST_BUSINESS_ID),
        str(SECOND_BUSINESS_ID),
    ]
    assert payload["recent_orders"][0]["total"] == "125.50"
    assert payload["pending_approvals"][0]["action_key"] == "send"
    assert payload["recent_activity"][0]["action_key"] == "order.created"
    context_calls = [
        call
        for call in session.calls
        if "set_config('app.business_id'" in call[0]
    ]
    assert [call[1] for call in context_calls] == [
        {"business_id": str(FIRST_BUSINESS_ID)},
        {"business_id": str(SECOND_BUSINESS_ID)},
    ]


def test_workspace_home_all_merges_orders_by_database_recency_key(app):
    recent_created_at = datetime(2026, 7, 31, 12, 0, tzinfo=UTC)
    old_order_date = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    undated_recent = {
        "id": UUID("12000000-0000-0000-0000-000000000001"),
        "business_id": FIRST_BUSINESS_ID,
        "order_number": "ORD-RECENT",
        "status": "draft",
        "order_date": None,
        "recency_at": recent_created_at,
        "currency": "USD",
        "total": Decimal("50.00"),
    }
    dated_old = {
        "id": UUID("22000000-0000-0000-0000-000000000002"),
        "business_id": SECOND_BUSINESS_ID,
        "order_number": "ORD-OLD",
        "status": "draft",
        "order_date": old_order_date,
        "recency_at": old_order_date,
        "currency": "USD",
        "total": Decimal("25.00"),
    }
    empty_metrics = {
        "product_count": 0,
        "order_count": 1,
        "open_invoice_count": 0,
        "pending_approval_count": 0,
    }
    session = ScriptedSession(
        [
                FakeResult([FIRST_BUSINESS, SECOND_BUSINESS]),
                FakeResult(),
                FakeResult(),
                FakeResult([empty_metrics]),
                FakeResult([undated_recent]),
                FakeResult(),
                FakeResult(),
                FakeResult(),
                FakeResult(),
                FakeResult([empty_metrics]),
            FakeResult([dated_old]),
            FakeResult(),
            FakeResult(),
            # The person's saved sidebar arrangement, read last. None: never arranged.
            FakeResult(),
        ]
    )

    with _client_with_principal(app, session) as client:
        response = client.get("/v1/workspace/home?business_id=all")

    assert response.status_code == 200
    orders = response.json()["data"]["recent_orders"]
    assert [order["order_number"] for order in orders] == [
        "ORD-RECENT",
        "ORD-OLD",
    ]
    assert all("recency_at" not in order for order in orders)


def test_workspace_invoices_all_returns_authorized_tenant_records(app):
    newer = datetime(2026, 7, 31, 12, 0, tzinfo=UTC)
    older = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    first_invoice = {
        "id": UUID("15000000-0000-0000-0000-000000000001"),
        "business_id": FIRST_BUSINESS_ID,
        "invoice_number": "INV-100",
        "customer_name": "Acme Corp",
        "status": "posted",
        "issue_date": date(2026, 7, 31),
        "due_date": date(2026, 8, 30),
        "currency": "USD",
        "total": Decimal("125.50"),
        "amount_paid": Decimal("25.50"),
        "amount_due": Decimal("100.00"),
        "recency_at": newer,
    }
    second_invoice = {
        "id": UUID("25000000-0000-0000-0000-000000000002"),
        "business_id": SECOND_BUSINESS_ID,
        "invoice_number": "INV-099",
        "customer_name": None,
        "status": "paid",
        "issue_date": date(2026, 7, 1),
        "due_date": None,
        "currency": "USD",
        "total": Decimal("50.00"),
        "amount_paid": Decimal("50.00"),
        "amount_due": Decimal("0.00"),
        "recency_at": older,
    }
    session = ScriptedSession(
        [
            FakeResult([FIRST_BUSINESS, SECOND_BUSINESS]),
            FakeResult(),
            FakeResult(),
            FakeResult([first_invoice]),
            FakeResult(),
            FakeResult(),
            FakeResult([second_invoice]),
        ]
    )

    with _client_with_principal(app, session) as client:
        response = client.get("/v1/workspace/invoices?business_id=all")

    assert response.status_code == 200
    invoices = response.json()["data"]
    assert [invoice["invoice_number"] for invoice in invoices] == [
        "INV-100",
        "INV-099",
    ]
    assert invoices[0] == {
        "id": "15000000-0000-0000-0000-000000000001",
        "business_id": str(FIRST_BUSINESS_ID),
        "business_name": "First Business",
        "invoice_number": "INV-100",
        "customer_name": "Acme Corp",
        "status": "posted",
        "issue_date": "2026-07-31",
        "due_date": "2026-08-30",
        "currency": "USD",
        "total": "125.50",
        "amount_paid": "25.50",
        "amount_due": "100.00",
    }
    assert "recency_at" not in invoices[0]
    invoice_queries = [
        call for call in session.calls if "FROM amoeba.invoices" in call[0]
    ]
    assert len(invoice_queries) == 2
    assert "LEFT JOIN amoeba.parties" in invoice_queries[0][0]
    assert "i.archived_at IS NULL" in invoice_queries[0][0]
    assert [call[1] for call in invoice_queries] == [
        {"business_id": FIRST_BUSINESS_ID},
        {"business_id": SECOND_BUSINESS_ID},
    ]
