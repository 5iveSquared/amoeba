"""HTTP contracts for tenant-scoped local-UAT draft orders.

Each test names the production break it protects: omitted server calculation,
cross-tenant linkage, stale writes, and read-only imported records.
"""

import base64
from decimal import Decimal
import json
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.api.test_parties import PROFILE_ID, UAT_ID, client as client
from tests.api.test_mutation_services import database_engine as database_engine
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.commerce import DraftLineInput
from amoeba_api.schemas.orders import OrderPatch
from amoeba_api.api.v1.endpoints.orders import _decode_cursor
from amoeba_api.services.audit import append_audit_event as append_real_audit_event
from amoeba_api.services.orders import _resolve_tax_policies, get_order_detail


def _grant_order_write(client: TestClient) -> None:
    """Give the authenticated UAT membership the order mutation permission."""
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.permissions (
                    permission_key, module_key, description, risk_level
                ) VALUES ('orders.write', 'commerce', 'Create orders', 'medium')
                ON CONFLICT (permission_key) DO NOTHING
                """
            )
            cursor.execute(
                """
                INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id)
                SELECT membership.business_id, membership_role.role_id, permission.id
                FROM amoeba.business_memberships AS membership
                JOIN amoeba.membership_roles AS membership_role
                  ON membership_role.business_id = membership.business_id
                 AND membership_role.membership_id = membership.id
                JOIN amoeba.permissions AS permission
                  ON permission.permission_key = 'orders.write'
                WHERE membership.business_id = %s
                  AND membership.user_id = %s
                ON CONFLICT DO NOTHING
                """,
                (UAT_ID, PROFILE_ID),
            )


def _customer(client: TestClient, *, business_id: UUID = UAT_ID) -> UUID:
    party_id = uuid4()
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                VALUES (%s, %s, 'organization', 'Order Customer')
                """,
                (party_id, business_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                VALUES (%s, %s, 'customer')
                """,
                (business_id, party_id),
            )
    return party_id


def _create_payload(customer_id: UUID) -> dict:
    return {
        "customer_id": str(customer_id),
        "currency": "USD",
        "lines": [
            {
                "description": "Consulting",
                "quantity": "2",
                "unit_price": "75",
            }
        ],
    }


@pytest.mark.parametrize("field", ("customer_id", "currency", "lines"))
def test_order_patch_rejects_explicit_nulls_for_required_document_values(field):
    """Accepting a JSON null here would turn a patch into an invalid draft."""
    payload = {"expected_version": 1, field: None}

    with pytest.raises(ValidationError):
        OrderPatch.model_validate(payload)


def test_order_patch_allows_notes_null_only_to_clear_notes():
    """Notes null is the one supported clear operation, not a no-op."""
    patch = OrderPatch.model_validate({"expected_version": 1, "notes": None})

    assert patch.notes is None
    assert patch.model_fields_set == {"expected_version", "notes"}


def test_order_patch_requires_replacement_lines_when_changing_currency():
    """Changing a header currency without recalculation leaves retained lines inconsistent."""
    with pytest.raises(ValidationError):
        OrderPatch.model_validate({"expected_version": 1, "currency": "EUR"})


def test_workspace_cursor_rejects_an_offset_naive_timestamp():
    """A naive boundary would make keyset order depend on the server timezone."""
    raw = base64.urlsafe_b64encode(
        json.dumps(["2026-08-03T12:00:00", str(UAT_ID), str(uuid4())]).encode()
    ).decode()

    with pytest.raises(ApplicationError) as raised:
        _decode_cursor(raw)

    assert raised.value.status_code == 422
    assert raised.value.problem_type == "invalid-cursor"


class _TaxRows:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _TaxSession:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, _statement, _parameters):
        return _TaxRows(self.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("rate", (Decimal("-0.01"), Decimal("1E+1000")))
async def test_tax_resolution_translates_malformed_database_rates_to_problem_details(rate):
    """Invalid persisted tax data must fail closed rather than surface as a 500."""
    with pytest.raises(ApplicationError) as raised:
        await _resolve_tax_policies(
            _TaxSession([{"rate": rate, "price_included": False}]),
            business_id=UAT_ID,
            lines=[
                DraftLineInput(
                    description="Taxable service",
                    quantity="1",
                    unit_price="1",
                    tax_code_id=uuid4(),
                )
            ],
        )

    assert raised.value.status_code == 422
    assert raised.value.problem_type == "tax-policy-unresolved"


def test_create_order_calculates_server_totals_and_links_active_customer(client):
    """A missing calculation or customer role check would change this canonical draft."""
    _grant_order_write(client)
    customer_id = _customer(client)

    response = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "order-1"},
        json=_create_payload(customer_id),
    )

    assert response.status_code == 201
    body = response.json()["data"]
    assert body["order_number"] == "ORD-000001"
    assert body["customer"]["id"] == str(customer_id)
    assert body["subtotal"] == "150.000000"
    assert body["tax_total"] == "0.000000"
    assert body["total"] == "150.000000"
    assert body["status"] == "draft"
    assert body["can_edit"] is True
    assert [event["to_status"] for event in body["status_history"]] == ["draft"]


def test_create_order_replays_the_original_draft_for_same_idempotency_key(client):
    """Re-executing a POST for one key must not allocate a second order number."""
    _grant_order_write(client)
    payload = _create_payload(_customer(client))
    first = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "order-replay"},
        json=payload,
    )
    replay = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "order-replay"},
        json=payload,
    )

    assert first.status_code == replay.status_code == 201
    assert replay.json() == first.json()


def test_imported_order_cannot_be_patched(client):
    """Removing the import guard would allow local UAT to mutate source records."""
    _grant_order_write(client)
    customer_id = _customer(client)
    imported_id = uuid4()
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.orders (
                    id, business_id, order_number, customer_id, currency, source_metadata
                ) VALUES (%s, %s, 'IMPORTED-1', %s, 'USD', '{"odoo_id": 1}'::jsonb)
                """,
                (imported_id, UAT_ID, customer_id),
            )

    response = client.patch(
        f"/v1/businesses/{UAT_ID}/orders/{imported_id}",
        json={"expected_version": 1, "lines": _create_payload(customer_id)["lines"]},
    )

    assert response.status_code == 409
    assert response.json()["type"].endswith("/imported-order-read-only")


