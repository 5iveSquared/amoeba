"""Tenant-scoped product, price, and category operations."""

from dataclasses import dataclass
import re
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.products import (
    CollectionCreate,
    CollectionRef,
    CollectionSummary,
    LedgerAccountRef,
    ProductArchive,
    ProductCreate,
    ProductDetail,
    ProductImageRead,
    ProductPatch,
    ProductPrice,
    ProductSummary,
    TaxCodeRef,
)
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.document_numbers import allocate_document_number
from amoeba_api.services.idempotency import (
    IdempotencyDisposition,
    begin_idempotent_request,
    complete_idempotent_request,
)


@dataclass(frozen=True)
class ProductListPage:
    items: list[ProductSummary]
    has_more: bool


PRODUCT_LIST_SQL = text(
    """
    SELECT
        p.id, p.product_type, p.name, p.sku, p.status, p.version,
        p.source_metadata <> '{}'::jsonb AS is_imported,
        CASE WHEN fo.content_type LIKE 'image/%'
             THEN '/v1/public/images/' || fo.id
             ELSE NULL END AS main_image_url
    FROM amoeba.products AS p
    LEFT JOIN amoeba.product_media AS pm
           ON pm.product_id = p.id AND pm.business_id = p.business_id
          AND pm.media_type = 'main_image' AND pm.archived_at IS NULL
    LEFT JOIN amoeba.file_objects AS fo
           ON fo.id = pm.file_object_id AND fo.business_id = p.business_id
          AND fo.archived_at IS NULL
    WHERE p.business_id = :business_id
      AND p.archived_at IS NULL
      AND (
          CAST(:search AS text) IS NULL
          OR p.name ILIKE '%' || :search || '%'
          OR p.sku ILIKE '%' || :search || '%'
      )
      AND (
          CAST(:cursor_name AS text) IS NULL
          OR (p.name, p.id) > (:cursor_name, CAST(:cursor_product_id AS uuid))
      )
    ORDER BY p.name, p.id
    LIMIT :fetch_limit
    """
)

PRODUCT_ROW_SQL = text(
    """
    SELECT
        id, product_type, name, description, sku, status, version,
        sales_enabled, purchase_enabled, income_account_id, expense_account_id,
        default_tax_code_id,
        source_metadata <> '{}'::jsonb AS is_imported
    FROM amoeba.products
    WHERE business_id = :business_id
      AND id = :product_id
      AND archived_at IS NULL
    """
)

PRODUCT_COLLECTIONS_SQL = text(
    """
    SELECT c.id, c.name
    FROM amoeba.collection_products AS cp
    JOIN amoeba.collections AS c
      ON c.business_id = cp.business_id AND c.id = cp.collection_id
    WHERE cp.business_id = :business_id
      AND cp.product_id = :product_id
      AND c.archived_at IS NULL
    ORDER BY cp.position, c.name
    """
)

PRODUCT_PRICES_SQL = text(
    """
    SELECT id, currency, amount, price_type, version
    FROM amoeba.product_prices
    WHERE business_id = :business_id
      AND product_id = :product_id
      AND archived_at IS NULL
    ORDER BY currency, price_type
    """
)


def _not_found() -> ApplicationError:
    return ApplicationError(
        status_code=404,
        problem_type="product-not-found",
        title="Product not found",
        detail="The requested product is not available in this business.",
    )


def _imported_read_only() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        problem_type="imported-product-read-only",
        title="Imported product is read-only",
        detail="Imported products are read-only and cannot be changed in UAT.",
    )


def _version_conflict() -> ApplicationError:
    return ApplicationError(
        status_code=409,
        problem_type="product-version-conflict",
        title="Product version conflict",
        detail="The product was changed by another request. Refresh and try again.",
    )


def _reference_not_found(field: str, detail: str) -> ApplicationError:
    return ApplicationError(
        status_code=404,
        problem_type="reference-not-found",
        title="Reference not found",
        detail=detail,
        errors=[{"location": ["body", field], "message": detail, "type": "value_error.not_found"}],
    )


def _sku_conflict() -> ApplicationError:
    detail = "This SKU is already used by another product in this business."
    return ApplicationError(
        status_code=409,
        problem_type="sku-conflict",
        title="SKU already in use",
        detail=detail,
        errors=[{"location": ["body", "sku"], "message": detail, "type": "value_error.conflict"}],
    )


