"""Routes for the Setup screen — what this deployment still needs to be told.

Amoeba's own production instance had no Google OAuth client and no Anthropic
key, so "Connect Gmail" failed at Google with a message about a missing
`client_id` and nothing here said why. These three routes are the other half of
the fix (docs/features/setup-configuration.md): they say what is configured,
where each value came from, and what stops working while it is missing.

Two rules hold absolutely:

* **A value is never returned.** Not for the secrets, and not for the settings
  that are not secret either. What comes back is `configured`, the `source`,
  and — for the client ID, the public app URL and the two Pub/Sub values — a
  hint.
* **An environment variable wins.** A deployment configured the old way sees
  `source: "environment"` and cannot be reconfigured through the API.

These paths carry no `business_id`, because what they configure is the
deployment rather than a business: one Google client and one Anthropic key
serve the whole installation. Reading still takes an active membership, and
writing takes `deployment.configure` on one of the caller's memberships — the
business that membership belongs to is where the audit event is recorded.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    DEPLOYMENT_CONFIGURE_PERMISSION,
    BusinessAccess,
    configuring_access,
    establish_tenant_context,
    list_active_business_accesses,
    no_membership,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services import deployment_settings

router = APIRouter()

#: Named once, in `api/dependencies.py`, so these routes and the scheduled-job
#: controls cannot drift apart.
CONFIGURE_PERMISSION = DEPLOYMENT_CONFIGURE_PERMISSION


class SetupSetting(BaseModel):
    """One row of the Setup screen. Deliberately has no `value` field."""

    key: str
    label: str
    description: str
    #: The environment variable that would take precedence over a stored value.
    env_var: str
    source: Literal["environment", "database", "unset"]
    configured: bool
    #: All that may be shown of the value: `null` for every secret, the public
    #: app URL and the two Pub/Sub values in full, the last characters of the
    #: Google client ID.
    hint: str | None
    #: What stops working while this is unset.
    required_for: str
    #: False for `token_encryption_key` and `google_scheduler_token`, which can
    #: only come from the environment.
    editable: bool
    #: Whether the value must never be shown at all. Stated so the screen does
    #: not have to know which keys are credentials.
    secret: bool
    #: `"text"` for everything that is typed in, `"boolean"` for a switch whose
    #: only values are `on` and `off`. The screen renders the second as two
    #: buttons, and does not count an unset one as a missing credential: for a
    #: switch, off is an answer.
    kind: Literal["text", "boolean"] = "text"


class SetupValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Bounds and shape are checked in `deployment_settings`, so a rejection
    #: explains the rule without ever quoting what was sent.
    value: str


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


async def _any_membership(
    session: AsyncSession, principal: Principal
) -> BusinessAccess:
    accesses = await list_active_business_accesses(session, principal)
    if not accesses:
        raise no_membership()
    return accesses[0]


async def _configurer(
    session: AsyncSession, principal: Principal, request: Request
) -> BusinessAccess:
    """The caller's membership that holds `deployment.configure`.

    Shared with the scheduled-job controls (`api/dependencies.py`
    `configuring_access`), which configure the same deployment.
    """
    return await configuring_access(session, principal, request.app.state.settings)


async def _rows(session: AsyncSession, request: Request) -> list[SetupSetting]:
    return [
        SetupSetting(**entry)
        for entry in await deployment_settings.status(
            session, settings=request.app.state.settings
        )
    ]


@router.get(
    "/setup",
    response_model=DataResponse[list[SetupSetting]],
    responses=problem_responses([404]),
    tags=["setup"],
)
async def get_setup(
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[SetupSetting]]:
    """What this deployment has been configured with. Never a value."""
    access = await _any_membership(session, principal)
    # Read under the role a real request runs as, so the table's RLS policy is
    # the one being exercised here rather than the owner's bypass.
    await establish_tenant_context(session, access.business.id)
    return DataResponse(data=await _rows(session, request))


@router.put(
    "/setup/{key}",
    response_model=DataResponse[SetupSetting],
    responses=problem_responses([403, 404, 422, 503]),
    tags=["setup"],
)
async def put_setup(
    key: str,
    payload: SetupValue,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[SetupSetting]:
    """Store a value for this deployment, encrypted. The value is not echoed."""
    access = await _configurer(session, principal, request)
    await establish_tenant_context(session, access.business.id)
    # The row as it now stands, built before the commit: the tenant context is
    # transaction-scoped, so a read afterwards would run outside it.
    row = await deployment_settings.put(
        session,
        key,
        payload.value,
        principal,
        business_id=access.business.id,
        request_id=_request_id(request),
        settings=request.app.state.settings,
    )
    await session.commit()
    return DataResponse(data=SetupSetting(**row))


@router.delete(
    "/setup/{key}",
    response_model=DataResponse[SetupSetting],
    responses=problem_responses([403, 404, 422]),
    tags=["setup"],
)
async def delete_setup(
    key: str,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[SetupSetting]:
    """Stop storing a value. What the environment says, if anything, takes over."""
    access = await _configurer(session, principal, request)
    await establish_tenant_context(session, access.business.id)
    row = await deployment_settings.delete(
        session,
        key,
        principal,
        business_id=access.business.id,
        request_id=_request_id(request),
        settings=request.app.state.settings,
    )
    await session.commit()
    return DataResponse(data=SetupSetting(**row))
