"""Shared HTTP route registration for customer and vendor parties."""

import base64
import binascii
import json

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import JSONResponse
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
from amoeba_api.schemas.parties import (
    PartyArchive,
    PartyCreate,
    PartyDetail,
    PartyPatch,
    PartySummary,
)
from amoeba_api.services.parties import (
    PartyRole,
    archive_party_role,
    create_party,
    get_party_detail,
    list_parties,
    update_party,
)


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def _party_list_cursor(party: PartySummary) -> str:
    raw = json.dumps([party.display_name, str(party.id)], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _decode_party_list_cursor(cursor: str | None) -> tuple[str, UUID] | None:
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
            detail="The cursor is not valid for this party list.",
        ) from exc


def register_party_routes(*, role: PartyRole) -> APIRouter:
    """Create a concrete router while keeping all role logic in one service."""
    router = APIRouter()
    plural = f"{role}s"
    permission = f"{plural}.write"
    base_path = f"/businesses/{{business_id}}/{plural}"

    @router.get(
        base_path,
        response_model=DataResponse[list[PartySummary]],
        response_model_exclude_none=True,
        responses=problem_responses([404]),
        tags=[plural],
        name=f"list_{plural}",
    )
    async def list_role_parties(
        request: Request,
        access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
        session: Annotated[AsyncSession, Depends(get_session)],
        search: Annotated[str | None, Query(min_length=1, max_length=500)] = None,
        cursor: Annotated[str | None, Query(min_length=1)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> DataResponse[list[PartySummary]]:
        can_edit = await has_permission(
            access, permission, session, request.app.state.settings
        )
        party_page = await list_parties(
            session,
            business_id=access.business.id,
            role=role,
            search=search,
            can_write=can_edit,
            cursor=_decode_party_list_cursor(cursor),
            limit=limit,
        )
        next_cursor = (
            _party_list_cursor(party_page.items[-1]) if party_page.has_more else None
        )
        return DataResponse(
            data=party_page.items,
            meta=ResponseMetadata(next_cursor=next_cursor)
            if next_cursor is not None
            else None,
        )

    @router.get(
        f"{base_path}/{{party_id}}",
        response_model=DataResponse[PartyDetail],
        response_model_exclude_none=True,
        responses=problem_responses([404]),
        tags=[plural],
        name=f"get_{role}",
    )
    async def get_role_party(
        party_id: UUID,
        request: Request,
        access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> DataResponse[PartyDetail]:
        can_edit = await has_permission(
            access, permission, session, request.app.state.settings
        )
        return DataResponse(
            data=await get_party_detail(
                session,
                business_id=access.business.id,
                party_id=party_id,
                role=role,
                can_write=can_edit,
            )
        )

    @router.post(
        base_path,
        response_model=DataResponse[PartyDetail],
        response_model_exclude_none=True,
        status_code=status.HTTP_201_CREATED,
        responses=problem_responses([404, 409]),
        tags=[plural],
        name=f"create_{role}",
    )
    async def create_role_party(
        payload: PartyCreate,
        request: Request,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
        ],
        access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
        principal: Annotated[Principal, Depends(get_principal)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> DataResponse[PartyDetail] | JSONResponse:
        await require_permission(access, permission, session, request.app.state.settings)
        response_status, response_body = await create_party(
            session,
            access=access,
            role=role,
            payload=payload,
            idempotency_key=idempotency_key,
            principal=principal,
            request_id=_request_id(request),
        )
        await session.commit()
        if response_status != status.HTTP_201_CREATED:
            return JSONResponse(status_code=response_status, content=response_body)
        return DataResponse(data=PartyDetail.model_validate(response_body["data"]))

    @router.patch(
        f"{base_path}/{{party_id}}",
        response_model=DataResponse[PartyDetail],
        response_model_exclude_none=True,
        responses=problem_responses([404, 409]),
        tags=[plural],
        name=f"update_{role}",
    )
    async def update_role_party(
        party_id: UUID,
        payload: PartyPatch,
        request: Request,
        access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
        principal: Annotated[Principal, Depends(get_principal)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> DataResponse[PartyDetail]:
        await require_permission(access, permission, session, request.app.state.settings)
        party = await update_party(
            session,
            access=access,
            role=role,
            party_id=party_id,
            payload=payload,
            principal=principal,
            request_id=_request_id(request),
        )
        await session.commit()
        return DataResponse(data=party)

    @router.post(
        f"{base_path}/{{party_id}}/archive",
        response_model=DataResponse[PartyDetail],
        response_model_exclude_none=True,
        responses=problem_responses([404, 409]),
        tags=[plural],
        name=f"archive_{role}",
    )
    async def archive_role_party(
        party_id: UUID,
        payload: PartyArchive,
        request: Request,
        access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
        principal: Annotated[Principal, Depends(get_principal)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> DataResponse[PartyDetail]:
        await require_permission(access, permission, session, request.app.state.settings)
        party = await archive_party_role(
            session,
            access=access,
            role=role,
            party_id=party_id,
            payload=payload,
            principal=principal,
            request_id=_request_id(request),
        )
        await session.commit()
        return DataResponse(data=party)

    return router
