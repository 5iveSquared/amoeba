"""Read and guarded local-UAT draft order routes."""

import base64
import binascii
from datetime import datetime
import json
import uuid as _uuid_mod
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel as _BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    authorize_business_access,
    has_permission,
    establish_tenant_context,
    get_tenant_business_access,
    list_active_business_accesses,
    require_permission,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import ApplicationError, problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse, ResponseMetadata
from amoeba_api.schemas.orders import OrderArchive, OrderCreate, OrderDetail, OrderPatch, OrderSendTransition, OrderSummary, OrderTransition
from amoeba_api.services.orders import archive_order, cancel_order, confirm_sale, create_order, get_order_detail, list_orders, send_order, submit_quote, update_order
from amoeba_api.api.v1.endpoints.uploads import _file_url, _public_url


router = APIRouter()


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def _cursor(order: OrderSummary) -> str:
    raw = json.dumps([order.recency_at.isoformat(), str(order.business_id), str(order.id)], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _decode_cursor(value: str | None) -> tuple[datetime, UUID, UUID] | None:
    if value is None:
        return None
    try:
        parsed = json.loads(base64.urlsafe_b64decode(value.encode()))
        if not isinstance(parsed, list) or len(parsed) != 3 or not all(isinstance(item, str) for item in parsed):
            raise ValueError
        recency_at = datetime.fromisoformat(parsed[0])
        if recency_at.tzinfo is None or recency_at.utcoffset() is None:
            raise ValueError
        return recency_at, UUID(parsed[1]), UUID(parsed[2])
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as error:
        raise ApplicationError(status_code=422, problem_type="invalid-cursor", title="Invalid cursor", detail="The cursor is not valid for this order list.") from error


@router.get("/workspace/orders", response_model=DataResponse[list[OrderSummary]], response_model_exclude_none=True, responses=problem_responses([404]), tags=["orders"])
async def get_workspace_orders(
    request: Request,
    business_id: Annotated[Literal["all"] | UUID, Query()],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    cursor: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> DataResponse[list[OrderSummary]]:
    accesses = await list_active_business_accesses(session, principal) if business_id == "all" else [await authorize_business_access(session, principal, business_id)]
    after = _decode_cursor(cursor)
    orders: list[OrderSummary] = []
    has_more = False
    for access in accesses:
        await establish_tenant_context(session, access.business.id)
        can_write = await has_permission(access, "orders.write", session, request.app.state.settings)
        order_page = await list_orders(
            session,
            business_id=access.business.id,
            business_name=access.business.display_name,
            can_write=can_write,
            after=after,
            limit=limit,
        )
        orders.extend(order_page.items)
        has_more = has_more or order_page.has_more
    orders.sort(key=lambda item: (item.recency_at, item.business_id, item.id), reverse=True)
    page = orders[:limit]
    next_cursor = _cursor(page[-1]) if page and (len(orders) > limit or has_more) else None
    return DataResponse(data=page, meta=ResponseMetadata(next_cursor=next_cursor) if next_cursor else None)


@router.get("/businesses/{business_id}/orders/{order_id}", response_model=DataResponse[OrderDetail], response_model_exclude_none=True, responses=problem_responses([404]), tags=["orders"])
async def get_order(
    order_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderDetail]:
    can_write = await has_permission(access, "orders.write", session, request.app.state.settings)
    return DataResponse(data=await get_order_detail(session, business_id=access.business.id, order_id=order_id, can_write=can_write))


@router.post("/businesses/{business_id}/orders", response_model=DataResponse[OrderDetail], response_model_exclude_none=True, status_code=status.HTTP_201_CREATED, responses=problem_responses([404, 409]), tags=["orders"])
async def post_order(
    payload: OrderCreate,
    request: Request,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)],
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderDetail] | JSONResponse:
    await require_permission(access, "orders.write", session, request.app.state.settings)
    response_status, body = await create_order(session, access=access, payload=payload, idempotency_key=idempotency_key, principal=principal, request_id=_request_id(request))
    await session.commit()
    if response_status != status.HTTP_201_CREATED:
        return JSONResponse(status_code=response_status, content=body)
    return DataResponse(data=OrderDetail.model_validate(body["data"]))


