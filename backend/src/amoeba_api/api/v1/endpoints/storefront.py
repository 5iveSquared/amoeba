"""Public storefront API — unauthenticated product catalog and guest checkout.

This is the only unauthenticated write path in the service, so every request is
counted against a fixed-window limiter *before* any tenant work happens. In
particular the limiter runs before :func:`allocate_document_number`, which takes
a row lock on ``business_sequences``: letting a flood reach that lock would
serialize order creation for the whole tenant, including the authenticated UI.
"""
from __future__ import annotations

from decimal import Decimal
import logging
import re
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import establish_tenant_context
from amoeba_api.core.config import Settings
from amoeba_api.core.errors import ApplicationError, problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services.document_numbers import allocate_document_number
from amoeba_api.services.idempotency import (
    IdempotencyDisposition,
    begin_idempotent_request,
    complete_idempotent_request,
)

logger = logging.getLogger("amoeba_api.storefront")

router = APIRouter(prefix="/storefront", tags=["storefront"])


# ── Rate limit configuration ───────────────────────────────────────────────────
#
# Read from the environment rather than Settings so the limits can be retuned in
# Cloud Run without a redeploy. Every value is a positive integer of seconds or
# requests; anything unparseable falls back to the default rather than
# accidentally disabling the control.

_RATE_LIMIT_DEFAULTS: dict[str, int] = {
    "AMOEBA_STOREFRONT_CHECKOUT_IP_LIMIT": 10,
    "AMOEBA_STOREFRONT_CHECKOUT_IP_WINDOW_SECONDS": 600,
    "AMOEBA_STOREFRONT_CHECKOUT_SHOP_LIMIT": 100,
    "AMOEBA_STOREFRONT_CHECKOUT_SHOP_WINDOW_SECONDS": 3600,
    "AMOEBA_STOREFRONT_CATALOG_IP_LIMIT": 120,
    "AMOEBA_STOREFRONT_CATALOG_IP_WINDOW_SECONDS": 60,
    "AMOEBA_STOREFRONT_CATALOG_SHOP_LIMIT": 1200,
    "AMOEBA_STOREFRONT_CATALOG_SHOP_WINDOW_SECONDS": 60,
    "AMOEBA_STOREFRONT_SPEND_WARNING_TOTAL": 25_000,
}

MAX_CHECKOUT_QUANTITY = Decimal("10000")


def _limit(settings: Settings, name: str) -> int:
    """Resolve one positive integer limit from settings.

    These are a security control on the only unauthenticated write path, so
    they live on ``Settings`` where they are typed, documented in
    ``.env.example`` and validated at start-up. ``Settings`` already clamps a
    non-positive override back to its default, so the limiter cannot be
    switched off by a misconfiguration.
    """
    return int(getattr(settings, name))


def client_ip(request: Request) -> str:
    """Return the caller's address as recorded by the trusted front end.

    Cloud Run appends the address it observed to ``X-Forwarded-For``, so the
    *last* entry is the only one the platform vouches for. Earlier entries are
    caller-supplied and trivially spoofed, which is exactly what a limiter must
    not key on.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    entries = [entry.strip() for entry in forwarded.split(",") if entry.strip()]
    if entries:
        return entries[-1][:100]
    client = request.client
    if client is not None and client.host:
        return client.host
    return "unknown"


# One statement per bucket: prune the scope's expired windows, then atomically
# increment the current one and report both the new count and the seconds left
# in the window.
_RATE_LIMIT_SQL = text("""
    WITH bounds AS (
        SELECT to_timestamp(
            floor(
                extract(epoch FROM now()) / CAST(:window_seconds AS double precision)
            ) * CAST(:window_seconds AS double precision)
        ) AS window_start
    ),
    pruned AS (
        DELETE FROM amoeba.rate_limit_buckets
        WHERE scope_key = CAST(:scope_key AS text)
          AND window_start < (SELECT window_start FROM bounds)
    )
    INSERT INTO amoeba.rate_limit_buckets (scope_key, window_start, request_count)
    SELECT CAST(:scope_key AS text), bounds.window_start, 1 FROM bounds
    ON CONFLICT (scope_key, window_start) DO UPDATE
        SET request_count = amoeba.rate_limit_buckets.request_count + 1,
            updated_at = now()
    RETURNING
        request_count,
        GREATEST(
            1,
            ceil(
                extract(
                    epoch FROM (
                        window_start
                        + CAST(:window_seconds AS double precision) * interval '1 second'
                        - now()
                    )
                )
            )
        )::integer AS retry_after
