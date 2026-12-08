from collections.abc import AsyncIterator, Iterator
from hashlib import sha256
import json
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
OTHER_BUSINESS_ID = UUID("20000000-0000-0000-0000-000000000002")
SECOND_BUSINESS_ID = UUID("70000000-0000-0000-0000-000000000007")
OTHER_PARTY_ID = UUID("30000000-0000-0000-0000-000000000003")
SECOND_PARTY_ID = UUID("60000000-0000-0000-0000-000000000006")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")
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


@pytest.fixture()
def client(clean_database) -> Iterator[TestClient]:
    with clean_database:
        with clean_database.cursor() as cursor:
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
                (SECOND_BUSINESS_ID, "Second Business", "second-business"),
                (OTHER_BUSINESS_ID, "Other Business", "other-business"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.businesses (
                        id, legal_name, display_name, slug, status
                    ) VALUES (%s, %s, %s, %s, 'active')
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
                ) VALUES
                    ('customers.write', 'crm', 'Create customers', 'medium'),
                    ('vendors.write', 'crm', 'Create vendors', 'medium')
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
                INSERT INTO amoeba.business_memberships (
                    business_id, user_id, status, joined_at
                ) VALUES (%s, %s, 'active', now())
                """,
                (SECOND_BUSINESS_ID, PROFILE_ID),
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
                SELECT %s, %s, id
                FROM amoeba.permissions
                WHERE permission_key IN ('customers.write', 'vendors.write')
                """,
                (UAT_ID, role_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                VALUES (%s, %s, 'organization', 'Other Tenant Party')
                """,
                (OTHER_PARTY_ID, OTHER_BUSINESS_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                VALUES (%s, %s, 'customer')
                """,
                (OTHER_BUSINESS_ID, OTHER_PARTY_ID),
            )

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


def _seed_party(
    client: TestClient,
    *,
    business_id: UUID,
    party_id: UUID,
    name: str,
    role: str,
    status: str = "active",
    imported: bool = False,
) -> None:
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.parties (
                    id, business_id, party_type, display_name, status, source_metadata
                ) VALUES (%s, %s, 'organization', %s, %s, %s::jsonb)
                """,
                (
                    party_id,
                    business_id,
                    name,
                    status,
                    '{"odoo_id":1}' if imported else "{}",
                ),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                VALUES (%s, %s, %s)
                """,
                (business_id, party_id, role),
            )

def test_create_vendor_writes_vendor_role_and_returns_detail(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "vendor-1"},
        json={
            "party_type": "organization",
            "display_name": "UAT Supply",
            "email": "ap@uat.test",
        },
    )

    assert response.status_code == 201
    body = response.json()["data"]
    assert body["roles"] == ["vendor"]
    assert body["contacts"] == [
        {
            "contact_type": "email",
            "value": "ap@uat.test",
            "is_primary": True,
        }
    ]
    assert body["is_imported"] is False
    assert body["can_edit"] is True


def test_customer_detail_hides_cross_tenant_id(client):
    response = client.get(f"/v1/businesses/{UAT_ID}/customers/{OTHER_PARTY_ID}")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["type"].endswith("/party-not-found")


def test_patch_requires_current_version_and_updates_a_uat_customer(client):
    created = client.post(
        f"/v1/businesses/{UAT_ID}/customers",
        headers={"Idempotency-Key": "customer-1"},
        json={"party_type": "person", "display_name": "First Name"},
    ).json()["data"]

    stale = client.patch(
        f"/v1/businesses/{UAT_ID}/customers/{created['id']}",
        json={"expected_version": 99, "display_name": "Wrong Version"},
    )
    updated = client.patch(
        f"/v1/businesses/{UAT_ID}/customers/{created['id']}",
        json={"expected_version": 1, "display_name": "Updated Name"},
    )

    assert stale.status_code == 409
    assert stale.headers["content-type"].startswith("application/problem+json")
    assert stale.json()["type"].endswith("/party-version-conflict")
    assert updated.status_code == 200
    assert updated.json()["data"]["display_name"] == "Updated Name"
    assert updated.json()["data"]["version"] == 2