def _is_sku_conflict(error: IntegrityError) -> bool:
    return "products_sku_active_uidx" in str(error.orig)


def _summary(row: dict, *, can_write: bool = True) -> ProductSummary:
    return ProductSummary(
        id=row["id"],
        product_type=row["product_type"],
        name=row["name"],
        sku=row["sku"],
        status=row["status"],
        version=row["version"],
        is_imported=row["is_imported"],
        can_edit=can_write and not row["is_imported"],
        main_image_url=row.get("main_image_url"),
    )


async def list_products(
    session: AsyncSession,
    *,
    business_id: UUID,
    search: str | None = None,
    can_write: bool = True,
    cursor: tuple[str, UUID] | None = None,
    limit: int = 100,
) -> ProductListPage:
    if not 1 <= limit <= 100:
        raise ValueError("Product list limit must be between 1 and 100.")
    result = await session.execute(
        PRODUCT_LIST_SQL,
        {
            "business_id": business_id,
            "search": search,
            "cursor_name": cursor[0] if cursor is not None else None,
            "cursor_product_id": cursor[1] if cursor is not None else None,
            "fetch_limit": limit + 1,
        },
    )
    items = [_summary(dict(row), can_write=can_write) for row in result.mappings().all()]
    return ProductListPage(items=items[:limit], has_more=len(items) > limit)


async def get_product_detail(
    session: AsyncSession,
    *,
    business_id: UUID,
    product_id: UUID,
    can_write: bool = True,
) -> ProductDetail:
    row = (
        await session.execute(
            PRODUCT_ROW_SQL, {"business_id": business_id, "product_id": product_id}
        )
    ).mappings().one_or_none()
    if row is None:
        raise _not_found()
    summary = _summary(dict(row), can_write=can_write)
    collections = (
        await session.execute(
            PRODUCT_COLLECTIONS_SQL,
            {"business_id": business_id, "product_id": product_id},
        )
    ).mappings().all()
    prices = (
        await session.execute(
            PRODUCT_PRICES_SQL, {"business_id": business_id, "product_id": product_id}
        )
    ).mappings().all()
    income_account = await _ledger_account_ref(session, business_id, row["income_account_id"])
    expense_account = await _ledger_account_ref(session, business_id, row["expense_account_id"])
    tax_code = await _tax_code_ref(session, business_id, row["default_tax_code_id"])
    image_rows = (
        await session.execute(
            text("""
                SELECT pm.id, pm.file_object_id, pm.media_type AS relationship,
                       fo.original_filename, fo.content_type, fo.size_bytes,
                       '/v1/businesses/' || pm.business_id || '/files/' || pm.file_object_id AS file_url,
                       CASE WHEN fo.content_type LIKE 'image/%'
                            THEN '/v1/public/images/' || pm.file_object_id
                            ELSE NULL END AS public_url
                FROM amoeba.product_media pm
                JOIN amoeba.file_objects fo ON fo.business_id = pm.business_id AND fo.id = pm.file_object_id
                WHERE pm.business_id = :business_id AND pm.product_id = :product_id
                  AND pm.archived_at IS NULL AND fo.archived_at IS NULL
                ORDER BY pm.position, pm.created_at
            """),
            {"business_id": business_id, "product_id": product_id},
        )
    ).mappings().all()
    return ProductDetail(
        **summary.model_dump(),
        description=row["description"],
        sales_enabled=row["sales_enabled"],
        purchase_enabled=row["purchase_enabled"],
        income_account_id=row["income_account_id"],
        expense_account_id=row["expense_account_id"],
        default_tax_code_id=row["default_tax_code_id"],
        income_account=income_account,
        expense_account=expense_account,
        default_tax_code=tax_code,
        collections=[CollectionRef.model_validate(dict(item)) for item in collections],
        prices=[ProductPrice.model_validate(dict(item)) for item in prices],
        images=[ProductImageRead.model_validate(dict(item)) for item in image_rows],
    )


async def _ledger_account_ref(
    session: AsyncSession, business_id: UUID, account_id: UUID | None
) -> LedgerAccountRef | None:
    if account_id is None:
        return None
    row = (
        await session.execute(
            text(
                """
                SELECT id, account_code, name FROM amoeba.ledger_accounts
                WHERE business_id = :business_id AND id = :account_id
                """
            ),
            {"business_id": business_id, "account_id": account_id},
        )
    ).mappings().one_or_none()
    return LedgerAccountRef.model_validate(dict(row)) if row is not None else None


