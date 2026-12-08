"""Workspace search — what the home screen's search box actually does."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess, get_tenant_business_access
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services.search import search_business

router = APIRouter()


@router.get("/businesses/{business_id}/search", tags=["workspace"])
async def search(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    q: Annotated[str, Query(min_length=0, max_length=200)] = "",
) -> DataResponse[dict]:
    """Records matching `q` across this business.

    Read-only and business-scoped, so it takes the same access check as any
    other read here and no additional permission. It returns what exists, never
    an interpretation of it — the box says "Ask Amoeba anything", and what it
    honestly does is find things.
    """
    return DataResponse(
        data=await search_business(session, business_id=access.business.id, query=q)
    )