def test_archiving_customer_keeps_a_dual_role_party_available_as_vendor(client):
    party_id = uuid4()
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                VALUES (%s, %s, 'organization', 'Dual Role')
                """,
                (party_id, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                VALUES (%s, %s, 'customer'), (%s, %s, 'vendor')
                """,
                (UAT_ID, party_id, UAT_ID, party_id),
            )

    archived = client.post(
        f"/v1/businesses/{UAT_ID}/customers/{party_id}/archive",
        json={"expected_version": 1},
    )
    vendor = client.get(f"/v1/businesses/{UAT_ID}/vendors/{party_id}")

    assert archived.status_code == 200
    assert archived.json()["data"]["roles"] == ["vendor"]
    assert client.get(f"/v1/businesses/{UAT_ID}/customers/{party_id}").status_code == 404
    assert vendor.status_code == 200
    assert vendor.json()["data"]["id"] == str(party_id)


def test_imported_customer_is_visible_but_read_only(client):
    party_id = uuid4()
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.parties (
                    id, business_id, party_type, display_name, source_metadata
                ) VALUES (%s, %s, 'organization', 'Imported Customer', '{"odoo_id":1}')
                """,
                (party_id, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                VALUES (%s, %s, 'customer')
                """,
                (UAT_ID, party_id),
            )

    detail = client.get(f"/v1/businesses/{UAT_ID}/customers/{party_id}")
    patch = client.patch(
        f"/v1/businesses/{UAT_ID}/customers/{party_id}",
        json={"expected_version": 1, "display_name": "Mutated"},
    )
    archive = client.post(
        f"/v1/businesses/{UAT_ID}/customers/{party_id}/archive",
        json={"expected_version": 1},
    )

    assert detail.status_code == 200
    assert detail.json()["data"]["is_imported"] is True
    assert detail.json()["data"]["can_edit"] is False
    assert patch.status_code == 409
    assert patch.json()["type"].endswith("/imported-party-read-only")
    assert archive.status_code == 409
    assert archive.json()["type"].endswith("/imported-party-read-only")


def test_vendor_create_replays_once_and_rejects_a_different_request(client):
    payload = {"party_type": "organization", "display_name": "Replay Supply", "email": "replay@uat.test"}
    first = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "replay-vendor"},
        json=payload,
    )
    replay = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "replay-vendor"},
        json=payload,
    )
    mismatch = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "replay-vendor"},
        json={"party_type": "organization", "display_name": "Different Supply", "email": "replay@uat.test"},
    )

    assert first.status_code == replay.status_code == 201
    assert first.json()["data"]["id"] == replay.json()["data"]["id"]
    assert mismatch.status_code == 409
    assert mismatch.json()["type"].endswith("/idempotency-conflict")


def test_vendor_create_requires_email(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "vendor-no-email"},
        json={"party_type": "organization", "display_name": "No Email Supply"},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["type"].endswith("/validation-error")
    assert any(error["location"] == ["body", "email"] for error in body["errors"])


def test_customer_create_does_not_require_email(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/customers",
        headers={"Idempotency-Key": "customer-no-email"},
        json={"party_type": "organization", "display_name": "No Email Customer"},
    )

    assert response.status_code == 201