def test_patch_draft_replaces_lines_and_requires_current_version(client):
    """A stale update or retained removed line would produce an incorrect draft total."""
    _grant_order_write(client)
    customer_id = _customer(client)
    created = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "order-patch"},
        json=_create_payload(customer_id),
    ).json()["data"]

    stale = client.patch(
        f"/v1/businesses/{UAT_ID}/orders/{created['id']}",
        json={"expected_version": 99, "lines": _create_payload(customer_id)["lines"]},
    )
    updated = client.patch(
        f"/v1/businesses/{UAT_ID}/orders/{created['id']}",
        json={
            "expected_version": 1,
            "lines": [
                {
                    "description": "Replacement service",
                    "quantity": "3",
                    "unit_price": "10",
                }
            ],
        },
    )

    assert stale.status_code == 409
    assert stale.json()["type"].endswith("/order-version-conflict")
    assert updated.status_code == 200
    body = updated.json()["data"]
    assert body["version"] == 2
    assert body["total"] == "30.000000"
    assert [line["description"] for line in body["lines"]] == ["Replacement service"]


def test_order_detail_hides_a_cross_tenant_order(client):
    """Dropping tenant predicates must not disclose another business's order."""
    other_order_id = uuid4()
    other_business = UUID("20000000-0000-0000-0000-000000000002")
    customer_id = _customer(client, business_id=other_business)
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.orders (id, business_id, order_number, customer_id, currency)
                VALUES (%s, %s, 'OTHER-1', %s, 'USD')
                """,
                (other_order_id, other_business, customer_id),
            )

    response = client.get(f"/v1/businesses/{UAT_ID}/orders/{other_order_id}")

    assert response.status_code == 404
    assert response.json()["type"].endswith("/order-not-found")


def test_create_order_rejects_a_party_without_an_active_customer_role(client):
    """Removing the customer-role predicate would attach an invalid party to sales."""
    _grant_order_write(client)
    party_id = uuid4()
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                VALUES (%s, %s, 'organization', 'Not A Customer')
                """,
                (party_id, UAT_ID),
            )

    response = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "invalid-customer"},
        json=_create_payload(party_id),
    )

    assert response.status_code == 422
    assert response.json()["type"].endswith("/customer-not-found")


