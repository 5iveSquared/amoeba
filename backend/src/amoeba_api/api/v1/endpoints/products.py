"""Routes for the Amoeba products, prices, and category domain."""

import base64
import binascii
import json
import uuid
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    has_permission,
    get_tenant_business_access,
    require_permission,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import ApplicationError, problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse, ResponseMetadata
from amoeba_api.schemas.products import (
    CollectionCreate,
    CollectionSummary,
    ProductArchive,
    ProductCreate,
    ProductDetail,
    ProductPatch,
    ProductSummary,
)
from amoeba_api.api.v1.endpoints.uploads import ProductImageRead, _file_url, _public_url
from amoeba_api.services.products import (
    archive_product,
    create_collection,
    create_product,
    get_product_detail,
    list_collections,
    list_products,
    update_product,
)


router = APIRouter()

PRODUCTS_PERMISSION = "products.write"
COLLECTIONS_PERMISSION = "collections.write"


def _request_id(request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def _product_list_cursor(product: ProductSummary) -> str:
    raw = json.dumps([product.name, str(product.id)], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _decode_product_list_cursor(cursor: str | None) -> tuple[str, UUID] | None:
    if cursor is None:
        return None
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        if not isinstance(value, list) or len(value) != 2 or not all(
            isinstance(item, str) for item in value
        ):
            raise ValueError
        return value[0], UUID(value[1])
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as exc:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-cursor",
            title="Invalid cursor",
            detail="The cursor is not valid for this product list.",
        ) from exc


@router.get(
    "/businesses/{business_id}/products",
    response_model=DataResponse[list[ProductSummary]],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["products"],
)
async def list_business_products(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    search: Annotated[str | None, Query(min_length=1, max_length=500)] = None,
    cursor: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> DataResponse[list[ProductSummary]]:
    can_edit = await has_permission(
        access, PRODUCTS_PERMISSION, session, request.app.state.settings
    )
    page = await list_products(
        session,
        business_id=access.business.id,
        search=search,
        can_write=can_edit,
        cursor=_decode_product_list_cursor(cursor),
        limit=limit,
    )
    next_cursor = _product_list_cursor(page.items[-1]) if page.has_more else None
    return DataResponse(
        data=page.items,
        meta=ResponseMetadata(next_cursor=next_cursor) if next_cursor is not None else None,
    )


@router.get(
    "/businesses/{business_id}/products/{product_id}",
    response_model=DataResponse[ProductDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["products"],
)
async def get_business_product(
    product_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ProductDetail]:
    can_edit = await has_permission(
        access, PRODUCTS_PERMISSION, session, request.app.state.settings
    )
    return DataResponse(
        data=await get_product_detail(
            session,
            business_id=access.business.id,
            product_id=product_id,
            can_write=can_edit,
        )
    )


@router.post(
    "/businesses/{business_id}/products",
    response_model=DataResponse[ProductDetail],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409]),
    tags=["products"],
)
async def create_business_product(
    payload: ProductCreate,
    request: Request,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
    ],
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ProductDetail] | JSONResponse:
    await require_permission(access, PRODUCTS_PERMISSION, session, request.app.state.settings)
    response_status, response_body = await create_product(
        session,
        access=access,
        payload=payload,
        idempotency_key=idempotency_key,
        principal=principal,
        request_id=_request_id(request),
    )
    await session.commit()
    if response_status != status.HTTP_201_CREATED:
        return JSONResponse(status_code=response_status, content=response_body)
    return DataResponse(data=ProductDetail.model_validate(response_body["data"]))


