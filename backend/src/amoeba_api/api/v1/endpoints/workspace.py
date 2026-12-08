import base64
import binascii
from datetime import UTC, date, datetime
from decimal import Decimal
import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    authorize_business_access,
    has_permission,
    establish_tenant_context,
    list_active_business_accesses,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import ApplicationError, problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.businesses import BusinessMembershipRead, BusinessRead
from amoeba_api.schemas.common import DataResponse, ResponseMetadata
from amoeba_api.schemas.parties import WorkspacePartySummary
from amoeba_api.schemas.products import WorkspaceProductSummary
from amoeba_api.services import briefing
from amoeba_api.services.parties import PartyRole, list_parties
from amoeba_api.services.products import list_products


#: A sidebar has tens of entries; this is a ceiling against a junk payload,
#: not a product limit.
MAX_NAV_ENTRIES = 200

router = APIRouter()


def _workspace_party_cursor(party: WorkspacePartySummary) -> str:
    raw = json.dumps(
        [
            party.business_name,
            str(party.business_id),
            party.display_name,
            str(party.id),
        ],
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_workspace_party_cursor(
    cursor: str | None,
) -> tuple[str, UUID, str, UUID] | None:
    if cursor is None:
        return None
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        if not isinstance(value, list) or len(value) != 4 or not all(
            isinstance(item, str) for item in value
        ):
            raise ValueError
        return value[0], UUID(value[1]), value[2], UUID(value[3])
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as exc:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-cursor",
            title="Invalid cursor",
            detail="The cursor is not valid for this workspace party list.",
        ) from exc


async def _workspace_parties(
    *,
    role: PartyRole,
    business_id: Literal["all"] | UUID,
    search: str | None,
    cursor: str | None,
    limit: int,
    principal: Principal,
    session: AsyncSession,
    settings,
) -> DataResponse[list[WorkspacePartySummary]]:
    accesses = (
        await list_active_business_accesses(session, principal)
        if business_id == "all"
        else [await authorize_business_access(session, principal, business_id)]
    )
    after = _decode_workspace_party_cursor(cursor)
    cursor_index = None
    if after is not None:
        cursor_index = next(
            (
                index
                for index, access in enumerate(accesses)
                if access.business.id == after[1]
            ),
            None,
        )
        if cursor_index is None:
            raise ApplicationError(
                status_code=422,
                problem_type="invalid-cursor",
                title="Invalid cursor",
                detail="The cursor business is not available in this workspace.",
            )
    rows: list[WorkspacePartySummary] = []
    has_more = False
    for index, access in enumerate(accesses):
        if cursor_index is not None and index < cursor_index:
            continue
        await establish_tenant_context(session, access.business.id)
        can_edit = await has_permission(
            access, f"{role}s.write", session, settings
        )
        local_cursor = (
            (after[2], after[3]) if cursor_index == index and after is not None else None
        )
        party_page = await list_parties(
            session,
            business_id=access.business.id,
            role=role,
            search=search,
            can_write=can_edit,
            cursor=local_cursor,
            limit=limit,
        )
        has_more = has_more or party_page.has_more
        rows.extend(
            WorkspacePartySummary(
                **party.model_dump(),
                business_id=access.business.id,
                business_name=access.business.display_name,
            )
            for party in party_page.items
        )
    page = rows[:limit]
    next_cursor = _workspace_party_cursor(page[-1]) if page and (len(rows) > limit or has_more) else None
    return DataResponse(
        data=page,
        meta=ResponseMetadata(next_cursor=next_cursor) if next_cursor is not None else None,
    )


class MeProfile(BaseModel):
    id: UUID
    email: str | None
    display_name: str


@router.get(
    "/me",
    response_model=DataResponse[MeProfile],
    response_model_exclude_none=True,
    tags=["workspace"],
)
async def get_me(
    principal: Annotated[Principal, Depends(get_principal)],
) -> DataResponse[MeProfile]:
    return DataResponse(
        data=MeProfile(
            id=principal.profile_id,
            email=principal.email,
            display_name=principal.display_name,
        )
    )