def test_archive_draft_makes_the_order_unavailable_to_reads(client):
    """Dropping the archive marker would leave an editable UAT draft visible."""
    _grant_order_write(client)
    customer_id = _customer(client)
    created = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "order-archive"},
        json=_create_payload(customer_id),
    ).json()["data"]

    archived = client.post(
        f"/v1/businesses/{UAT_ID}/orders/{created['id']}/archive",
        json={"expected_version": 1},
    )
    detail = client.get(f"/v1/businesses/{UAT_ID}/orders/{created['id']}")

    assert archived.status_code == 200
    assert archived.json()["data"]["can_edit"] is False
    assert detail.status_code == 404


def test_workspace_orders_are_paginated_and_only_include_authorized_businesses(client):
    """A missing cursor boundary or authorization filter leaks or duplicates rows."""
    _grant_order_write(client)
    customer_id = _customer(client)
    for key in ("workspace-1", "workspace-2"):
        assert client.post(
            f"/v1/businesses/{UAT_ID}/orders",
            headers={"Idempotency-Key": key},
            json=_create_payload(customer_id),
        ).status_code == 201

    first = client.get("/v1/workspace/orders?business_id=all&limit=1")
    second = client.get(
        "/v1/workspace/orders",
        params={
            "business_id": "all",
            "limit": 1,
            "cursor": first.json()["meta"]["next_cursor"],
        },
    )

    assert first.status_code == second.status_code == 200
    rows = first.json()["data"] + second.json()["data"]
    assert len(rows) == 2
    assert {row["business_id"] for row in rows} == {str(UAT_ID)}
    assert len({row["id"] for row in rows}) == 2