def test_vendor_update_cannot_clear_email(client):
    created = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "vendor-with-email"},
        json={"party_type": "organization", "display_name": "Has Email Supply", "email": "has-email@uat.test"},
    ).json()["data"]

    response = client.patch(
        f"/v1/businesses/{UAT_ID}/vendors/{created['id']}",
        json={"expected_version": created["version"], "email": ""},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["type"].endswith("/validation-error")
    assert any(error["location"] == ["body", "email"] for error in body["errors"])


def test_workspace_vendors_only_include_authorized_businesses_and_support_cursor_search(
    client,
):
    _seed_party(
        client,
        business_id=UAT_ID,
        party_id=uuid4(),
        name="Shared Supply",
        role="vendor",
    )
    _seed_party(
        client,
        business_id=SECOND_BUSINESS_ID,
        party_id=SECOND_PARTY_ID,
        name="Shared Supply",
        role="vendor",
    )
    _seed_party(
        client,
        business_id=UAT_ID,
        party_id=uuid4(),
        name="Shared Supply",
        role="vendor",
    )
    _seed_party(
        client,
        business_id=OTHER_BUSINESS_ID,
        party_id=uuid4(),
        name="Shared Supply",
        role="vendor",
    )

    first = client.get(
        "/v1/workspace/vendors?business_id=all&search=supply&limit=1"
    )
    second = client.get(
        "/v1/workspace/vendors",
        params={
            "business_id": "all",
            "search": "supply",
            "limit": 1,
            "cursor": first.json()["meta"]["next_cursor"],
        },
    )
    third = client.get(
        "/v1/workspace/vendors",
        params={
            "business_id": "all",
            "search": "supply",
            "limit": 1,
            "cursor": second.json()["meta"]["next_cursor"],
        },
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert third.status_code == 200
    rows = first.json()["data"] + second.json()["data"] + third.json()["data"]
    assert {(row["business_id"], row["business_name"]) for row in rows} == {
        (str(UAT_ID), "Amoeba UAT"),
        (str(SECOND_BUSINESS_ID), "Second Business"),
    }
    assert all(row["display_name"].endswith("Supply") for row in rows)
    assert len({row["id"] for row in rows}) == 3
    assert first.json()["meta"]["next_cursor"]


def test_empty_address_patch_has_no_side_effect_for_parties_with_or_without_address(
    client,
):
    with_address = client.post(
        f"/v1/businesses/{UAT_ID}/customers",
        headers={"Idempotency-Key": "empty-address-with"},
        json={
            "party_type": "organization",
            "display_name": "With Address",
            "address": {"line1": "1 Main"},
        },
    ).json()["data"]
    without_address = client.post(
        f"/v1/businesses/{UAT_ID}/customers",
        headers={"Idempotency-Key": "empty-address-without"},
        json={"party_type": "organization", "display_name": "Without Address"},
    ).json()["data"]
    with client.app.state.test_database.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM amoeba.addresses WHERE business_id = %s", (UAT_ID,)
        )
        address_count_before = cursor.fetchone()[0]
        cursor.execute(
            "SELECT count(*) FROM amoeba.audit_events WHERE business_id = %s", (UAT_ID,)
        )
        audit_count_before = cursor.fetchone()[0]

    responses = [
        client.patch(
            f"/v1/businesses/{UAT_ID}/customers/{party['id']}",
            json={"expected_version": 1, "address": {}},
        )
        for party in (with_address, without_address)
    ]
    details = [
        client.get(f"/v1/businesses/{UAT_ID}/customers/{party['id']}")
        for party in (with_address, without_address)
    ]
    with client.app.state.test_database.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM amoeba.addresses WHERE business_id = %s", (UAT_ID,)
        )
        address_count_after = cursor.fetchone()[0]
        cursor.execute(
            "SELECT count(*) FROM amoeba.audit_events WHERE business_id = %s", (UAT_ID,)
        )
        audit_count_after = cursor.fetchone()[0]

    assert [response.status_code for response in responses] == [422, 422]
    assert [detail.json()["data"]["version"] for detail in details] == [1, 1]
    assert address_count_after == address_count_before
    assert audit_count_after == audit_count_before


