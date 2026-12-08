from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    get_tenant_business_access,
    list_active_business_accesses,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.businesses import BusinessRead
from amoeba_api.schemas.common import DataResponse

router = APIRouter()


@router.get(
    "/businesses",
    response_model=DataResponse[list[BusinessRead]],
    response_model_exclude_none=True,
    tags=["businesses"],
)
async def list_businesses(
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[BusinessRead]]:
    accesses = await list_active_business_accesses(session, principal)
    return DataResponse(data=[access.business for access in accesses])


@router.get(
    "/businesses/{business_id}",
    response_model=DataResponse[BusinessRead],
    response_model_exclude_none=True,
    tags=["businesses"],
)
async def get_business(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[BusinessRead]:
    result = await session.execute(
        text(
            """
            SELECT
                id,
                legal_name,
                display_name,
                slug,
                business_type,
                country_code,
                timezone,
                base_currency,
                status
            FROM amoeba.businesses
            WHERE id = :business_id
              AND archived_at IS NULL
            """
        ),
        {"business_id": access.business.id},
    )
    row = result.mappings().one_or_none()
    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="business-not-found",
            title="Business not found",
            detail="The business does not exist or is not available to this user.",
        )
    return DataResponse(data=BusinessRead.model_validate(dict(row)))
