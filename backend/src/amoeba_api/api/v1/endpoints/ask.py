"""Ask Amoeba — questions typed into the home screen's search box.

Asking takes membership, like reading: the agent acts as the person asking, so
what it can look up is exactly what they could open themselves, and nothing it
does changes the books. The AI budget applies — a spent budget is a 402, a
paused agent a 409, both the runtime's own problem responses.

Every response is built before the commit: the tenant context is
transaction-scoped, so a read after commit would run outside it.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess, get_tenant_business_access
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services import ask as service

router = APIRouter()


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=service.MAX_QUESTION_LENGTH)
    #: Continue an earlier conversation of yours; omit to start a new one.
    conversation_id: UUID | None = None


@router.post(
    "/businesses/{business_id}/ask",
    responses=problem_responses([402, 404, 409, 422, 503]),
    tags=["ask"],
)
async def post_ask(
    payload: AskRequest,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Answer a question about this business, citing the records used."""
    data = await service.ask(
        session,
        access=access,
        principal=principal,
        question=payload.question,
        conversation_id=payload.conversation_id,
    )
    if data["status"] == "budget_exceeded":
        # The run and what it spent are kept; the answer is the refusal.
        refusal = await service.budget_refusal(session, business_id=access.business.id)
        await session.commit()
        raise refusal
    await session.commit()
    return DataResponse(data=data)


@router.get(
    "/businesses/{business_id}/ask/conversations/{conversation_id}",
    responses=problem_responses([404]),
    tags=["ask"],
)
async def get_ask_conversation(
    conversation_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[dict]:
    """Your turns in one conversation, oldest first. Only ever your own."""
    data = await service.get_conversation(
        session,
        business_id=access.business.id,
        user_id=principal.profile_id,
        conversation_id=conversation_id,
    )
    return DataResponse(data=data)