def test_party_can_edit_requires_local_uat_marker_and_role_permission(client):
    _seed_party(
        client,
        business_id=SECOND_BUSINESS_ID,
        party_id=uuid4(),
        name="Non UAT Vendor",
        role="vendor",
    )
    uat_party_id = uuid4()
    _seed_party(
        client,
        business_id=UAT_ID,
        party_id=uat_party_id,
        name="No Permission Vendor",
        role="vendor",
    )
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                DELETE FROM amoeba.role_permissions
                WHERE business_id = %s
                  AND permission_id = (
                      SELECT id FROM amoeba.permissions WHERE permission_key = 'vendors.write'
                  )
                """,
                (UAT_ID,),
            )

    non_uat = client.get(f"/v1/businesses/{SECOND_BUSINESS_ID}/vendors")
    missing_permission = client.get(f"/v1/businesses/{UAT_ID}/vendors/{uat_party_id}")
    workspace = client.get("/v1/workspace/vendors?business_id=all")

    assert non_uat.status_code == missing_permission.status_code == workspace.status_code == 200
    assert non_uat.json()["data"][0]["can_edit"] is False
    assert missing_permission.json()["data"]["can_edit"] is False
    assert all(row["can_edit"] is False for row in workspace.json()["data"])


def test_workspace_paging_preserves_database_party_order_for_mixed_case_and_accents(
    client,
):
    party_ids = [uuid4(), uuid4(), uuid4()]
    for party_id, name in zip(
        party_ids,
        ("zebra Supply", "Alpha Supply", "Álpha Supply"),
        strict=True,
    ):
        _seed_party(
            client,
            business_id=UAT_ID,
            party_id=party_id,
            name=name,
            role="vendor",
        )
    concrete = client.get(f"/v1/businesses/{UAT_ID}/vendors?limit=100")
    workspace_pages = []
    cursor = None
    for _ in range(3):
        params = {"business_id": "all", "search": "Supply", "limit": 1}
        if cursor is not None:
            params["cursor"] = cursor
        response = client.get(
            "/v1/workspace/vendors",
            params=params,
        )
        workspace_pages.extend(response.json()["data"])
        cursor = response.json().get("meta", {}).get("next_cursor")

    concrete_ids = [row["id"] for row in concrete.json()["data"]]
    workspace_ids = [row["id"] for row in workspace_pages]
    assert workspace_ids == concrete_ids
    assert len(workspace_ids) == len(set(workspace_ids)) == 3


def test_concrete_customer_list_pages_past_one_hundred_rows_without_gaps(client):
    party_ids = [uuid4() for _ in range(101)]
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            for index, party_id in enumerate(party_ids):
                cursor.execute(
                    """
                    INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                    VALUES (%s, %s, 'organization', %s)
                    """,
                    (party_id, UAT_ID, f"Paged Customer {index:03d}"),
                )
                cursor.execute(
                    """
                    INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                    VALUES (%s, %s, 'customer')
                    """,
                    (UAT_ID, party_id),
                )

    first = client.get(f"/v1/businesses/{UAT_ID}/customers?limit=100")
    second = client.get(
        f"/v1/businesses/{UAT_ID}/customers",
        params={"limit": 100, "cursor": first.json()["meta"]["next_cursor"]},
    )

    first_ids = [row["id"] for row in first.json()["data"]]
    second_ids = [row["id"] for row in second.json()["data"]]
    assert first.status_code == second.status_code == 200
    assert len(first_ids) == 100
    assert len(second_ids) == 1
    assert set(first_ids + second_ids) == {str(party_id) for party_id in party_ids}
    assert not set(first_ids) & set(second_ids)


def test_party_create_route_rejects_a_caller_without_the_permission(client):
    """`customers.write` is what decides, and nothing else.

    The removed half of this test flipped `uat_business_id` and expected the
    write to be refused for being the wrong business. That gate is gone — it
    made every deployed environment read-only — so the surviving assertion is
    the one that was always doing the real work.
    """
    payload = {"party_type": "organization", "display_name": "Blocked Customer"}
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                DELETE FROM amoeba.role_permissions
                WHERE business_id = %s
                  AND permission_id = (
                      SELECT id FROM amoeba.permissions WHERE permission_key = 'customers.write'
                  )
                """,
                (UAT_ID,),
            )
    missing_permission = client.post(
        f"/v1/businesses/{UAT_ID}/customers",
        headers={"Idempotency-Key": "blocked-permission"},
        json=payload,
    )

    assert missing_permission.status_code == 403
    assert missing_permission.json()["type"].endswith("/permission-denied")


def test_party_create_rolls_back_when_audit_append_fails(client, monkeypatch):
    async def fail_audit(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr("amoeba_api.services.parties.append_audit_event", fail_audit)
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "audit-rollback"},
        json={"party_type": "organization", "display_name": "Rolled Back", "email": "rollback@uat.test"},
    )
    with client.app.state.test_database.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM amoeba.parties WHERE business_id = %s", (UAT_ID,)
        )
        party_count = cursor.fetchone()[0]
        cursor.execute(
            "SELECT count(*) FROM amoeba.idempotency_keys WHERE business_id = %s", (UAT_ID,)
        )
        idempotency_count = cursor.fetchone()[0]

    assert response.status_code == 500
    assert party_count == idempotency_count == 0


def test_customer_mutation_cannot_change_a_vendor_only_party(client):
    vendor = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "wrong-role-vendor"},
        json={"party_type": "organization", "display_name": "Vendor Only", "email": "vendor-only@uat.test"},
    ).json()["data"]
    response = client.patch(
        f"/v1/businesses/{UAT_ID}/customers/{vendor['id']}",
        json={"expected_version": 1, "display_name": "Wrong Role"},
    )

    assert response.status_code == 404
    assert client.get(f"/v1/businesses/{UAT_ID}/vendors/{vendor['id']}").json()["data"][
        "display_name"
    ] == "Vendor Only"