@router.patch(
    "/businesses/{business_id}/products/{product_id}",
    response_model=DataResponse[ProductDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["products"],
)
async def update_business_product(
    product_id: UUID,
    payload: ProductPatch,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ProductDetail]:
    await require_permission(access, PRODUCTS_PERMISSION, session, request.app.state.settings)
    product = await update_product(
        session,
        access=access,
        product_id=product_id,
        payload=payload,
        principal=principal,
        request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(data=product)


@router.post(
    "/businesses/{business_id}/products/{product_id}/archive",
    response_model=DataResponse[ProductDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["products"],
)
async def archive_business_product(
    product_id: UUID,
    payload: ProductArchive,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ProductDetail]:
    await require_permission(access, PRODUCTS_PERMISSION, session, request.app.state.settings)
    product = await archive_product(
        session,
        access=access,
        product_id=product_id,
        payload=payload,
        principal=principal,
        request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(data=product)


@router.get(
    "/businesses/{business_id}/collections",
    response_model=DataResponse[list[CollectionSummary]],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["products", "collections"],
)
async def list_business_collections(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[CollectionSummary]]:
    return DataResponse(data=await list_collections(session, business_id=access.business.id))


@router.post(
    "/businesses/{business_id}/collections",
    response_model=DataResponse[CollectionSummary],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409]),
    tags=["products", "collections"],
)
async def create_business_collection(
    payload: CollectionCreate,
    request: Request,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
    ],
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[CollectionSummary] | JSONResponse:
    await require_permission(access, COLLECTIONS_PERMISSION, session, request.app.state.settings)
    response_status, response_body = await create_collection(
        session,
        access=access,
        payload=payload,
        idempotency_key=idempotency_key,
        principal=principal,
        request_id=_request_id(request),
    )
    await session.commit()
    if response_status != status.HTTP_201_CREATED:
        return JSONResponse(status_code=response_status, content=response_body)
    return DataResponse(data=CollectionSummary.model_validate(response_body["data"]))


# ── Product image endpoints ────────────────────────────────────────────────────

from pydantic import BaseModel as _BaseModel  # noqa: E402


class _AttachImageBody(_BaseModel):
    file_object_id: UUID
    relationship: str = "gallery"


@router.post(
    "/businesses/{business_id}/products/{product_id}/images",
    response_model=DataResponse[ProductImageRead],
    response_model_exclude_none=True,
    responses=problem_responses([404, 422]),
    tags=["products"],
)
async def attach_product_image(
    product_id: UUID,
    body: _AttachImageBody,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ProductImageRead]:
    if body.relationship not in ("main_image", "gallery"):
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-image-relationship",
            title="Invalid relationship",
            detail="relationship must be 'main_image' or 'gallery'.",
        )
    exists = (await session.execute(
        text("SELECT 1 FROM amoeba.products WHERE id = :id AND business_id = :bid AND archived_at IS NULL"),
        {"id": product_id, "bid": access.business.id},
    )).scalar_one_or_none()
    if exists is None:
        raise ApplicationError(status_code=404, problem_type="product-not-found", title="Product not found", detail="Product does not exist.")

    fo_row = (await session.execute(
        text("SELECT content_type, original_filename, size_bytes FROM amoeba.file_objects WHERE id = :id AND business_id = :bid AND archived_at IS NULL"),
        {"id": body.file_object_id, "bid": access.business.id},
    )).mappings().one_or_none()
    if fo_row is None:
        raise ApplicationError(status_code=404, problem_type="file-not-found", title="File not found", detail="File does not exist.")
    if not fo_row["content_type"].startswith("image/"):
        raise ApplicationError(status_code=422, problem_type="not-an-image", title="Not an image", detail="Only image files can be attached as product images.")

    if body.relationship == "main_image":
        await session.execute(
            text("UPDATE amoeba.product_media SET archived_at = now() WHERE product_id = :pid AND business_id = :bid AND media_type = 'main_image' AND archived_at IS NULL"),
            {"pid": product_id, "bid": access.business.id},
        )

    link_id = uuid.uuid4()
    await session.execute(
        text("""
            INSERT INTO amoeba.product_media (id, business_id, product_id, file_object_id, media_type, position)
            VALUES (:id, :bid, :pid, :fid, :media_type, COALESCE(
                (SELECT MAX(position) + 1 FROM amoeba.product_media WHERE product_id = :pid AND business_id = :bid AND archived_at IS NULL),
                0
            ))
        """),
        {"id": link_id, "bid": access.business.id, "pid": product_id, "fid": body.file_object_id, "media_type": body.relationship},
    )
    await session.commit()

    return DataResponse(data=ProductImageRead(
        id=link_id,
        file_object_id=body.file_object_id,
        relationship=body.relationship,
        original_filename=fo_row["original_filename"],
        content_type=fo_row["content_type"],
        size_bytes=fo_row["size_bytes"],
        file_url=_file_url(access.business.id, body.file_object_id),
        public_url=_public_url(body.file_object_id, fo_row["content_type"]),
    ))


@router.delete(
    "/businesses/{business_id}/products/{product_id}/images/{link_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses([404]),
    tags=["products"],
)
async def detach_product_image(
    product_id: UUID,
    link_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    result = await session.execute(
        text("UPDATE amoeba.product_media SET archived_at = now() WHERE id = :id AND product_id = :pid AND business_id = :bid AND archived_at IS NULL"),
        {"id": link_id, "pid": product_id, "bid": access.business.id},
    )
    await session.commit()
    if result.rowcount == 0:
        raise ApplicationError(status_code=404, problem_type="link-not-found", title="Link not found", detail="Image link does not exist.")