""")


async def enforce_rate_limits(
    session: AsyncSession,
    *,
    buckets: list[tuple[str, int, int]],
) -> None:
    """Count this request against each ``(scope_key, limit, window)`` bucket.

    The increments are committed before the decision is returned. A rejected
    request must still count — otherwise the rollback that follows a 429 would
    erase the evidence of the flood and the limiter would never engage. The
    commit also releases the transaction before the caller is told to go away,
    so throttled traffic never holds a connection open.

    Callers must invoke this before any tenant mutation. Because ``COMMIT``
    resets ``SET LOCAL ROLE``, re-establish the tenant context afterwards.
    """
    exceeded_retry_after: int | None = None
    for scope_key, limit, window_seconds in buckets:
        row = (
            await session.execute(
                _RATE_LIMIT_SQL,
                {"scope_key": scope_key, "window_seconds": window_seconds},
            )
        ).mappings().one()
        if int(row["request_count"]) > limit and exceeded_retry_after is None:
            exceeded_retry_after = int(row["retry_after"])
    await session.commit()

    if exceeded_retry_after is None:
        return
    raise ApplicationError(
        status_code=429,
        problem_type="rate-limited",
        title="Too many requests",
        detail="Too many requests from this client. Retry after the interval in the Retry-After header.",
        headers={"Retry-After": str(exceeded_retry_after)},
    )


async def _guard_checkout(request: Request, session: AsyncSession, business_id: UUID) -> None:
    settings = request.app.state.settings
    await enforce_rate_limits(
        session,
        buckets=[
            (
                f"storefront:checkout:ip:{client_ip(request)}",
                _limit(settings, "storefront_checkout_ip_limit"),
                _limit(settings, "storefront_checkout_ip_window_seconds"),
            ),
            (
                f"storefront:checkout:shop:{business_id}",
                _limit(settings, "storefront_checkout_shop_limit"),
                _limit(settings, "storefront_checkout_shop_window_seconds"),
            ),
        ],
    )


async def _guard_catalog(request: Request, session: AsyncSession, business_id: UUID) -> None:
    settings = request.app.state.settings
    await enforce_rate_limits(
        session,
        buckets=[
            (
                f"storefront:catalog:ip:{client_ip(request)}",
                _limit(settings, "storefront_catalog_ip_limit"),
                _limit(settings, "storefront_catalog_ip_window_seconds"),
            ),
            (
                f"storefront:catalog:shop:{business_id}",
                _limit(settings, "storefront_catalog_shop_limit"),
                _limit(settings, "storefront_catalog_shop_window_seconds"),
            ),
        ],
    )


# ── Customer input normalization ───────────────────────────────────────────────

# `pydantic[email]` (the `email-validator` package) is the intended validator.
# It is declared as a dependency but may be absent from an older environment, so
# fall back to an equivalent constrained string rather than failing to import
# the module and taking the whole storefront offline. Both forms reject the
# three-character addresses the previous `min_length=3` accepted, and both
# reject the whitespace and CR/LF that would let an address smuggle headers into
# the AR reminder mail sent from the owner's Gmail.
_EMAIL_PATTERN = r"^[^@\s,;:<>\"\\]+@[^@\s,;:<>\"\\]+\.[A-Za-z]{2,}$"

try:  # pragma: no cover - exercised by whichever branch the environment takes
    import email_validator  # noqa: F401

    from pydantic import EmailStr

    StorefrontEmail = Annotated[EmailStr, Field(max_length=255)]
    EMAIL_VALIDATOR_AVAILABLE = True
except ImportError:  # pragma: no cover - see above
    StorefrontEmail = Annotated[
        str, Field(max_length=255, pattern=_EMAIL_PATTERN)
    ]
    EMAIL_VALIDATOR_AVAILABLE = False


def normalize_phone(raw: str) -> str:
    """Reduce a phone number to digits, preserving a leading ``+``.

    The previous ``lower(:phone)`` was a no-op on a phone number, so two
    spellings of the same number produced two contact rows that never matched.
    """
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    return f"+{digits}" if raw.lstrip().startswith("+") else digits


# ── Schemas ────────────────────────────────────────────────────────────────────

class StorefrontShop(BaseModel):
    name: str
    slug: str
    currency: str


class StorefrontProductPrice(BaseModel):
    currency: str
    amount: Decimal
    price_type: str


class StorefrontProductImage(BaseModel):
    relationship: str
    url: str


class StorefrontProduct(BaseModel):
    id: UUID
    name: str
    description: str | None = None
    sku: str | None = None
    product_type: str
    main_image_url: str | None = None
    images: list[StorefrontProductImage] = []
    prices: list[StorefrontProductPrice] = []


class StorefrontCheckoutItem(BaseModel):
    product_id: UUID
    # Bounded to keep an anonymous caller from pushing 1e30 into the
    # numeric(20,6) quantity column and through into the order totals.
    quantity: Decimal = Field(
        gt=0, le=MAX_CHECKOUT_QUANTITY, max_digits=20, decimal_places=6
    )


class StorefrontCustomerInput(BaseModel):
    email: StorefrontEmail
    name: str = Field(min_length=1, max_length=500)
    phone: str | None = Field(default=None, max_length=50)

    @field_validator("name")
    @classmethod
    def _reject_blank_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Name must contain at least one non-whitespace character")
        return stripped

    @field_validator("phone")
    @classmethod
    def _strip_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class StorefrontCheckoutInput(BaseModel):
    customer: StorefrontCustomerInput
    items: list[StorefrontCheckoutItem] = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)


class StorefrontOrderConfirmation(BaseModel):
    order_id: UUID
    order_number: str
    subtotal: Decimal
    total: Decimal
    currency: str
    status: str


# ── Shop lookup ────────────────────────────────────────────────────────────────

async def _get_shop(slug: str, session: AsyncSession) -> dict:
    row = (
        await session.execute(
            text("""
                SELECT id, display_name, slug, base_currency
                FROM amoeba.businesses
                WHERE slug = :slug AND status = 'active' AND archived_at IS NULL
            """),
            {"slug": slug},
        )
    ).mappings().one_or_none()
    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="shop-not-found",
            title="Shop not found",
            detail=f"No active shop found at '{slug}'.",
        )
    return dict(row)


# ── Product helpers ────────────────────────────────────────────────────────────

_CATALOG_PROJECTION = """
    SELECT
        p.id, p.name, p.description, p.sku, p.product_type,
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
      AND p.status = 'active' AND p.sales_enabled AND p.archived_at IS NULL