def test_stale_archive_and_server_owned_create_fields_are_rejected(client):
    party_id = uuid4()
    _seed_party(
        client,
        business_id=UAT_ID,
        party_id=party_id,
        name="Stale Archive",
        role="customer",
    )
    stale_archive = client.post(
        f"/v1/businesses/{UAT_ID}/customers/{party_id}/archive",
        json={"expected_version": 2},
    )
    server_owned = client.post(
        f"/v1/businesses/{UAT_ID}/customers",
        headers={"Idempotency-Key": "server-owned"},
        json={
            "party_type": "organization",
            "display_name": "Server Owned",
            "version": 99,
        },
    )

    assert stale_archive.status_code == 409
    assert stale_archive.json()["type"].endswith("/party-version-conflict")
    assert server_owned.status_code == 422
    assert client.get(f"/v1/businesses/{UAT_ID}/customers/{party_id}").status_code == 200


def test_workspace_party_list_rejects_an_unauthorized_business(client):
    response = client.get(
        f"/v1/workspace/customers?business_id={OTHER_BUSINESS_ID}"
    )

    assert response.status_code == 404
    assert response.json()["type"].endswith("/business-not-found")
    assert response.headers["content-type"].startswith("application/problem+json")


def test_in_progress_idempotency_key_rejects_before_any_party_mutation(client):
    payload = {"party_type": "organization", "display_name": "Blocked Supply", "email": "blocked@uat.test"}
    request_hash = sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).digest()
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.idempotency_keys (
                    business_id, scope, idempotency_key, request_hash, expires_at
                ) VALUES (%s, 'vendor.create', 'in-progress', %s, now() + interval '1 hour')
                """,
                (UAT_ID, request_hash),
            )

    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendors",
        headers={"Idempotency-Key": "in-progress"},
        json=payload,
    )
    with client.app.state.test_database.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM amoeba.parties WHERE business_id = %s",
            (UAT_ID,),
        )
        party_count = cursor.fetchone()[0]
        cursor.execute(
            "SELECT count(*) FROM amoeba.audit_events WHERE business_id = %s",
            (UAT_ID,),
        )
        audit_count = cursor.fetchone()[0]

    assert response.status_code == 409
    assert response.json()["type"].endswith("/idempotency-in-progress")
    assert party_count == 0
    assert audit_count == 0


def test_patch_rejects_nulls_without_a_version_or_audit_no_op(client):
    created = client.post(
        f"/v1/businesses/{UAT_ID}/customers",
        headers={"Idempotency-Key": "address-customer"},
        json={
            "party_type": "organization",
            "display_name": "Address Customer",
            "address": {"line1": "1 Main", "city": "Old City", "country_code": "US"},
        },
    ).json()["data"]
    partial = client.patch(
        f"/v1/businesses/{UAT_ID}/customers/{created['id']}",
        json={"expected_version": 1, "address": {"city": "New City"}},
    )
    with client.app.state.test_database.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM amoeba.audit_events WHERE business_id = %s",
            (UAT_ID,),
        )
        audit_count_before_null = cursor.fetchone()[0]
    null_patch = client.patch(
        f"/v1/businesses/{UAT_ID}/customers/{created['id']}",
        json={"expected_version": 2, "phone": None},
    )
    detail = client.get(f"/v1/businesses/{UAT_ID}/customers/{created['id']}")
    with client.app.state.test_database.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM amoeba.audit_events WHERE business_id = %s",
            (UAT_ID,),
        )
        audit_count_after_null = cursor.fetchone()[0]

    assert partial.status_code == 200
    assert partial.json()["data"]["address"] == {
        "line1": "1 Main",
        "city": "New City",
        "country_code": "US",
    }
    assert null_patch.status_code == 422
    assert detail.json()["data"]["version"] == 2
    assert audit_count_after_null == audit_count_before_null


def test_inactive_imported_customer_is_hidden_from_list_and_detail(client):
    party_id = uuid4()
    _seed_party(
        client,
        business_id=UAT_ID,
        party_id=party_id,
        name="Inactive Imported",
        role="customer",
        status="archived",
        imported=True,
    )

    listing = client.get(f"/v1/businesses/{UAT_ID}/customers")
    detail = client.get(f"/v1/businesses/{UAT_ID}/customers/{party_id}")

    assert listing.status_code == 200
    assert str(party_id) not in {row["id"] for row in listing.json()["data"]}
    assert detail.status_code == 404