async def _tax_code_ref(
    session: AsyncSession, business_id: UUID, tax_code_id: UUID | None
) -> TaxCodeRef | None:
    if tax_code_id is None:
        return None
    row = (
        await session.execute(
            text(
                """
                SELECT id, tax_code, name FROM amoeba.tax_codes
                WHERE business_id = :business_id AND id = :tax_code_id
                """
            ),
            {"business_id": business_id, "tax_code_id": tax_code_id},
        )
    ).mappings().one_or_none()
    return TaxCodeRef.model_validate(dict(row)) if row is not None else None


async def _append_product_audit(
    session: AsyncSession,
    *,
    business_id: UUID,
    principal: Principal,
    action_key: str,
    product: ProductDetail,
    before_state: dict | None,
    request_id: str,
) -> None:
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key=action_key,
        resource_type="product",
        resource_id=product.id,
        before_state=before_state,
        after_state=product.model_dump(mode="json"),
        request_id=request_id,
    )


async def _default_accounts(session: AsyncSession, business_id: UUID) -> dict[str, str]:
    row = (
        await session.execute(
            text(
                """
                SELECT settings
                FROM amoeba.business_settings
                WHERE business_id = :business_id
                  AND namespace = 'default_accounts'
                  AND archived_at IS NULL
                """
            ),
            {"business_id": business_id},
        )
    ).mappings().one_or_none()
    return dict(row["settings"]) if row is not None else {}


async def _resolve_account(
    session: AsyncSession,
    *,
    business_id: UUID,
    account_id: UUID | None,
    field: str,
) -> UUID | None:
    """Validate an explicitly chosen account belongs to the tenant."""
    if account_id is None:
        return None
    exists = (
        await session.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM amoeba.ledger_accounts
                    WHERE business_id = :business_id AND id = :account_id
                      AND archived_at IS NULL
                )
                """
            ),
            {"business_id": business_id, "account_id": account_id},
        )
    ).scalar_one()
    if not exists:
        raise _reference_not_found(field, "The selected ledger account was not found.")
    return account_id


async def _resolve_gl_accounts(
    session: AsyncSession,
    *,
    business_id: UUID,
    product_type: str,
    income_account_id: UUID | None,
    expense_account_id: UUID | None,
) -> tuple[UUID | None, UUID | None]:
    """Validate explicit account choices, or fall back to the business's
    configured default income/expense accounts for the product type."""
    resolved_income = await _resolve_account(
        session, business_id=business_id, account_id=income_account_id, field="income_account_id"
    )
    resolved_expense = await _resolve_account(
        session, business_id=business_id, account_id=expense_account_id, field="expense_account_id"
    )
    if resolved_income is not None and resolved_expense is not None:
        return resolved_income, resolved_expense

    defaults = await _default_accounts(session, business_id)
    if resolved_income is None:
        default_key = (
            "product_income_account_id" if product_type == "product" else "service_income_account_id"
        )
        default_value = defaults.get(default_key)
        resolved_income = UUID(default_value) if default_value else None
    if resolved_expense is None and product_type == "product":
        default_value = defaults.get("product_expense_account_id")
        resolved_expense = UUID(default_value) if default_value else None
    return resolved_income, resolved_expense


async def _validate_tax_code(
    session: AsyncSession, *, business_id: UUID, tax_code_id: UUID | None
) -> UUID | None:
    if tax_code_id is None:
        return None
    exists = (
        await session.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM amoeba.tax_codes
                    WHERE business_id = :business_id AND id = :tax_code_id
                      AND archived_at IS NULL
                )
                """
            ),
            {"business_id": business_id, "tax_code_id": tax_code_id},
        )
    ).scalar_one()
    if not exists:
        raise _reference_not_found(
            "default_tax_code_id", "The selected tax code was not found."
        )
    return tax_code_id


async def _validate_collections(
    session: AsyncSession, *, business_id: UUID, collection_ids: list[UUID]
) -> list[UUID]:
    if not collection_ids:
        return []
    result = await session.execute(
        text(
            """
            SELECT id FROM amoeba.collections
            WHERE business_id = :business_id AND id = ANY(:collection_ids)
              AND archived_at IS NULL
            """
        ),
        {"business_id": business_id, "collection_ids": collection_ids},
    )
    found = {row[0] for row in result.all()}
    missing = [str(item) for item in collection_ids if item not in found]
    if missing:
        raise _reference_not_found(
            "collection_ids", f"One or more categories were not found: {', '.join(missing)}."
        )
    return collection_ids