@router.patch("/businesses/{business_id}/orders/{order_id}", response_model=DataResponse[OrderDetail], response_model_exclude_none=True, responses=problem_responses([404, 409]), tags=["orders"])
async def patch_order(
    order_id: UUID,
    payload: OrderPatch,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderDetail]:
    await require_permission(access, "orders.write", session, request.app.state.settings)
    detail = await update_order(session, access=access, order_id=order_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post("/businesses/{business_id}/orders/{order_id}/submit-quote", response_model=DataResponse[OrderDetail], response_model_exclude_none=True, responses=problem_responses([404, 409]), tags=["orders"])
async def post_submit_quote(
    order_id: UUID,
    payload: OrderTransition,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderDetail]:
    await require_permission(access, "orders.write", session, request.app.state.settings)
    detail = await submit_quote(session, access=access, order_id=order_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post("/businesses/{business_id}/orders/{order_id}/send", response_model=DataResponse[OrderDetail], response_model_exclude_none=True, responses=problem_responses([404, 409]), tags=["orders"])
async def post_send_order(
    order_id: UUID,
    payload: OrderSendTransition,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderDetail]:
    await require_permission(access, "orders.write", session, request.app.state.settings)
    detail = await send_order(session, access=access, order_id=order_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post("/businesses/{business_id}/orders/{order_id}/confirm", response_model=DataResponse[OrderDetail], response_model_exclude_none=True, responses=problem_responses([404, 409]), tags=["orders"])
async def post_confirm_sale(
    order_id: UUID,
    payload: OrderTransition,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderDetail]:
    await require_permission(access, "orders.write", session, request.app.state.settings)
    detail = await confirm_sale(session, access=access, order_id=order_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post("/businesses/{business_id}/orders/{order_id}/cancel", response_model=DataResponse[OrderDetail], response_model_exclude_none=True, responses=problem_responses([404, 409]), tags=["orders"])
async def post_cancel_order(
    order_id: UUID,
    payload: OrderTransition,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderDetail]:
    await require_permission(access, "orders.write", session, request.app.state.settings)
    detail = await cancel_order(session, access=access, order_id=order_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post("/businesses/{business_id}/orders/{order_id}/archive", response_model=DataResponse[OrderDetail], response_model_exclude_none=True, responses=problem_responses([404, 409]), tags=["orders"])
async def post_order_archive(
    order_id: UUID,
    payload: OrderArchive,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderDetail]:
    await require_permission(access, "orders.write", session, request.app.state.settings)
    detail = await archive_order(session, access=access, order_id=order_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


# ── Order attachment endpoints ─────────────────────────────────────────────────

from amoeba_api.schemas.orders import OrderAttachmentRead  # noqa: E402


class _AttachFileBody(_BaseModel):
    file_object_id: UUID
    relationship: str = "attachment"


@router.post(
    "/businesses/{business_id}/orders/{order_id}/attachments",
    response_model=DataResponse[OrderAttachmentRead],
    response_model_exclude_none=True,
    responses=problem_responses([404, 422]),
    tags=["orders"],
)
async def attach_order_file(
    order_id: UUID,
    body: _AttachFileBody,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[OrderAttachmentRead]:
    exists = (await session.execute(
        text("SELECT 1 FROM amoeba.orders WHERE id = :id AND business_id = :bid AND archived_at IS NULL"),
        {"id": order_id, "bid": access.business.id},
    )).scalar_one_or_none()
    if exists is None:
        raise ApplicationError(status_code=404, problem_type="order-not-found", title="Order not found", detail="Order does not exist.")

    fo_row = (await session.execute(
        text("SELECT content_type, original_filename, size_bytes FROM amoeba.file_objects WHERE id = :id AND business_id = :bid AND archived_at IS NULL"),
        {"id": body.file_object_id, "bid": access.business.id},
    )).mappings().one_or_none()
    if fo_row is None:
        raise ApplicationError(status_code=404, problem_type="file-not-found", title="File not found", detail="File does not exist.")

    link_id = _uuid_mod.uuid4()
    await session.execute(
        text("INSERT INTO amoeba.document_links (id, business_id, document_id, resource_type, resource_id, relationship) VALUES (:id, :bid, :doc_id, 'order', :rid, :rel)"),
        {"id": link_id, "bid": access.business.id, "doc_id": body.file_object_id, "rid": order_id, "rel": body.relationship},
    )
    await session.commit()

    return DataResponse(data=OrderAttachmentRead(
        id=link_id,
        file_object_id=body.file_object_id,
        relationship=body.relationship,
        original_filename=fo_row["original_filename"],
        content_type=fo_row["content_type"],
        size_bytes=fo_row["size_bytes"],
        file_url=_file_url(access.business.id, body.file_object_id),
    ))


@router.delete(
    "/businesses/{business_id}/orders/{order_id}/attachments/{link_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses([404]),
    tags=["orders"],
)
async def detach_order_file(
    order_id: UUID,
    link_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    result = await session.execute(
        text("DELETE FROM amoeba.document_links WHERE id = :id AND resource_type = 'order' AND resource_id = :oid AND business_id = :bid"),
        {"id": link_id, "oid": order_id, "bid": access.business.id},
    )
    await session.commit()
    if result.rowcount == 0:
        raise ApplicationError(status_code=404, problem_type="link-not-found", title="Link not found", detail="Attachment link does not exist.")
