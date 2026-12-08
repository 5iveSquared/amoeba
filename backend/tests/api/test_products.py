from collections.abc import AsyncIterator, Iterator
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
OTHER_PRODUCT_ID = UUID("30000000-0000-0000-0000-000000000003")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")
PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="operator@uat.test",
    display_name="UAT Operator",
)

PRODUCT_INCOME_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000006")
SERVICE_INCOME_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000007")
PRODUCT_EXPENSE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000008")
OTHER_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000009")
TAX_CODE_ID = UUID("70000000-0000-0000-0000-000000000007")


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
            for account_id, code, name, account_type, normal_balance in (
                (PRODUCT_INCOME_ACCOUNT_ID, "4000", "Product Sales", "income", "credit"),
                (SERVICE_INCOME_ACCOUNT_ID, "4100", "Service Revenue", "income", "credit"),
                (PRODUCT_EXPENSE_ACCOUNT_ID, "5000", "Cost of Goods Sold", "expense_direct_cost", "debit"),
                (OTHER_ACCOUNT_ID, "9999", "Unrelated Account", "expense", "debit"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.ledger_accounts (
                        id, business_id, account_code, name, account_type, normal_balance
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (account_id, UAT_ID, code, name, account_type, normal_balance),
                )
            cursor.execute(
                """
                INSERT INTO amoeba.business_settings (business_id, namespace, settings)
                VALUES (%s, 'default_accounts', %s::jsonb)
                """,
                (
                    UAT_ID,
                    json.dumps(
                        {
                            "product_income_account_id": str(PRODUCT_INCOME_ACCOUNT_ID),
                            "service_income_account_id": str(SERVICE_INCOME_ACCOUNT_ID),
                            "product_expense_account_id": str(PRODUCT_EXPENSE_ACCOUNT_ID),
                        }
                    ),
                ),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.tax_codes (id, business_id, tax_code, name, tax_type)
                VALUES (%s, %s, 'STANDARD', 'Standard Rate', 'sales')
                """,
                (TAX_CODE_ID, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.permissions (
                    permission_key, module_key, description, risk_level
                ) VALUES
                    ('products.write', 'catalog', 'Create products', 'medium'),
                    ('collections.write', 'catalog', 'Create categories', 'low')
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
                SELECT %s, %s, id
                FROM amoeba.permissions
                WHERE permission_key IN ('products.write', 'collections.write')
                """,
                (UAT_ID, role_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.products (id, business_id, product_type, name)
                VALUES (%s, %s, 'product', 'Other Tenant Product')
                """,
                (OTHER_PRODUCT_ID, OTHER_BUSINESS_ID),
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


def test_create_physical_product_defaults_to_product_gl_accounts(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-1"},
        json={"product_type": "product", "name": "Dining Table"},
    )

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["income_account_id"] == str(PRODUCT_INCOME_ACCOUNT_ID)
    assert data["expense_account_id"] == str(PRODUCT_EXPENSE_ACCOUNT_ID)
    assert data["income_account"] == {
        "id": str(PRODUCT_INCOME_ACCOUNT_ID),
        "account_code": "4000",
        "name": "Product Sales",
    }
    assert data["expense_account"] == {
        "id": str(PRODUCT_EXPENSE_ACCOUNT_ID),
        "account_code": "5000",
        "name": "Cost of Goods Sold",
    }


def test_create_service_defaults_to_service_income_account_only(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "service-1"},
        json={"product_type": "service", "name": "Design Consultation"},
    )

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["income_account_id"] == str(SERVICE_INCOME_ACCOUNT_ID)
    assert data.get("expense_account_id") is None


def test_create_product_honors_an_explicit_account_override(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-override"},
        json={
            "product_type": "product",
            "name": "Custom Table",
            "income_account_id": str(OTHER_ACCOUNT_ID),
        },
    )

    assert response.status_code == 201
    assert response.json()["data"]["income_account_id"] == str(OTHER_ACCOUNT_ID)


def test_create_product_rejects_a_cross_tenant_account(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-bad-account"},
        json={
            "product_type": "product",
            "name": "Bad Account Table",
            "income_account_id": str(uuid4()),
        },
    )

    assert response.status_code == 404
    assert response.json()["type"].endswith("/reference-not-found")


def test_create_product_with_categories_and_prices(client):
    category = client.post(
        f"/v1/businesses/{UAT_ID}/collections",
        headers={"Idempotency-Key": "category-1"},
        json={"name": "Furniture"},
    ).json()["data"]

    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-with-category"},
        json={
            "product_type": "product",
            "name": "Oak Table",
            "collection_ids": [category["id"]],
            "prices": [{"currency": "USD", "amount": "499.00", "price_type": "sale"}],
        },
    )

    assert response.status_code == 201
    data = response.json()["data"]
    assert [item["id"] for item in data["collections"]] == [category["id"]]
    assert data["prices"][0]["amount"] == "499.000000"
    assert data["prices"][0]["currency"] == "USD"


def test_create_product_rejects_an_unknown_category(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-bad-category"},
        json={
            "product_type": "product",
            "name": "Table",
            "collection_ids": [str(uuid4())],
        },
    )

    assert response.status_code == 404
    assert response.json()["type"].endswith("/reference-not-found")


def test_create_product_rejects_a_cross_tenant_tax_code(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-bad-tax"},
        json={
            "product_type": "product",
            "name": "Table",
            "default_tax_code_id": str(uuid4()),
        },
    )

    assert response.status_code == 404
    assert response.json()["type"].endswith("/reference-not-found")


def test_create_product_accepts_a_valid_tax_code(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-tax"},
        json={
            "product_type": "product",
            "name": "Table",
            "default_tax_code_id": str(TAX_CODE_ID),
        },
    )

    assert response.status_code == 201
    assert response.json()["data"]["default_tax_code_id"] == str(TAX_CODE_ID)


def test_patch_only_changes_provided_fields_and_keeps_gl_accounts(client):
    created = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-patch-base"},
        json={"product_type": "product", "name": "Chair"},
    ).json()["data"]

    response = client.patch(
        f"/v1/businesses/{UAT_ID}/products/{created['id']}",
        json={"expected_version": created["version"], "name": "Oak Chair"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["name"] == "Oak Chair"
    assert data["income_account_id"] == str(PRODUCT_INCOME_ACCOUNT_ID)
    assert data["version"] == created["version"] + 1


def test_patch_replaces_categories_and_prices(client):
    category_a = client.post(
        f"/v1/businesses/{UAT_ID}/collections",
        headers={"Idempotency-Key": "category-a"},
        json={"name": "Category A"},
    ).json()["data"]
    category_b = client.post(
        f"/v1/businesses/{UAT_ID}/collections",
        headers={"Idempotency-Key": "category-b"},
        json={"name": "Category B"},
    ).json()["data"]
    created = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-for-patch"},
        json={
            "product_type": "product",
            "name": "Desk",
            "collection_ids": [category_a["id"]],
            "prices": [{"currency": "USD", "amount": "100.00"}],
        },
    ).json()["data"]

    response = client.patch(
        f"/v1/businesses/{UAT_ID}/products/{created['id']}",
        json={
            "expected_version": created["version"],
            "collection_ids": [category_b["id"]],
            "prices": [{"currency": "USD", "amount": "150.00"}],
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert [item["id"] for item in data["collections"]] == [category_b["id"]]
    assert data["prices"][0]["amount"] == "150.000000"


def test_patch_rejects_a_stale_version(client):
    created = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-stale"},
        json={"product_type": "service", "name": "Consulting"},
    ).json()["data"]

    response = client.patch(
        f"/v1/businesses/{UAT_ID}/products/{created['id']}",
        json={"expected_version": created["version"] + 1, "name": "Renamed"},
    )

    assert response.status_code == 409
    assert response.json()["type"].endswith("/product-version-conflict")


def test_archive_makes_a_product_read_only(client):
    created = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "product-archive"},
        json={"product_type": "digital", "name": "Ebook"},
    ).json()["data"]

    response = client.post(
        f"/v1/businesses/{UAT_ID}/products/{created['id']}/archive",
        json={"expected_version": created["version"]},
    )

    assert response.status_code == 200
    detail = client.get(f"/v1/businesses/{UAT_ID}/products/{created['id']}")
    assert detail.status_code == 404


def test_cross_tenant_product_returns_not_found(client):
    response = client.get(f"/v1/businesses/{UAT_ID}/products/{OTHER_PRODUCT_ID}")

    assert response.status_code == 404


def test_workspace_products_are_tenant_scoped(client):
    client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "workspace-product"},
        json={"product_type": "product", "name": "Workspace Table"},
    )

    response = client.get("/v1/workspace/products?business_id=all&limit=50")

    assert response.status_code == 200
    names = {item["name"] for item in response.json()["data"]}
    assert "Workspace Table" in names
    assert "Other Tenant Product" not in names


def test_collection_create_generates_a_unique_slug_on_name_collision(client):
    first = client.post(
        f"/v1/businesses/{UAT_ID}/collections",
        headers={"Idempotency-Key": "slug-1"},
        json={"name": "Outdoor"},
    ).json()["data"]
    second = client.post(
        f"/v1/businesses/{UAT_ID}/collections",
        headers={"Idempotency-Key": "slug-2"},
        json={"name": "Outdoor"},
    ).json()["data"]

    assert first["slug"] == "outdoor"
    assert second["slug"] == "outdoor-2"


def test_create_product_without_a_sku_gets_an_auto_generated_one(client):
    first = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "auto-sku-1"},
        json={"product_type": "product", "name": "First Table"},
    ).json()["data"]
    second = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "auto-sku-2"},
        json={"product_type": "product", "name": "Second Table"},
    ).json()["data"]

    assert first["sku"] == "SKU-000001"
    assert second["sku"] == "SKU-000002"


def test_create_product_honors_an_explicit_sku(client):
    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "manual-sku"},
        json={"product_type": "product", "name": "Custom Table", "sku": "TABLE-01"},
    )

    assert response.status_code == 201
    assert response.json()["data"]["sku"] == "TABLE-01"


def test_create_product_rejects_a_duplicate_sku(client):
    client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "dup-sku-1"},
        json={"product_type": "product", "name": "Table One", "sku": "DUP-1"},
    )

    response = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "dup-sku-2"},
        json={"product_type": "product", "name": "Table Two", "sku": "DUP-1"},
    )

    assert response.status_code == 409
    body = response.json()
    assert body["type"].endswith("/sku-conflict")
    assert any(error["location"] == ["body", "sku"] for error in body["errors"])


def test_patch_can_edit_the_sku_and_rejects_a_duplicate(client):
    first = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "edit-sku-1"},
        json={"product_type": "product", "name": "Table One", "sku": "EDIT-1"},
    ).json()["data"]
    second = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "edit-sku-2"},
        json={"product_type": "product", "name": "Table Two", "sku": "EDIT-2"},
    ).json()["data"]

    renamed = client.patch(
        f"/v1/businesses/{UAT_ID}/products/{first['id']}",
        json={"expected_version": first["version"], "sku": "EDIT-1-RENAMED"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["data"]["sku"] == "EDIT-1-RENAMED"

    conflicting = client.patch(
        f"/v1/businesses/{UAT_ID}/products/{second['id']}",
        json={"expected_version": second["version"], "sku": "EDIT-1-RENAMED"},
    )
    assert conflicting.status_code == 409
    assert conflicting.json()["type"].endswith("/sku-conflict")


def test_patch_can_clear_the_sku(client):
    created = client.post(
        f"/v1/businesses/{UAT_ID}/products",
        headers={"Idempotency-Key": "clear-sku"},
        json={"product_type": "product", "name": "Table", "sku": "CLEAR-ME"},
    ).json()["data"]

    response = client.patch(
        f"/v1/businesses/{UAT_ID}/products/{created['id']}",
        json={"expected_version": created["version"], "sku": ""},
    )

    assert response.status_code == 200
    assert response.json()["data"].get("sku") is None