async def _replace_collections(
    session: AsyncSession, *, business_id: UUID, product_id: UUID, collection_ids: list[UUID]
) -> None:
    await session.execute(
        text(
            """
            DELETE FROM amoeba.collection_products
            WHERE business_id = :business_id AND product_id = :product_id
            """
        ),
        {"business_id": business_id, "product_id": product_id},
    )
    for position, collection_id in enumerate(collection_ids):
        await session.execute(
            text(
                """
                INSERT INTO amoeba.collection_products (
                    business_id, collection_id, product_id, position
                ) VALUES (:business_id, :collection_id, :product_id, :position)
                """
            ),
            {
                "business_id": business_id,
                "collection_id": collection_id,
                "product_id": product_id,
                "position": position,
            },
        )


async def _replace_prices(
    session: AsyncSession, *, business_id: UUID, product_id: UUID, prices
) -> None:
    await session.execute(
        text(
            """
            UPDATE amoeba.product_prices
            SET archived_at = now(), version = version + 1
            WHERE business_id = :business_id AND product_id = :product_id
              AND archived_at IS NULL
            """
        ),
        {"business_id": business_id, "product_id": product_id},
    )
    for price in prices:
        await session.execute(
            text(
                """
                INSERT INTO amoeba.product_prices (
                    business_id, product_id, currency, amount, price_type
                ) VALUES (:business_id, :product_id, :currency, :amount, :price_type)
                """
            ),
            {
                "business_id": business_id,
                "product_id": product_id,
                "currency": price.currency,
                "amount": price.amount,
                "price_type": price.price_type,
            },
        )


async def create_product(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    payload: ProductCreate,
    idempotency_key: str,
    principal: Principal,
    request_id: str,
) -> tuple[int, dict]:
    """Create one product/service and its prices/categories without committing."""
    business_id = access.business.id
    request_body = payload.model_dump(mode="json", exclude_none=True)
    state = await begin_idempotent_request(
        session,
        business_id=business_id,
        scope="product.create",
        idempotency_key=idempotency_key,
        request_body=request_body,
    )
    if state.disposition is IdempotencyDisposition.REPLAY:
        return state.status_code or 201, state.response_body or {}
    if state.disposition is IdempotencyDisposition.IN_PROGRESS:
        raise ApplicationError(
            status_code=409,
            problem_type="idempotency-in-progress",
            title="Idempotency request is in progress",
            detail="An incomplete committed request requires explicit recovery.",
        )

    income_account_id, expense_account_id = await _resolve_gl_accounts(
        session,
        business_id=business_id,
        product_type=payload.product_type,
        income_account_id=payload.income_account_id,
        expense_account_id=payload.expense_account_id,
    )
    tax_code_id = await _validate_tax_code(
        session, business_id=business_id, tax_code_id=payload.default_tax_code_id
    )
    collection_ids = await _validate_collections(
        session, business_id=business_id, collection_ids=payload.collection_ids
    )
    sku = payload.sku or await allocate_document_number(
        session, business_id=business_id, sequence_key="products", prefix="SKU-"
    )

    try:
        async with session.begin_nested():
            product_id = (
                await session.execute(
                    text(
                        """
                        INSERT INTO amoeba.products (
                            business_id, product_type, name, description, sku, status,
                            sales_enabled, purchase_enabled, income_account_id,
                            expense_account_id, default_tax_code_id, created_by_user_id
                        )
                        VALUES (
                            :business_id, :product_type, :name, :description, :sku, :status,
                            :sales_enabled, :purchase_enabled, :income_account_id,
                            :expense_account_id, :default_tax_code_id, :created_by_user_id
                        )
                        RETURNING id
                        """
                    ),
                    {
                        "business_id": business_id,
                        "product_type": payload.product_type,
                        "name": payload.name,
                        "description": payload.description,
                        "sku": sku,
                        "status": payload.status,
                        "sales_enabled": payload.sales_enabled,
                        "purchase_enabled": payload.purchase_enabled,
                        "income_account_id": income_account_id,
                        "expense_account_id": expense_account_id,
                        "default_tax_code_id": tax_code_id,
                        "created_by_user_id": principal.profile_id,
                    },
                )
            ).scalar_one()
    except IntegrityError as error:
        if _is_sku_conflict(error):
            raise _sku_conflict() from error
        raise

    if collection_ids:
        await _replace_collections(
            session, business_id=business_id, product_id=product_id, collection_ids=collection_ids
        )
    if payload.prices:
        await _replace_prices(
            session, business_id=business_id, product_id=product_id, prices=payload.prices
        )

    product = await get_product_detail(session, business_id=business_id, product_id=product_id)
    response_body = {"data": product.model_dump(mode="json")}
    await _append_product_audit(
        session,
        business_id=business_id,
        principal=principal,
        action_key="product.created",
        product=product,
        before_state=None,
        request_id=request_id,
    )
    await complete_idempotent_request(
        session, state, status_code=201, response_body=response_body
    )
    return 201, response_body


