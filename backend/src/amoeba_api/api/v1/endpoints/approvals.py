"""Routes for the Approval Center — everything waiting on a person's decision.

Reading the queue takes business membership only: seeing that something waits
is not the same authority as deciding it. Deciding is checked per item, inside
the service, because the permission depends on what is being approved.
"""

import base64
import binascii
import json
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess, get_tenant_business_access
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import ApplicationError, problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse, ResponseMetadata
from amoeba_api.services import approvals as service

router = APIRouter()

ApprovalKind = Literal["approval_request", "accounting_proposal"]
ApprovalStatus = Literal["pending", "approved", "rejected", "expired", "cancelled", "all"]


class ApprovalDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    #: Required when rejecting; optional note when approving.
    reason: str | None = None


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def _cursor(item: dict) -> str:
    raw = json.dumps([item["created_at"].isoformat(), str(item["id"])], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _decode_cursor(value: str | None) -> tuple[datetime, UUID] | None:
    if value is None:
        return None
    try:
        parsed = json.loads(base64.urlsafe_b64decode(value.encode()))
        if not isinstance(parsed, list) or len(parsed) != 2 or not all(
            isinstance(item, str) for item in parsed
        ):
            raise ValueError
        created_at = datetime.fromisoformat(parsed[0])
        if created_at.tzinfo is None:
            raise ValueError
        return created_at, UUID(parsed[1])
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as error:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-cursor",
            title="Invalid cursor",
            detail="The cursor is not valid for this approval list.",
        ) from error


@router.get(
    "/businesses/{business_id}/approvals",
    responses=problem_responses([404, 422]),
    tags=["approvals"],
)
async def list_approvals(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    status: ApprovalStatus = "pending",
    limit: Annotated[int, Query(ge=1, le=service.MAX_LIMIT)] = service.DEFAULT_LIMIT,
    before: Annotated[str | None, Query(min_length=1)] = None,
) -> DataResponse[list[dict]]:
    """Approval requests and accounting proposals in one newest-first queue."""
    page = await service.list_approvals(
        session,
        business_id=access.business.id,
        status=status,
        limit=limit,
        before=_decode_cursor(before),
    )
    items = page["items"]
    next_cursor = _cursor(items[-1]) if items and page["has_more"] else None
    return DataResponse(
        data=items,
        meta=ResponseMetadata(next_cursor=next_cursor) if next_cursor else None,
    )


@router.get(
    "/businesses/{business_id}/approvals/{kind}/{item_id}",
    responses=problem_responses([404]),
    tags=["approvals"],
)
async def get_approval(
    kind: ApprovalKind,
    item_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """One item with what it would do, why, and whether the caller may decide it."""
    return DataResponse(
        data=await service.get_approval(
            session,
            business_id=access.business.id,
            membership_id=access.membership_id,
            principal=principal,
            kind=kind,
            item_id=item_id,
        )
    )


@router.post(
    "/businesses/{business_id}/approvals/{kind}/{item_id}/decision",
    responses=problem_responses([403, 404, 409, 422, 503]),
    tags=["approvals"],
)
async def post_decision(
    kind: ApprovalKind,
    item_id: UUID,
    payload: ApprovalDecisionIn,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Approve or reject. Approval and its consequence commit together or not at all."""
    result = await service.decide(
        session,
        business_id=access.business.id,
        membership_id=access.membership_id,
        principal=principal,
        kind=kind,
        item_id=item_id,
        decision=payload.decision,
        reason=payload.reason,
        audit_request_id=_request_id(request),
    )
    await session.commit()
    return DataResponse(data=result)