def _seed_order(client: TestClient, *, order_number: str, order_date: str) -> UUID:
    order_id = uuid4()
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.orders (
                    id, business_id, order_number, currency, order_date
                ) VALUES (%s, %s, %s, 'USD', %s::timestamptz)
                """,
                (order_id, UAT_ID, order_number, order_date),
            )
    return order_id


@pytest.mark.parametrize(
    "removal_sql",
    (
        "UPDATE amoeba.orders SET archived_at = now() WHERE id = %s",
        "DELETE FROM amoeba.orders WHERE id = %s",
    ),
)
def test_workspace_cursor_uses_tuple_keyset_when_the_anchor_disappears(
    client, removal_sql
):
    """An anchor lookup cursor would lose the next page when its row disappears."""
    _grant_order_write(client)
    order_ids = {
        _seed_order(
            client,
            order_number=f"TIE-{index}",
            order_date="2026-08-03T12:00:00Z",
        )
        for index in range(4)
    }

    first = client.get("/v1/workspace/orders?business_id=all&limit=2")
    boundary_id = UUID(first.json()["data"][-1]["id"])
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(removal_sql, (boundary_id,))
    second = client.get(
        "/v1/workspace/orders",
        params={
            "business_id": "all",
            "limit": 2,
            "cursor": first.json()["meta"]["next_cursor"],
        },
    )

    assert first.status_code == second.status_code == 200
    returned_ids = {UUID(row["id"]) for row in first.json()["data"] + second.json()["data"]}
    assert returned_ids == order_ids
    assert len(returned_ids) == len(first.json()["data"] + second.json()["data"])


def test_order_create_denies_a_caller_without_the_permission(client):
    """The permission is the whole gate now.

    This used to also assert that a non-UAT business was refused outright. That
    branch is gone: refusing every business but one made a deployed Amoeba
    read-only. What remains is the check that actually expresses intent — does
    this membership hold `orders.write` — and it still fails closed.
    """
    customer_id = _customer(client)

    missing_permission = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "no-order-permission"},
        json=_create_payload(customer_id),
    )

    assert missing_permission.status_code == 403
    assert missing_permission.json()["type"].endswith("/permission-denied")


def test_late_create_failure_rolls_back_order_lines_history_audit_idempotency_and_sequence(
    client, monkeypatch
):
    """A post-audit failure must leave no partial document state behind."""
    _grant_order_write(client)
    customer_id = _customer(client)

    audit_ids = []

    async def record_real_audit(*args, **kwargs):
        event_id = await append_real_audit_event(*args, **kwargs)
        audit_ids.append(event_id)
        return event_id

    async def fail_complete(*_args, **_kwargs):
        raise RuntimeError("idempotency completion unavailable")

    monkeypatch.setattr("amoeba_api.services.orders.append_audit_event", record_real_audit)
    monkeypatch.setattr(
        "amoeba_api.services.orders.complete_idempotent_request", fail_complete
    )
    failed = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "late-failure"},
        json=_create_payload(customer_id),
    )
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM amoeba.orders WHERE business_id = %s", (UAT_ID,))
            assert cursor.fetchone()[0] == 0
            cursor.execute("SELECT count(*) FROM amoeba.order_lines WHERE business_id = %s", (UAT_ID,))
            assert cursor.fetchone()[0] == 0
            cursor.execute("SELECT count(*) FROM amoeba.order_status_history WHERE business_id = %s", (UAT_ID,))
            assert cursor.fetchone()[0] == 0
            cursor.execute("SELECT count(*) FROM amoeba.audit_events WHERE business_id = %s", (UAT_ID,))
            assert cursor.fetchone()[0] == 0
            cursor.execute("SELECT count(*) FROM amoeba.idempotency_keys WHERE business_id = %s", (UAT_ID,))
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                """
                SELECT response_status, response_body
                FROM amoeba.idempotency_keys
                WHERE business_id = %s AND scope = 'order.create'
                """,
                (UAT_ID,),
            )
            assert cursor.fetchall() == []
            cursor.execute("SELECT count(*) FROM amoeba.business_sequences WHERE business_id = %s", (UAT_ID,))
            assert cursor.fetchone()[0] == 0

    assert failed.status_code == 500
    assert len(audit_ids) == 1


def test_order_patch_rejects_a_noop_without_bumping_version_or_auditing(client):
    """A no-op patch must not manufacture a new version or audit event."""
    _grant_order_write(client)
    customer_id = _customer(client)
    created = client.post(
        f"/v1/businesses/{UAT_ID}/orders",
        headers={"Idempotency-Key": "no-op-order"},
        json={**_create_payload(customer_id), "notes": "unchanged"},
    ).json()["data"]
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM amoeba.audit_events WHERE business_id = %s",
                (UAT_ID,),
            )
            audit_count = cursor.fetchone()[0]

    response = client.patch(
        f"/v1/businesses/{UAT_ID}/orders/{created['id']}",
        json={"expected_version": 1, "notes": "unchanged"},
    )
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute("SELECT version FROM amoeba.orders WHERE id = %s", (created["id"],))
            assert cursor.fetchone()[0] == 1
            cursor.execute(
                "SELECT count(*) FROM amoeba.audit_events WHERE business_id = %s",
                (UAT_ID,),
            )
            assert cursor.fetchone()[0] == audit_count

    assert response.status_code == 422
    assert response.json()["type"].endswith("/order-no-change")


@pytest.mark.asyncio
async def test_order_detail_holds_a_share_lock_while_reading_children(database_engine):
    """A concurrent PATCH cannot change the header during its detail snapshot."""
    order_id = uuid4()
    async with AsyncSession(database_engine) as setup:
        await setup.execute(
            text(
                """
                INSERT INTO amoeba.orders (id, business_id, order_number, currency)
                VALUES (:order_id, :business_id, 'LOCK-1', 'USD')
                """
            ),
            {"order_id": order_id, "business_id": UAT_ID},
        )
        await setup.commit()

    async with AsyncSession(database_engine) as reader:
        await get_order_detail(
            reader, business_id=UAT_ID, order_id=order_id, can_write=False
        )
        async with AsyncSession(database_engine) as writer:
            await writer.execute(text("SET LOCAL lock_timeout = '50ms'"))
            with pytest.raises(DBAPIError):
                await writer.execute(
                    text(
                        """
                        UPDATE amoeba.orders SET notes = 'would tear snapshot'
                        WHERE business_id = :business_id AND id = :order_id
                        """
                    ),
                    {"business_id": UAT_ID, "order_id": order_id},
                )