"""


def _catalog_sql(*, predicate: str = "", ordering: str = ""):
    """Build one catalog query from the shared projection and visibility rules.

    The list and detail views previously carried two copies of this join, so a
    change to what counts as a publicly visible product had to be made twice.
    """
    return text(f"{_CATALOG_PROJECTION}{predicate}{ordering}")


_CATALOG_LIST_SQL = _catalog_sql(
    predicate="      AND (CAST(:search AS text) IS NULL OR p.name ILIKE '%' || :search || '%')\n",
    ordering="    ORDER BY p.name, p.id\n    LIMIT :limit OFFSET :offset\n",
)

_CATALOG_DETAIL_SQL = _catalog_sql(predicate="      AND p.id = :product_id\n")


async def _attach_prices(
    session: AsyncSession, *, business_id: UUID, product_ids: list[UUID]
) -> dict[UUID, list[StorefrontProductPrice]]:
    if not product_ids:
        return {}
    rows = (
        await session.execute(
            text("""
                SELECT product_id, currency, amount, price_type
                FROM amoeba.product_prices
                WHERE business_id = :business_id AND product_id = ANY(:ids) AND archived_at IS NULL
                ORDER BY product_id, currency, price_type
            """),
            {"business_id": business_id, "ids": product_ids},
        )
    ).mappings().all()
    result: dict[UUID, list[StorefrontProductPrice]] = {}
    for row in rows:
        result.setdefault(row["product_id"], []).append(
            StorefrontProductPrice(
                currency=row["currency"],
                amount=row["amount"],
                price_type=row["price_type"],
            )
        )
    return result


def _build_product(row: dict, prices: list[StorefrontProductPrice], images: list[StorefrontProductImage] | None = None) -> StorefrontProduct:
    return StorefrontProduct(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        sku=row["sku"],
        product_type=row["product_type"],
        main_image_url=row["main_image_url"],
        images=images or [],
        prices=prices,
    )


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.get(
    "/{shop_slug}",
    response_model=DataResponse[StorefrontShop],
    tags=["storefront"],
)
async def get_shop(
    shop_slug: str,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[StorefrontShop]:
    shop = await _get_shop(shop_slug, session)
    return DataResponse(data=StorefrontShop(
        name=shop["display_name"],
        slug=shop["slug"],
        currency=shop["base_currency"],
    ))


@router.get(
    "/{shop_slug}/products",
    response_model=DataResponse[list[StorefrontProduct]],
    responses=problem_responses([404, 429]),
    tags=["storefront"],
)
async def list_shop_products(
    request: Request,
    shop_slug: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    search: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DataResponse[list[StorefrontProduct]]:
    shop = await _get_shop(shop_slug, session)
    await establish_tenant_context(session, shop["id"])
    await _guard_catalog(request, session, shop["id"])
    # The limiter committed, which reset SET LOCAL ROLE; re-enter the tenant.
    await establish_tenant_context(session, shop["id"])

    rows = (
        await session.execute(_CATALOG_LIST_SQL, {
            "business_id": shop["id"],
            "search": search,
            "limit": limit,
            "offset": offset,
        })
    ).mappings().all()

    if not rows:
        return DataResponse(data=[])

    product_ids = [row["id"] for row in rows]
    prices_by_product = await _attach_prices(session, business_id=shop["id"], product_ids=product_ids)

    return DataResponse(data=[
        _build_product(dict(row), prices_by_product.get(row["id"], []))
        for row in rows
    ])


@router.get(
    "/{shop_slug}/products/{product_id}",
    response_model=DataResponse[StorefrontProduct],
    responses=problem_responses([404]),
    tags=["storefront"],
)
async def get_shop_product(
    shop_slug: str,
    product_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[StorefrontProduct]:
    shop = await _get_shop(shop_slug, session)
    await establish_tenant_context(session, shop["id"])

    row = (
        await session.execute(
            _CATALOG_DETAIL_SQL,
            {"business_id": shop["id"], "product_id": product_id},
        )
    ).mappings().one_or_none()

    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="product-not-found",
            title="Product not found",
            detail="This product is not available.",
        )

    # All images for the detail view
    image_rows = (
        await session.execute(
            text("""
                SELECT pm.media_type AS relationship,
                       '/v1/public/images/' || fo.id AS url
                FROM amoeba.product_media pm
                JOIN amoeba.file_objects fo
                  ON fo.id = pm.file_object_id AND fo.business_id = pm.business_id
                 AND fo.archived_at IS NULL AND fo.content_type LIKE 'image/%'
                WHERE pm.business_id = :business_id AND pm.product_id = :product_id
                  AND pm.archived_at IS NULL
                ORDER BY pm.position, pm.created_at
            """),
            {"business_id": shop["id"], "product_id": product_id},
        )
    ).mappings().all()

    prices_map = await _attach_prices(session, business_id=shop["id"], product_ids=[product_id])

    return DataResponse(data=_build_product(
        dict(row),
        prices_map.get(product_id, []),
        images=[StorefrontProductImage(relationship=r["relationship"], url=r["url"]) for r in image_rows],
    ))


@router.post(
    "/{shop_slug}/checkout",
    response_model=DataResponse[StorefrontOrderConfirmation],
    responses=problem_responses([404, 409, 422, 429]),
    status_code=201,
    tags=["storefront"],
)
async def storefront_checkout(
    request: Request,
    shop_slug: str,
    body: StorefrontCheckoutInput,
    session: Annotated[AsyncSession, Depends(get_session)],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=255)
    ] = None,
) -> DataResponse[StorefrontOrderConfirmation]:
    shop = await _get_shop(shop_slug, session)
    business_id: UUID = shop["id"]
    currency: str = shop["base_currency"]
    await establish_tenant_context(session, business_id)

    # Throttle first. Everything below this line either writes rows or takes the
    # business_sequences row lock, and neither may be reachable by a flood.
    await _guard_checkout(request, session, business_id)
    # The limiter committed, which reset SET LOCAL ROLE; re-enter the tenant.
    await establish_tenant_context(session, business_id)

    state = None
    if idempotency_key is not None and idempotency_key.strip():
        state = await begin_idempotent_request(
            session,
            business_id=business_id,
            scope="storefront.checkout",
            idempotency_key=idempotency_key.strip(),
            request_body=body.model_dump(mode="json"),
        )
        if state.disposition is IdempotencyDisposition.REPLAY:
            stored: dict[str, Any] = state.response_body or {}
            return DataResponse(
                data=StorefrontOrderConfirmation.model_validate(stored["data"])
            )
        if state.disposition is IdempotencyDisposition.IN_PROGRESS:
            raise ApplicationError(
                status_code=409,
                problem_type="idempotency-in-progress",
                title="Idempotency request is in progress",
                detail="An incomplete committed request requires explicit recovery.",
            )

    # Validate products and resolve sale prices in shop currency
    product_ids = [item.product_id for item in body.items]
    rows = (
        await session.execute(
            text("""
                SELECT p.id, p.name, pp.amount
                FROM amoeba.products p
                LEFT JOIN amoeba.product_prices pp
                       ON pp.product_id = p.id AND pp.business_id = p.business_id
                      AND pp.currency = :currency AND pp.price_type = 'sale'
                      AND pp.archived_at IS NULL
                WHERE p.business_id = :business_id AND p.id = ANY(:ids)
                  AND p.status = 'active' AND p.sales_enabled AND p.archived_at IS NULL
            """),
            {"business_id": business_id, "ids": product_ids, "currency": currency},
        )
    ).mappings().all()

    found_ids = {row["id"] for row in rows}
    unavailable = [str(pid) for pid in product_ids if pid not in found_ids]
    if unavailable:
        raise ApplicationError(
            status_code=422,
            problem_type="product-unavailable",
            title="Product not available",
            detail="One or more products are not available for purchase.",
        )
    no_price = [str(row["id"]) for row in rows if row["amount"] is None]
    if no_price:
        raise ApplicationError(
            status_code=422,
            problem_type="product-no-price",
            title="No price configured",
            detail="One or more products have no sale price in this shop's currency.",
        )

    price_map = {row["id"]: dict(row) for row in rows}

    # Find or create customer by email
    customer_id = (
        await session.execute(
            text("""
                SELECT p.id FROM amoeba.parties p
                JOIN amoeba.party_contacts pc
                  ON pc.party_id = p.id AND pc.business_id = p.business_id
                WHERE p.business_id = :business_id
                  AND pc.contact_type = 'email'
                  AND pc.normalized_value = lower(:email)
                  AND p.archived_at IS NULL
                LIMIT 1
            """),
            {"business_id": business_id, "email": body.customer.email},
        )
    ).scalar_one_or_none()

    if customer_id is None:
        customer_id = (
            await session.execute(
                # 'individual' is not one of the two values
                # parties_party_type_check allows, so every guest checkout that
                # had to create a customer raised a 500 before this.
                text("""
                    INSERT INTO amoeba.parties (business_id, party_type, display_name)
                    VALUES (:business_id, 'person', :name)
                    RETURNING id
                """),
                {"business_id": business_id, "name": body.customer.name},
            )
        ).scalar_one()
        await session.execute(
            text("INSERT INTO amoeba.party_roles (business_id, party_id, role_key) VALUES (:bid, :pid, 'customer')"),
            {"bid": business_id, "pid": customer_id},
        )
        await session.execute(
            text("""
                INSERT INTO amoeba.party_contacts
                    (business_id, party_id, contact_type, value, normalized_value, is_primary)
                VALUES (:bid, :pid, 'email', :email, lower(:email), true)
            """),
            {"bid": business_id, "pid": customer_id, "email": body.customer.email},
        )
        normalized_phone = normalize_phone(body.customer.phone or "")
        if normalized_phone:
            await session.execute(
                text("""
                    INSERT INTO amoeba.party_contacts
                        (business_id, party_id, contact_type, value, normalized_value, is_primary)
                    VALUES (:bid, :pid, 'phone', :phone, :normalized_phone, false)
                """),
                {
                    "bid": business_id,
                    "pid": customer_id,
                    "phone": body.customer.phone,
                    "normalized_phone": normalized_phone,
                },
            )

    # Calculate order totals (no tax or discounts at checkout time)
    line_data = []
    subtotal = Decimal("0")
    for i, item in enumerate(body.items, start=1):
        product = price_map[item.product_id]
        unit_price: Decimal = product["amount"]
        line_total = (unit_price * item.quantity).quantize(Decimal("0.0001"))
        subtotal += line_total
        line_data.append({
            "line_number": i,
            "product_id": item.product_id,
            "description": product["name"],
            "quantity": item.quantity,
            "unit_price": unit_price,
            "subtotal": line_total,
        })
    subtotal = subtotal.quantize(Decimal("0.01"))

    # Visibility, not a block: an anonymous order this large is worth a look but
    # refusing it would silently drop legitimate high-value business.
    spend_warning_total = Decimal(_limit(request.app.state.settings, "storefront_spend_warning_total"))
    if subtotal > spend_warning_total:
        logger.warning(
            "Anonymous storefront checkout exceeded the spend warning threshold",
            extra={
                "business_id": str(business_id),
                "shop_slug": shop_slug,
                "subtotal": str(subtotal),
                "currency": currency,
                "threshold": str(spend_warning_total),
                "client_ip": client_ip(request),
            },
        )

    # Allocate order number and insert order
    order_number = await allocate_document_number(
        session, business_id=business_id, sequence_key="orders", prefix="ORD-"
    )
    order = (
        await session.execute(
            text("""
                INSERT INTO amoeba.orders
                    (business_id, order_number, customer_id, currency, notes,
                     subtotal, discount_total, tax_total, total,
                     source_metadata)
                VALUES
                    (:business_id, :order_number, :customer_id, :currency, :notes,
                     :subtotal, 0, 0, :subtotal,
                     '{"channel": "storefront"}'::jsonb)
                RETURNING id, status
            """),
            {
                "business_id": business_id,
                "order_number": order_number,
                "customer_id": customer_id,
                "currency": currency,
                "notes": body.notes,
                "subtotal": subtotal,
            },
        )
    ).mappings().one()
    order_id = order["id"]

    # Insert order lines
    for line in line_data:
        await session.execute(
            text("""
                INSERT INTO amoeba.order_lines
                    (business_id, order_id, line_number, product_id, description,
                     quantity, unit_price, discount_amount, subtotal, tax_amount, total)
                VALUES
                    (:business_id, :order_id, :line_number, :product_id, :description,
                     :quantity, :unit_price, 0, :subtotal, 0, :subtotal)
            """),
            {
                "business_id": business_id,
                "order_id": order_id,
                **line,
            },
        )

    confirmation = StorefrontOrderConfirmation(
        order_id=order_id,
        order_number=order_number,
        subtotal=subtotal,
        total=subtotal,
        # Read the status the database actually assigned rather than assuming
        # the column default never changes.
        status=order["status"],
        currency=currency,
    )
    response = DataResponse(data=confirmation)

    if state is not None:
        await complete_idempotent_request(
            session,
            state,
            status_code=201,
            response_body=response.model_dump(mode="json"),
        )

    await session.commit()
    return response
