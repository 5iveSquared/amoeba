"""Browsing and exporting a business's audit trail.

Both routes read; neither can change an event. Browsing needs only membership —
anyone who works in the business may see what was done in it. Exporting needs
`audit.export`, because a file leaves the system and takes every before/after
state with it.
"""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    get_tenant_business_access,
    has_permission,
    require_permission,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.audit_browse import (
    EXPORT_ROW_LIMIT,
    MAX_PAGE_SIZE,
    AuditFilters,
    export_rows,
    list_audit_events,
    render_csv,
)

router = APIRouter()

EXPORT_PERMISSION = "audit.export"


def _filters(
    actor: Annotated[UUID | None, Query(description="User or agent id")] = None,
    actor_type: Annotated[str | None, Query(pattern="^(user|agent|system)$")] = None,
    action: Annotated[
        str | None, Query(max_length=120, description="Action key prefix")
    ] = None,
    resource_type: Annotated[str | None, Query(max_length=120)] = None,
    risk: Annotated[str | None, Query(pattern="^(low|medium|high|critical)$")] = None,
    occurred_from: Annotated[
        datetime | None, Query(alias="from", description="Inclusive")
    ] = None,
    occurred_to: Annotated[datetime | None, Query(alias="to", description="Exclusive")] = None,
) -> AuditFilters:
    return AuditFilters(
        actor=actor,
        actor_type=actor_type,
        action=action or None,
        resource_type=resource_type or None,
        risk=risk,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
    )


@router.get(
    "/businesses/{business_id}/audit-events",
    responses=problem_responses([404, 422]),
    tags=["audit"],
)
async def get_audit_events(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    filters: Annotated[AuditFilters, Depends(_filters)],
    before: Annotated[
        int | None, Query(ge=1, description="`next_cursor` from the previous page")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
) -> DataResponse[dict]:
    """A page of audit events, newest first.

    `can_export` rides along so the screen offers the export button only to the
    people the export route will actually serve.
    """
    page = await list_audit_events(
        session,
        business_id=access.business.id,
        filters=filters,
        before=before,
        limit=limit,
    )
    page["can_export"] = await has_permission(
        access, EXPORT_PERMISSION, session, request.app.state.settings
    )
    return DataResponse(data=page)


@router.get(
    "/businesses/{business_id}/audit-events/export.csv",
    responses=problem_responses([403, 404, 422]),
    response_class=StreamingResponse,
    tags=["audit"],
)
async def export_audit_events(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    filters: Annotated[AuditFilters, Depends(_filters)],
) -> StreamingResponse:
    """The filtered trail as CSV, capped at `EXPORT_ROW_LIMIT` rows.

    Rows are read in full before the response starts, so the database session
    is finished with before streaming begins. The export itself is appended to
    the trail — who took a copy of the evidence, and with which filters, is
    part of the evidence.
    """
    await require_permission(
        access, EXPORT_PERMISSION, session, request.app.state.settings
    )
    events, truncated = await export_rows(
        session, business_id=access.business.id, filters=filters
    )
    await append_audit_event(
        session,
        business_id=access.business.id,
        principal=principal,
        action_key="audit.export",
        resource_type="audit_events",
        resource_id=access.business.id,
        before_state=None,
        after_state={
            "filters": filters.as_dict(),
            "rows": len(events),
            "truncated": truncated,
        },
        request_id=getattr(request.state, "request_id", "req_unknown"),
    )
    await session.commit()

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    headers = {
        "Content-Disposition": f'attachment; filename="audit-events-{stamp}.csv"',
        "Cache-Control": "no-store",
        "X-Amoeba-Export-Row-Limit": str(EXPORT_ROW_LIMIT),
        "X-Amoeba-Export-Rows": str(len(events)),
        "X-Amoeba-Export-Truncated": "true" if truncated else "false",
    }
    return StreamingResponse(
        render_csv(events, truncated=truncated),
        media_type="text/csv; charset=utf-8",
        headers=headers,
    )
