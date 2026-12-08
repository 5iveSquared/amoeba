"""Invoice routes — full CRUD and lifecycle management."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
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
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.schemas.invoices import (
    InvoiceCreate,
    InvoiceDetail,
    InvoicePatch,
    InvoicePaymentRecord,
    InvoiceSummary,
    InvoiceTransition,
)
from amoeba_api.services.invoices import (
    create_invoice,
    get_invoice_detail,
    list_invoices_for_business,
    post_invoice,
    record_invoice_payment,
    send_invoice,
    update_invoice,
    void_invoice,
)

router = APIRouter()


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


@router.get(
    "/workspace/invoices",
    response_model=DataResponse[list[InvoiceSummary]],
    response_model_exclude_none=True,
    tags=["invoices"],
)
async def get_workspace_invoices(
    business_id: Annotated[Literal["all"] | UUID, Query()],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[InvoiceSummary]]:
    if business_id == "all":
        accesses = await list_active_business_accesses(session, principal)
    else:
        accesses = [await authorize_business_access(session, principal, business_id)]
    invoices: list[InvoiceSummary] = []
    for access in accesses:
        await establish_tenant_context(session, access.business.id)
        invoices.extend(await list_invoices_for_business(session, business_id=access.business.id, business_name=access.business.display_name))
    invoices.sort(key=lambda i: i.recency_at, reverse=True)
    return DataResponse(data=invoices)


@router.get(
    "/businesses/{business_id}/invoices/{invoice_id}",
    response_model=DataResponse[InvoiceDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["invoices"],
)
async def get_invoice(
    invoice_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[InvoiceDetail]:
    can_write = await has_permission(access, "invoices.write", session, request.app.state.settings)
    return DataResponse(data=await get_invoice_detail(session, business_id=access.business.id, invoice_id=invoice_id, can_write=can_write))


@router.post(
    "/businesses/{business_id}/invoices",
    response_model=DataResponse[InvoiceDetail],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409, 422]),
    tags=["invoices"],
)
async def post_create_invoice(
    payload: InvoiceCreate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[InvoiceDetail]:
    await require_permission(access, "invoices.write", session, request.app.state.settings)
    detail = await create_invoice(session, access=access, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.patch(
    "/businesses/{business_id}/invoices/{invoice_id}",
    response_model=DataResponse[InvoiceDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["invoices"],
)
async def patch_invoice(
    invoice_id: UUID,
    payload: InvoicePatch,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[InvoiceDetail]:
    await require_permission(access, "invoices.write", session, request.app.state.settings)
    detail = await update_invoice(session, access=access, invoice_id=invoice_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/invoices/{invoice_id}/post",
    response_model=DataResponse[InvoiceDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409, 422]),
    tags=["invoices"],
)
async def post_finalize_invoice(
    invoice_id: UUID,
    payload: InvoiceTransition,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[InvoiceDetail]:
    await require_permission(access, "invoices.write", session, request.app.state.settings)
    detail = await post_invoice(session, access=access, invoice_id=invoice_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/invoices/{invoice_id}/send",
    response_model=DataResponse[InvoiceDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["invoices"],
)
async def post_send_invoice(
    invoice_id: UUID,
    payload: InvoiceTransition,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[InvoiceDetail]:
    await require_permission(access, "invoices.write", session, request.app.state.settings)
    detail = await send_invoice(session, access=access, invoice_id=invoice_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/invoices/{invoice_id}/record-payment",
    response_model=DataResponse[InvoiceDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409, 422]),
    tags=["invoices"],
)
async def post_record_payment(
    invoice_id: UUID,
    payload: InvoicePaymentRecord,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[InvoiceDetail]:
    await require_permission(access, "invoices.write", session, request.app.state.settings)
    detail = await record_invoice_payment(session, access=access, invoice_id=invoice_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/invoices/{invoice_id}/void",
    response_model=DataResponse[InvoiceDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["invoices"],
)
async def post_void_invoice(
    invoice_id: UUID,
    payload: InvoiceTransition,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[InvoiceDetail]:
    await require_permission(access, "invoices.write", session, request.app.state.settings)
    detail = await void_invoice(session, access=access, invoice_id=invoice_id, payload=payload, principal=principal, request_id=_request_id(request))
    await session.commit()
    return DataResponse(data=detail)