async def update_product(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    product_id: UUID,
    payload: ProductPatch,
    principal: Principal,
    request_id: str,
) -> ProductDetail:
    business_id = access.business.id
    before = await get_product_detail(session, business_id=business_id, product_id=product_id)
    if not before.can_edit:
        raise _imported_read_only()

    income_account_id = before.income_account_id
    expense_account_id = before.expense_account_id
    if "income_account_id" in payload.model_fields_set or "expense_account_id" in payload.model_fields_set:
        income_account_id, expense_account_id = await _resolve_gl_accounts(
            session,
            business_id=business_id,
            product_type=before.product_type,
            income_account_id=(
                payload.income_account_id
                if "income_account_id" in payload.model_fields_set
                else before.income_account_id
            ),
            expense_account_id=(
                payload.expense_account_id
                if "expense_account_id" in payload.model_fields_set
                else before.expense_account_id
            ),
        )
    tax_code_id = before.default_tax_code_id
    if "default_tax_code_id" in payload.model_fields_set:
        tax_code_id = await _validate_tax_code(
            session, business_id=business_id, tax_code_id=payload.default_tax_code_id
        )
    collection_ids = (
        await _validate_collections(
            session, business_id=business_id, collection_ids=payload.collection_ids
        )
        if payload.collection_ids is not None
        else None
    )

    try:
        async with session.begin_nested():
            changed = await session.execute(
                text(
                    """
                    UPDATE amoeba.products
                    SET name = CASE WHEN :has_name THEN :name ELSE name END,
                        description = CASE WHEN :has_description THEN :description ELSE description END,
                        sku = CASE WHEN :has_sku THEN :sku ELSE sku END,
                        status = CASE WHEN :has_status THEN :status ELSE status END,
                        sales_enabled = CASE WHEN :has_sales_enabled THEN :sales_enabled ELSE sales_enabled END,
                        purchase_enabled = CASE WHEN :has_purchase_enabled THEN :purchase_enabled ELSE purchase_enabled END,
                        income_account_id = :income_account_id,
                        expense_account_id = :expense_account_id,
                        default_tax_code_id = :default_tax_code_id,
                        version = version + 1
                    WHERE business_id = :business_id
                      AND id = :product_id
                      AND version = :expected_version
                      AND source_metadata = '{}'::jsonb
                      AND archived_at IS NULL
                    """
                ),
                {
                    "business_id": business_id,
                    "product_id": product_id,
                    "expected_version": payload.expected_version,
                    "has_name": "name" in payload.model_fields_set,
                    "name": payload.name,
                    "has_description": "description" in payload.model_fields_set,
                    "description": payload.description,
                    "has_sku": "sku" in payload.model_fields_set,
                    "sku": payload.sku,
                    "has_status": "status" in payload.model_fields_set,
                    "status": payload.status,
                    "has_sales_enabled": "sales_enabled" in payload.model_fields_set,
                    "sales_enabled": payload.sales_enabled,
                    "has_purchase_enabled": "purchase_enabled" in payload.model_fields_set,
                    "purchase_enabled": payload.purchase_enabled,
                    "income_account_id": income_account_id,
                    "expense_account_id": expense_account_id,
                    "default_tax_code_id": tax_code_id,
                },
            )
    except IntegrityError as error:
        if _is_sku_conflict(error):
            raise _sku_conflict() from error
        raise
    if changed.rowcount != 1:
        raise _version_conflict()

    if collection_ids is not None:
        await _replace_collections(
            session, business_id=business_id, product_id=product_id, collection_ids=collection_ids
        )
    if payload.prices is not None:
        await _replace_prices(
            session, business_id=business_id, product_id=product_id, prices=payload.prices
        )

    product = await get_product_detail(session, business_id=business_id, product_id=product_id)
    await _append_product_audit(
        session,
        business_id=business_id,
        principal=principal,
        action_key="product.updated",
        product=product,
        before_state=before.model_dump(mode="json"),
        request_id=request_id,
    )
    return product