@router.get(
    "/me/businesses",
    response_model=DataResponse[list[BusinessMembershipRead]],
    response_model_exclude_none=True,
    tags=["workspace"],
)
async def get_my_businesses(
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[BusinessMembershipRead]]:
    accesses = await list_active_business_accesses(session, principal)
    return DataResponse(
        data=[
            BusinessMembershipRead(
                membership_id=access.membership_id,
                business=access.business,
            )
            for access in accesses
        ]
    )


@router.get(
    "/workspace/customers",
    response_model=DataResponse[list[WorkspacePartySummary]],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["workspace", "customers"],
)
async def get_workspace_customers(
    business_id: Annotated[Literal["all"] | UUID, Query()],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    request: Request,
    search: Annotated[str | None, Query(min_length=1, max_length=500)] = None,
    cursor: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> DataResponse[list[WorkspacePartySummary]]:
    return await _workspace_parties(
        role="customer",
        business_id=business_id,
        search=search,
        cursor=cursor,
        limit=limit,
        principal=principal,
        session=session,
        settings=request.app.state.settings,
    )


@router.get(
    "/workspace/vendors",
    response_model=DataResponse[list[WorkspacePartySummary]],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["workspace", "vendors"],
)
async def get_workspace_vendors(
    business_id: Annotated[Literal["all"] | UUID, Query()],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    request: Request,
    search: Annotated[str | None, Query(min_length=1, max_length=500)] = None,
    cursor: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> DataResponse[list[WorkspacePartySummary]]:
    return await _workspace_parties(
        role="vendor",
        business_id=business_id,
        search=search,
        cursor=cursor,
        limit=limit,
        principal=principal,
        session=session,
        settings=request.app.state.settings,
    )


def _workspace_product_cursor(product: WorkspaceProductSummary) -> str:
    raw = json.dumps(
        [
            product.business_name,
            str(product.business_id),
            product.name,
            str(product.id),
        ],
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_workspace_product_cursor(
    cursor: str | None,
) -> tuple[str, UUID, str, UUID] | None:
    if cursor is None:
        return None
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        if not isinstance(value, list) or len(value) != 4 or not all(
            isinstance(item, str) for item in value
        ):
            raise ValueError
        return value[0], UUID(value[1]), value[2], UUID(value[3])
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as exc:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-cursor",
            title="Invalid cursor",
            detail="The cursor is not valid for this workspace product list.",
        ) from exc


@router.get(
    "/workspace/products",
    response_model=DataResponse[list[WorkspaceProductSummary]],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["workspace", "products"],
)
async def get_workspace_products(
    business_id: Annotated[Literal["all"] | UUID, Query()],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    request: Request,
    search: Annotated[str | None, Query(min_length=1, max_length=500)] = None,
    cursor: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> DataResponse[list[WorkspaceProductSummary]]:
    settings = request.app.state.settings
    accesses = (
        await list_active_business_accesses(session, principal)
        if business_id == "all"
        else [await authorize_business_access(session, principal, business_id)]
    )
    after = _decode_workspace_product_cursor(cursor)
    cursor_index = None
    if after is not None:
        cursor_index = next(
            (
                index
                for index, access in enumerate(accesses)
                if access.business.id == after[1]
            ),
            None,
        )
        if cursor_index is None:
            raise ApplicationError(
                status_code=422,
                problem_type="invalid-cursor",
                title="Invalid cursor",
                detail="The cursor business is not available in this workspace.",
            )
    rows: list[WorkspaceProductSummary] = []
    has_more = False
    for index, access in enumerate(accesses):
        if cursor_index is not None and index < cursor_index:
            continue
        await establish_tenant_context(session, access.business.id)
        can_edit = await has_permission(access, "products.write", session, settings)
        local_cursor = (
            (after[2], after[3]) if cursor_index == index and after is not None else None
        )
        page = await list_products(
            session,
            business_id=access.business.id,
            search=search,
            can_write=can_edit,
            cursor=local_cursor,
            limit=limit,
        )
        has_more = has_more or page.has_more
        rows.extend(
            WorkspaceProductSummary(
                **product.model_dump(),
                business_id=access.business.id,
                business_name=access.business.display_name,
            )
            for product in page.items
        )
    page_rows = rows[:limit]
    next_cursor = (
        _workspace_product_cursor(page_rows[-1])
        if page_rows and (len(rows) > limit or has_more)
        else None
    )
    return DataResponse(
        data=page_rows,
        meta=ResponseMetadata(next_cursor=next_cursor) if next_cursor is not None else None,
    )


class WorkspaceScope(BaseModel):
    business_id: str
    business_count: int


class WorkspaceMetrics(BaseModel):
    products: int
    orders: int
    open_invoices: int
    pending_approvals: int


class RecentOrder(BaseModel):
    id: UUID
    business_id: UUID
    order_number: str
    status: str
    order_date: datetime | None
    recency_at: datetime = Field(exclude=True)
    currency: str
    total: Decimal


class PendingApproval(BaseModel):
    id: UUID
    business_id: UUID
    resource_type: str
    action_key: str
    risk_level: str
    created_at: datetime


class RecentActivity(BaseModel):
    id: UUID
    business_id: UUID
    occurred_at: datetime
    actor_type: str
    action_key: str
    resource_type: str | None
    risk_level: str


class NavPlacement(BaseModel):
    view: str = Field(max_length=120)
    group: str = Field(max_length=60)


class NavPreferences(BaseModel):
    """How this person arranged their own sidebar.

    A preference, never a permission: nothing here decides what anyone may see
    or do. It rides along with the workspace payload the app already fetches,
    so following a person between browsers costs no extra round trip.
    """

    order: list[NavPlacement] = Field(default_factory=list, max_length=MAX_NAV_ENTRIES)
    collapsed: list[str] = Field(default_factory=list, max_length=MAX_NAV_ENTRIES)


class WorkspaceHome(BaseModel):
    scope: WorkspaceScope
    businesses: list[BusinessRead]
    metrics: WorkspaceMetrics
    recent_orders: list[RecentOrder]
    pending_approvals: list[PendingApproval]
    recent_activity: list[RecentActivity]
    nav_preferences: NavPreferences | None = None


METRICS_SQL = text(
    """
    SELECT
        (SELECT count(*) FROM amoeba.products
         WHERE business_id = :business_id AND archived_at IS NULL) AS product_count,
        (SELECT count(*) FROM amoeba.orders
         WHERE business_id = :business_id AND archived_at IS NULL) AS order_count,
        (SELECT count(*) FROM amoeba.invoices
         WHERE business_id = :business_id
           AND archived_at IS NULL
           AND status NOT IN ('paid', 'void', 'cancelled')) AS open_invoice_count,
        (SELECT count(*) FROM amoeba.approval_requests
         WHERE business_id = :business_id
           AND archived_at IS NULL
           AND status = 'pending')
        + (SELECT count(*) FROM amoeba.accounting_proposals
           WHERE business_id = :business_id
             AND status = 'pending') AS pending_approval_count
    """
)

RECENT_ORDERS_SQL = text(
    """
    SELECT
        id,
        business_id,
        order_number,
        status,
        order_date,
        coalesce(order_date, created_at) AS recency_at,
        currency,
        total
    FROM amoeba.orders
    WHERE business_id = :business_id
      AND archived_at IS NULL
    ORDER BY coalesce(order_date, created_at) DESC, id
    LIMIT 5
    """
)

PENDING_APPROVALS_SQL = text(
    """
    SELECT id, business_id, resource_type, action_key, risk_level, created_at
    FROM amoeba.approval_requests
    WHERE business_id = :business_id
      AND status = 'pending'
      AND archived_at IS NULL
    ORDER BY created_at DESC, id
    LIMIT 5
    """
)

RECENT_ACTIVITY_SQL = text(
    """
    SELECT
        id,
        business_id,
        occurred_at,
        actor_type,
        action_key,
        resource_type,
        risk_level
    FROM amoeba.audit_events
    WHERE business_id = :business_id
    ORDER BY occurred_at DESC, id
    LIMIT 5
    """
)


async def _read_business_home(
    session: AsyncSession,
    access: BusinessAccess,
):
    business_id = access.business.id
    await establish_tenant_context(session, business_id)
    parameters = {"business_id": business_id}
    metrics_result = await session.execute(METRICS_SQL, parameters)
    orders_result = await session.execute(RECENT_ORDERS_SQL, parameters)
    approvals_result = await session.execute(PENDING_APPROVALS_SQL, parameters)
    activity_result = await session.execute(RECENT_ACTIVITY_SQL, parameters)
    metrics = metrics_result.mappings().one_or_none() or {
        "product_count": 0,
        "order_count": 0,
        "open_invoice_count": 0,
        "pending_approval_count": 0,
    }
    return (
        metrics,
        [RecentOrder.model_validate(dict(row)) for row in orders_result.mappings().all()],
        [
            PendingApproval.model_validate(dict(row))
            for row in approvals_result.mappings().all()
        ],
        [
            RecentActivity.model_validate(dict(row))
            for row in activity_result.mappings().all()
        ],
    )


@router.get(
    "/workspace/home",
    response_model=DataResponse[WorkspaceHome],
    response_model_exclude_none=True,
    tags=["workspace"],
)
async def get_workspace_home(
    business_id: Annotated[Literal["all"] | UUID, Query()],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[WorkspaceHome]:
    if business_id == "all":
        accesses = await list_active_business_accesses(session, principal)
        scope_id = "all"
    else:
        accesses = [
            await authorize_business_access(session, principal, business_id)
        ]
        scope_id = str(business_id)

    metrics = WorkspaceMetrics(
        products=0,
        orders=0,
        open_invoices=0,
        pending_approvals=0,
    )
    recent_orders: list[RecentOrder] = []
    pending_approvals: list[PendingApproval] = []
    recent_activity: list[RecentActivity] = []
    for access in accesses:
        business_metrics, orders, approvals, activity = await _read_business_home(
            session, access
        )
        metrics.products += business_metrics["product_count"]
        metrics.orders += business_metrics["order_count"]
        metrics.open_invoices += business_metrics["open_invoice_count"]
        metrics.pending_approvals += business_metrics["pending_approval_count"]
        recent_orders.extend(orders)
        pending_approvals.extend(approvals)
        recent_activity.extend(activity)

    recent_orders.sort(key=lambda item: item.recency_at, reverse=True)
    pending_approvals.sort(key=lambda item: item.created_at, reverse=True)
    recent_activity.sort(key=lambda item: item.occurred_at, reverse=True)
    return DataResponse(
        data=WorkspaceHome(
            scope=WorkspaceScope(
                business_id=scope_id,
                business_count=len(accesses),
            ),
            businesses=[access.business for access in accesses],
            metrics=metrics,
            recent_orders=recent_orders[:5],
            pending_approvals=pending_approvals[:5],
            recent_activity=recent_activity[:5],
            nav_preferences=await _nav_preferences(session, principal),
        )
    )


async def _nav_preferences(
    session: AsyncSession, principal: Principal
) -> NavPreferences | None:
    """This person's own sidebar arrangement, or None if they never changed it.

    Anything stored that no longer parses is treated as "never changed" rather
    than as an error: a sidebar is not worth failing a workspace load over.
    """
    stored = (await session.execute(text(
        "SELECT nav_preferences FROM amoeba.user_profiles WHERE id = :id"
    ), {"id": principal.profile_id})).scalar_one_or_none()
    if not stored:
        return None
    raw = json.loads(stored) if isinstance(stored, str) else stored
    try:
        return NavPreferences.model_validate(raw)
    except ValidationError:
        return None


@router.put(
    "/me/nav-preferences",
    response_model=DataResponse[NavPreferences],
    tags=["workspace"],
)
async def put_nav_preferences(
    payload: NavPreferences,
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[NavPreferences]:
    """Save how you arranged your own sidebar.

    Only ever your own row: the profile comes from the token, never from the
    request, so this cannot rearrange anyone else's navigation.
    """
    await session.execute(text("""
        UPDATE amoeba.user_profiles
        SET nav_preferences = CAST(:preferences AS jsonb), updated_at = now()
        WHERE id = :id
    """), {"id": principal.profile_id, "preferences": payload.model_dump_json()})
    await session.commit()
    return DataResponse(data=payload)


# ---------------------------------------------------------------------------
# The Captain's Briefing
# ---------------------------------------------------------------------------
#
# `GET /workspace/home` above answers "how much is there". The briefing answers
# "what needs me, what happened, where does the money stand" — and follows this
# route's rollup and permission shape exactly: membership from
# `list_active_business_accesses` or `authorize_business_access`, tenant context
# established per business before anything is read, and nothing in the payload
# drawn from a business the caller does not belong to.


class BriefingAmount(BaseModel):
    """Money, per currency, never summed across currencies.

    `count` is how many documents make up this currency's amount. Counts add
    across currencies; amounts never do, because Amoeba does not convert.
    """

    currency: str
    amount: Decimal
    count: int


class BriefingFigure(BaseModel):
    """One money figure, or the reason there is no figure to report.

    `available = false` is not zero. "No bank account is mapped to a ledger
    account" and "the balance is zero" are different facts with different
    fixes, and a home screen that printed 0.00 for the first would be
    asserting something nobody computed.
    """

    amounts: list[BriefingAmount]
    available: bool
    unavailable_reason: str | None = None


class AttentionItem(BaseModel):
    """One line under "What needs you", already ranked by the server.

    `actionable` is the caller's own authority, decided the same way the
    Approval Center decides it. A line this person cannot act on is still
    shown — it is why work is stuck — but it says so instead of offering a
    control the API would refuse.
    """

    #: Stable per line (`briefing.item_id`); what a dismissal names.
    id: str
    key: str
    business_id: UUID
    business_name: str
    title: str
    detail: str
    count: int | None = None
    amounts: list[BriefingAmount] = Field(default_factory=list)
    #: The oldest thing in this group, when there is a timestamp for it.
    oldest_at: datetime | None = None
    #: The same, when the source carries a date rather than an instant.
    oldest_on: date | None = None
    severity: Literal["critical", "high", "medium", "low"]
    #: An app path. `None` when there is no screen that resolves this.
    href: str | None = None
    actionable: bool
    blocked_reason: str | None = None


class BriefingApproval(BaseModel):
    """One named approval behind the approvals line."""

    kind: str
    id: UUID
    business_id: UUID
    business_name: str
    title: str
    summary: str
    risk_level: str
    created_at: datetime
    expires_at: datetime | None = None
    can_decide: bool
    blocked_reason: str | None = None
    href: str


class NeedsYou(BaseModel):
    items: list[AttentionItem]
    #: Every line, including the ones this person cannot act on.
    total: int
    #: How many of them they can act on themselves.
    actionable: int
    approvals: list[BriefingApproval]


class BriefingEvent(BaseModel):
    """One line under "What happened since you last looked"."""

    key: str
    business_id: UUID
    business_name: str
    title: str
    detail: str
    count: int
    amounts: list[BriefingAmount] = Field(default_factory=list)
    at: datetime | None = None
    href: str | None = None


class SinceLastSeen(BaseModel):
    """The window that ended at the previous watermark.

    `first_visit` is true when `user_profiles.last_seen_at` was null: there is
    no window, and the briefing says so rather than inventing one. `quiet` is
    true when the window is real and nothing happened in it — also a fact, and
    not padded out with anything.
    """

    first_visit: bool
    window_start: datetime | None = None
    window_end: datetime
    quiet: bool
    events: list[BriefingEvent]


class CashAccount(BaseModel):
    bank_account_id: UUID
    account_name: str
    bank_name: str | None = None
    currency: str
    #: Posted journal lines against the mapped ledger account, in this
    #: account's own currency. `None` when the briefing did not read this
    #: currency's ledger: a business trading in more currencies than the
    #: briefing compares gets the Finance screen for the rest, rather than a
    #: balance that quietly mixed them.
    ledger_balance: Decimal | None = None
    ledger_account_code: str | None = None
    #: False when no statement has ever been imported for this account, which
    #: is why `ties` cannot be read as "reconciled".
    has_statement_data: bool
    ties: bool


class PeriodFigures(BaseModel):
    date_from: date
    date_to: date
    income: Decimal
    expenses: Decimal
    net_profit: Decimal
    #: How many accounts carried posted activity. Zero means nothing was
    #: posted in this currency in this period — not that the result was zero.
    posted_lines: int


class MonthComparison(BaseModel):
    currency: str
    this_month: PeriodFigures
    last_month: PeriodFigures


class MoneyForBusiness(BaseModel):
    """Where one business's money stands.

    Kept per business even in the "all businesses" rollup. These are separate
    legal entities with their own ledgers; consolidating them would be a
    statement about a group that nobody has asked Amoeba to prepare.
    """

    business_id: UUID
    business_name: str
    base_currency: str
    cash: BriefingFigure
    cash_accounts: list[CashAccount]
    receivable_outstanding: BriefingFigure
    receivable_overdue: BriefingFigure
    payable_outstanding: BriefingFigure
    payable_overdue: BriefingFigure
    months: list[MonthComparison]


class WorkspaceBriefing(BaseModel):
    scope: WorkspaceScope
    businesses: list[BusinessRead]
    generated_at: datetime
    needs_you: NeedsYou
    since_last_seen: SinceLastSeen
    money: list[MoneyForBusiness]


@router.get(
    "/workspace/briefing",
    response_model=DataResponse[WorkspaceBriefing],
    # The other workspace routes drop their nulls; this one keeps them. A
    # missing `window_start` and a null one read the same in JSON but not in
    # the client, and "there was no window" is the answer a first visit has to
    # give. Same for `unavailable_reason` and `ledger_balance`: an absent
    # figure is the point, so it is sent rather than omitted.
    response_model_exclude_none=False,
    responses=problem_responses([404]),
    tags=["workspace"],
)
async def get_workspace_briefing(
    business_id: Annotated[Literal["all"] | UUID, Query()],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    request: Request,
) -> DataResponse[WorkspaceBriefing]:
    """Everything the home screen shows, in one request.

    The watermark is read *before* any business is looked at and advanced
    *after* everything has been read, and the window returned is the one that
    ended at the previous value. Advancing first and then reading would hand
    somebody returning after two days an empty briefing, which is the failure
    mode this whole screen exists to avoid.
    """
    if business_id == "all":
        accesses = await list_active_business_accesses(session, principal)
        scope_id = "all"
    else:
        accesses = [await authorize_business_access(session, principal, business_id)]
        scope_id = str(business_id)

    now = datetime.now(UTC)
    visit = await briefing.read_watermark(session, profile_id=principal.profile_id)
    # A reload continues the visit and shows the same window; a later return
    # starts one at the previous read.
    same_visit = briefing.is_the_same_visit(visit, now=now)
    window_start = briefing.window_start_for(visit, same_visit=same_visit)

    attention: list[dict] = []
    approvals: list[dict] = []
    events: list[dict] = []
    money: list[dict] = []
    for access in accesses:
        await establish_tenant_context(session, access.business.id)
        result = await briefing.for_business(
            session,
            access=access,
            principal=principal,
            settings=request.app.state.settings,
            now=now,
            since=window_start,
        )
        attention.extend(result.needs_you)
        approvals.extend(result.approvals)
        events.extend(result.since)
        money.append(result.money)

    await briefing.record_read(
        session,
        profile_id=principal.profile_id,
        now=now,
        window_start=window_start,
    )
    await session.commit()

    ranked = briefing.rank(attention)
    approvals.sort(key=lambda item: item["created_at"], reverse=True)
    # Newest first among the events that carry a time, then the rest by
    # business. Several sources only count what happened in the window and
    # have no single instant to show for it, and those must not sort as if
    # they happened at the epoch.
    dated = sorted(
        (event for event in events if event["at"] is not None),
        key=lambda event: event["at"],
        reverse=True,
    )
    undated = sorted(
        (event for event in events if event["at"] is None),
        key=lambda event: (event["business_name"], event["key"]),
    )
    events = [*dated, *undated]
    return DataResponse(
        data=WorkspaceBriefing(
            scope=WorkspaceScope(business_id=scope_id, business_count=len(accesses)),
            businesses=[access.business for access in accesses],
            generated_at=now,
            needs_you=NeedsYou(
                items=[AttentionItem.model_validate(item) for item in ranked],
                total=len(ranked),
                actionable=sum(1 for item in ranked if item["actionable"]),
                approvals=[
                    BriefingApproval.model_validate(item)
                    for item in approvals[: briefing.APPROVALS_SHOWN]
                ],
            ),
            since_last_seen=SinceLastSeen(
                first_visit=window_start is None,
                window_start=window_start,
                window_end=now,
                quiet=window_start is not None and not events,
                events=[BriefingEvent.model_validate(event) for event in events],
            ),
            money=[MoneyForBusiness.model_validate(item) for item in money],
        )
    )
