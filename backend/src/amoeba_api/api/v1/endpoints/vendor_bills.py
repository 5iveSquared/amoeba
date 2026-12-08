"""Vendor bill routes — full lifecycle management."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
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
from amoeba_api.schemas.vendor_bills import (
    VendorBillCreate,
    VendorBillDetail,
    VendorBillPatch,
    VendorBillPayment,
    VendorBillPaymentReversal,
    VendorBillReversal,
    VendorBillSummary,
    VendorBillTransition,
)
from amoeba_api.services.vendor_bills import (
    create_bill,
    get_bill_detail,
    list_bills,
    post_bill,
    record_bill_payment,
    reset_to_draft,
    reverse_bill_payment,
    update_bill,
    void_bill,
)

router = APIRouter()


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


@router.get(
    "/businesses/{business_id}/vendor-bills",
    response_model=DataResponse[list[VendorBillSummary]],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["vendor-bills"],
)
async def get_vendor_bills(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(min_length=1)] = None,
    include_void: Annotated[bool, Query()] = False,
) -> DataResponse[list[VendorBillSummary]]:
    items, next_cursor = await list_bills(
        session,
        business_id=access.business.id,
        status=status,
        limit=limit,
        cursor=cursor,
        include_void=include_void,
    )
    return DataResponse(
        data=items,
        meta=ResponseMetadata(next_cursor=next_cursor) if next_cursor is not None else None,
    )


@router.post(
    "/businesses/{business_id}/vendor-bills",
    response_model=DataResponse[VendorBillDetail],
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    responses=problem_responses([404, 409, 422]),
    tags=["vendor-bills"],
)
async def post_create_vendor_bill(
    payload: VendorBillCreate,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[VendorBillDetail]:
    await require_permission(access, "vendor_bills.write", session, request.app.state.settings)
    detail = await create_bill(
        session, access=access, payload=payload, principal=principal, request_id=_request_id(request)
    )
    await session.commit()
    return DataResponse(data=detail)


@router.get(
    "/businesses/{business_id}/vendor-bills/{bill_id}",
    response_model=DataResponse[VendorBillDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["vendor-bills"],
)
async def get_vendor_bill(
    bill_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[VendorBillDetail]:
    can_write = await has_permission(access, "vendor_bills.write", session, request.app.state.settings)
    return DataResponse(
        data=await get_bill_detail(session, business_id=access.business.id, bill_id=bill_id, can_write=can_write)
    )


@router.patch(
    "/businesses/{business_id}/vendor-bills/{bill_id}",
    response_model=DataResponse[VendorBillDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409, 422]),
    tags=["vendor-bills"],
)
async def patch_vendor_bill(
    bill_id: UUID,
    payload: VendorBillPatch,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[VendorBillDetail]:
    await require_permission(access, "vendor_bills.write", session, request.app.state.settings)
    detail = await update_bill(
        session, access=access, bill_id=bill_id, payload=payload, principal=principal, request_id=_request_id(request)
    )
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/vendor-bills/{bill_id}/post",
    response_model=DataResponse[VendorBillDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409, 422]),
    tags=["vendor-bills"],
)
async def post_finalize_vendor_bill(
    bill_id: UUID,
    payload: VendorBillTransition,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[VendorBillDetail]:
    await require_permission(access, "vendor_bills.write", session, request.app.state.settings)
    detail = await post_bill(
        session, access=access, bill_id=bill_id, payload=payload, principal=principal, request_id=_request_id(request)
    )
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/vendor-bills/{bill_id}/reset-to-draft",
    response_model=DataResponse[VendorBillDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["vendor-bills"],
)
async def post_reset_to_draft(
    bill_id: UUID,
    payload: VendorBillReversal,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[VendorBillDetail]:
    await require_permission(access, "vendor_bills.write", session, request.app.state.settings)
    detail = await reset_to_draft(
        session, access=access, bill_id=bill_id, payload=payload, principal=principal, request_id=_request_id(request)
    )
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/vendor-bills/{bill_id}/pay",
    response_model=DataResponse[VendorBillDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409, 422]),
    tags=["vendor-bills"],
)
async def post_record_bill_payment(
    bill_id: UUID,
    payload: VendorBillPayment,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[VendorBillDetail]:
    await require_permission(access, "vendor_bills.write", session, request.app.state.settings)
    detail = await record_bill_payment(
        session, access=access, bill_id=bill_id, payload=payload, principal=principal, request_id=_request_id(request)
    )
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/vendor-bills/{bill_id}/reverse-payment",
    response_model=DataResponse[VendorBillDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409, 422]),
    tags=["vendor-bills"],
)
async def post_reverse_bill_payment(
    bill_id: UUID,
    payload: VendorBillPaymentReversal,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[VendorBillDetail]:
    """Undo one payment with a mirror-image entry, reopening the bill."""
    await require_permission(access, "vendor_bills.write", session, request.app.state.settings)
    detail = await reverse_bill_payment(
        session, access=access, bill_id=bill_id, payload=payload, principal=principal, request_id=_request_id(request)
    )
    await session.commit()
    return DataResponse(data=detail)


@router.post(
    "/businesses/{business_id}/vendor-bills/{bill_id}/void",
    response_model=DataResponse[VendorBillDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["vendor-bills"],
)
async def post_void_vendor_bill(
    bill_id: UUID,
    payload: VendorBillReversal,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[VendorBillDetail]:
    await require_permission(access, "vendor_bills.write", session, request.app.state.settings)
    detail = await void_bill(
        session, access=access, bill_id=bill_id, payload=payload, principal=principal, request_id=_request_id(request)
    )
    await session.commit()
    return DataResponse(data=detail)