async def archive_product(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    product_id: UUID,
    payload: ProductArchive,
    principal: Principal,
    request_id: str,
) -> ProductDetail:
    business_id = access.business.id
    before = await get_product_detail(session, business_id=business_id, product_id=product_id)
    if not before.can_edit:
        raise _imported_read_only()
    updated = await session.execute(
        text(
            """
            UPDATE amoeba.products
            SET archived_at = now(), version = version + 1
            WHERE business_id = :business_id
              AND id = :product_id
              AND version = :expected_version
              AND source_metadata = '{}'::jsonb
              AND archived_at IS NULL
            """
        ),
        {
            "business_id": business_id,
            "product_id": product_id,
            "expected_version": payload.expected_version,
        },
    )
    if updated.rowcount != 1:
        raise _version_conflict()
    product = ProductDetail(
        **before.model_dump(exclude={"can_edit", "version"}),
        can_edit=False,
        version=before.version + 1,
    )
    await _append_product_audit(
        session,
        business_id=business_id,
        principal=principal,
        action_key="product.archived",
        product=product,
        before_state=before.model_dump(mode="json"),
        request_id=request_id,
    )
    return product


# --- Categories -----------------------------------------------------------


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "category"


async def list_collections(
    session: AsyncSession, *, business_id: UUID
) -> list[CollectionSummary]:
    result = await session.execute(
        text(
            """
            SELECT id, name, slug, status
            FROM amoeba.collections
            WHERE business_id = :business_id AND archived_at IS NULL
            ORDER BY name
            """
        ),
        {"business_id": business_id},
    )
    return [CollectionSummary.model_validate(dict(row)) for row in result.mappings().all()]


async def create_collection(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    payload: CollectionCreate,
    idempotency_key: str,
    principal: Principal,
    request_id: str,
) -> tuple[int, dict]:
    business_id = access.business.id
    request_body = payload.model_dump(mode="json", exclude_none=True)
    state = await begin_idempotent_request(
        session,
        business_id=business_id,
        scope="collection.create",
        idempotency_key=idempotency_key,
        request_body=request_body,
    )
    if state.disposition is IdempotencyDisposition.REPLAY:
        return state.status_code or 201, state.response_body or {}
    if state.disposition is IdempotencyDisposition.IN_PROGRESS:
        raise ApplicationError(
            status_code=409,
            problem_type="idempotency-in-progress",
            title="Idempotency request is in progress",
            detail="An incomplete committed request requires explicit recovery.",
        )

    base_slug = _slugify(payload.name)
    slug = base_slug
    for attempt in range(2, 50):
        collides = (
            await session.execute(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM amoeba.collections
                        WHERE business_id = :business_id AND slug = :slug
                          AND archived_at IS NULL
                    )
                    """
                ),
                {"business_id": business_id, "slug": slug},
            )
        ).scalar_one()
        if not collides:
            break
        slug = f"{base_slug}-{attempt}"

    collection_id = (
        await session.execute(
            text(
                """
                INSERT INTO amoeba.collections (business_id, name, slug, description, status)
                VALUES (:business_id, :name, :slug, :description, 'active')
                RETURNING id, name, slug, status
                """
            ),
            {
                "business_id": business_id,
                "name": payload.name,
                "slug": slug,
                "description": payload.description,
            },
        )
    ).mappings().one()
    collection = CollectionSummary.model_validate(dict(collection_id))
    response_body = {"data": collection.model_dump(mode="json")}
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="collection.created",
        resource_type="collection",
        resource_id=collection.id,
        before_state=None,
        after_state=collection.model_dump(mode="json"),
        request_id=request_id,
    )
    await complete_idempotent_request(
        session, state, status_code=201, response_body=response_body
    )
    return 201, response_body
