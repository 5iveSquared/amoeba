"""Routes for the Amoeba tax domain — periods, the review queue, and Tax Prep."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import (
    BusinessAccess,
    get_tenant_business_access,
    require_permission,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import ApplicationError, problem_responses
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.schemas.tax import (
    PromotionCandidate,
    PromotionRequest,
    ProposalDecision,
    ProposalDetail,
    ReviewItemDetail,
    RuleDetail,
    TaxCodeSummary,
    TaxPeriodSummary,
)
from amoeba_api.services.accounting_agent import (
    apply_rules_to_open_items,
    approve_proposal,
    list_proposals,
    list_rules,
    promote_rule,
    promotion_candidates,
    propose_for_open_items,
    reject_proposal,
    revoke_rule,
)
from amoeba_api.services import tax as tax_service
from amoeba_api.services import tax_prep
from amoeba_api.services.agent_runtime.recording import recorded_run
from amoeba_api.services.tax_periods import (
    list_periods,
    list_review_items,
    set_period_lock,
)

router = APIRouter()


@router.get(
    "/businesses/{business_id}/tax-codes",
    response_model=DataResponse[list[TaxCodeSummary]],
    response_model_exclude_none=True,
    tags=["tax"],
)
async def get_tax_codes(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    direction: Annotated[Literal["input", "output"] | None, Query()] = None,
) -> DataResponse[list[TaxCodeSummary]]:
    """Tax codes a document line in this business can be taxed under.

    `direction=output` is the sales side (invoices, orders); `input` is the
    purchase side (bills). Reading them is not a tax mutation, so this needs
    only the tenant access every other read on this router needs.
    """
    codes = await tax_service.list_tax_codes(
        session, business_id=access.business.id, direction=direction
    )
    return DataResponse(data=[TaxCodeSummary.model_validate(code) for code in codes])


@router.get(
    "/businesses/{business_id}/tax-periods",
    response_model=DataResponse[list[TaxPeriodSummary]],
    response_model_exclude_none=True,
    tags=["tax"],
)
async def get_tax_periods(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[TaxPeriodSummary]]:
    periods = await list_periods(session, business_id=access.business.id)
    return DataResponse(data=[TaxPeriodSummary.model_validate(p) for p in periods])


@router.post(
    "/businesses/{business_id}/tax-periods/{period_id}/lock",
    response_model=DataResponse[TaxPeriodSummary],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["tax"],
)
async def post_lock_tax_period(
    period_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[TaxPeriodSummary]:
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    period = await set_period_lock(
        session,
        business_id=access.business.id,
        period_id=period_id,
        locked=True,
        principal=principal,
    )
    await session.commit()
    return DataResponse(data=TaxPeriodSummary.model_validate(period))


@router.post(
    "/businesses/{business_id}/tax-periods/{period_id}/unlock",
    response_model=DataResponse[TaxPeriodSummary],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["tax"],
)
async def post_unlock_tax_period(
    period_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[TaxPeriodSummary]:
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    period = await set_period_lock(
        session,
        business_id=access.business.id,
        period_id=period_id,
        locked=False,
        principal=principal,
    )
    await session.commit()
    return DataResponse(data=TaxPeriodSummary.model_validate(period))


@router.get(
    "/businesses/{business_id}/accounting/review-items",
    response_model=DataResponse[list[ReviewItemDetail]],
    response_model_exclude_none=True,
    tags=["tax"],
)
async def get_review_items(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    status_filter: Annotated[str, Query(alias="status")] = "open",
) -> DataResponse[list[ReviewItemDetail]]:
    items = await list_review_items(
        session, business_id=access.business.id, status=status_filter
    )
    return DataResponse(data=[ReviewItemDetail.model_validate(i) for i in items])


# ---------------------------------------------------------------------------
# The accounting agent — proposes, never posts
# ---------------------------------------------------------------------------


@router.post(
    "/businesses/{business_id}/accounting/agent/run",
    response_model=DataResponse[list[ProposalDetail]],
    response_model_exclude_none=True,
    tags=["tax"],
)
async def post_run_accounting_agent(
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[ProposalDetail]]:
    """Diagnose the open review queue and draft fixes.

    Applies any promoted rules first, then proposes for whatever is left. This
    writes proposals only — nothing posts without a human decision.
    """
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    # Recorded as a run of the `accounting` agent. It makes no model call, so
    # it costs nothing and is not held to the AI budget — but a paused agent
    # does not run.
    async with recorded_run(
        session,
        business_id=access.business.id,
        agent_key="accounting",
        trigger_type="manual",
        input={"requested_by_user_id": str(principal.profile_id)},
        enforce_budget=False,
    ) as run:
        await apply_rules_to_open_items(
            session, business_id=access.business.id, principal=principal
        )
        created = await propose_for_open_items(session, business_id=access.business.id)
        run.step("propose", None, {"created": [str(pid) for pid in created]})
        run.set_output({"proposals_created": len(created)})
    # Read before committing: the commit ends the transaction that carries the
    # tenant context, and row-level security would then hide every proposal.
    pending = await list_proposals(session, business_id=access.business.id, status="pending")
    response = DataResponse(data=[ProposalDetail.model_validate(p) for p in pending])
    await session.commit()
    return response


@router.get(
    "/businesses/{business_id}/accounting/proposals",
    response_model=DataResponse[list[ProposalDetail]],
    response_model_exclude_none=True,
    tags=["tax"],
)
async def get_proposals(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    status_filter: Annotated[str, Query(alias="status")] = "pending",
) -> DataResponse[list[ProposalDetail]]:
    proposals = await list_proposals(
        session, business_id=access.business.id, status=status_filter
    )
    return DataResponse(data=[ProposalDetail.model_validate(p) for p in proposals])


@router.post(
    "/businesses/{business_id}/accounting/proposals/{proposal_id}/approve",
    response_model=DataResponse[ProposalDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409, 422]),
    tags=["tax"],
)
async def post_approve_proposal(
    proposal_id: UUID,
    payload: ProposalDecision,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ProposalDetail]:
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    proposal = await approve_proposal(
        session,
        business_id=access.business.id,
        proposal_id=proposal_id,
        principal=principal,
        note=payload.note,
    )
    await session.commit()
    return DataResponse(data=ProposalDetail.model_validate(proposal))


@router.post(
    "/businesses/{business_id}/accounting/proposals/{proposal_id}/reject",
    response_model=DataResponse[ProposalDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404, 409]),
    tags=["tax"],
)
async def post_reject_proposal(
    proposal_id: UUID,
    payload: ProposalDecision,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[ProposalDetail]:
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    proposal = await reject_proposal(
        session,
        business_id=access.business.id,
        proposal_id=proposal_id,
        principal=principal,
        note=payload.note,
    )
    await session.commit()
    return DataResponse(data=ProposalDetail.model_validate(proposal))


# ---------------------------------------------------------------------------
# Earning autonomy — the agent asks, a person decides
# ---------------------------------------------------------------------------


@router.get(
    "/businesses/{business_id}/accounting/rules/candidates",
    response_model=DataResponse[list[PromotionCandidate]],
    response_model_exclude_none=True,
    tags=["tax"],
)
async def get_promotion_candidates(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[PromotionCandidate]]:
    """Patterns the agent would like permission to handle by itself."""
    candidates = await promotion_candidates(session, business_id=access.business.id)
    return DataResponse(data=[PromotionCandidate.model_validate(c) for c in candidates])


@router.get(
    "/businesses/{business_id}/accounting/rules",
    response_model=DataResponse[list[RuleDetail]],
    response_model_exclude_none=True,
    tags=["tax"],
)
async def get_rules(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[list[RuleDetail]]:
    rules = await list_rules(session, business_id=access.business.id)
    return DataResponse(data=[RuleDetail.model_validate(r) for r in rules])


@router.post(
    "/businesses/{business_id}/accounting/rules",
    response_model=DataResponse[RuleDetail],
    response_model_exclude_none=True,
    responses=problem_responses([422]),
    tags=["tax"],
)
async def post_promote_rule(
    payload: PromotionRequest,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[RuleDetail]:
    """Grant the agent standing permission for one pattern."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    rule = await promote_rule(
        session,
        business_id=access.business.id,
        pattern_key=payload.pattern_key,
        principal=principal,
    )
    await session.commit()
    return DataResponse(data=RuleDetail.model_validate(rule))


@router.post(
    "/businesses/{business_id}/accounting/rules/{rule_id}/revoke",
    response_model=DataResponse[RuleDetail],
    response_model_exclude_none=True,
    responses=problem_responses([404]),
    tags=["tax"],
)
async def post_revoke_rule(
    rule_id: UUID,
    request: Request,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DataResponse[RuleDetail]:
    """Withdraw a delegation. Always available, effective immediately."""
    await require_permission(access, "accounting.write", session, request.app.state.settings)
    rule = await revoke_rule(
        session, business_id=access.business.id, rule_id=rule_id, principal=principal
    )
    await session.commit()
    return DataResponse(data=RuleDetail.model_validate(rule))


# ---------------------------------------------------------------------------
# Tax Prep — a period's figures, the lines behind them, and what is blocking
#
# Amoeba does not file returns and does not estimate. Every figure comes from
# `tax_transactions` joined to posted journal entries; anything that cannot be
# traced that way is reported separately rather than rolled into a zero. All
# three routes need only membership: they read the business's own posted
# records and change nothing.
# ---------------------------------------------------------------------------


async def _tax_prep_period(
    session: AsyncSession, *, access: BusinessAccess, period_id: UUID | None
) -> tuple[dict | None, str]:
    return await tax_prep.resolve_period(
        session, business_id=access.business.id, period_id=period_id
    )


@router.get(
    "/businesses/{business_id}/tax-prep",
    responses=problem_responses([404, 422]),
    tags=["tax"],
)
async def get_tax_prep(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    period_id: Annotated[UUID | None, Query(description="Defaults to the most recent ended period")] = None,
) -> DataResponse[dict]:
    """One period's tax, its breakdown by tax code, and its readiness.

    With no `period_id`, the most recent period that has already ended is used
    — tax prep is work on a period that is over, so a month still collecting
    documents is never what someone lands on. `period_selected_by` says which
    rule chose it, and `period` is null when the business has no periods yet.
    """
    period, selected_by = await _tax_prep_period(
        session, access=access, period_id=period_id
    )
    if period is None:
        return DataResponse(data={
            "period": None,
            "period_selected_by": selected_by,
            "message": (
                "This business has no tax periods yet. The first one appears on "
                "its own when a document with tax is posted."
            ),
        })
    figures = await tax_prep.summary(session, business_id=access.business.id, period=period)
    checklist = await tax_prep.readiness(
        session,
        business_id=access.business.id,
        business_name=access.business.display_name,
        period=period,
    )
    return DataResponse(data={
        "period": tax_prep.period_json(period),
        "period_selected_by": selected_by,
        **figures,
        "readiness": checklist,
    })


@router.get(
    "/businesses/{business_id}/tax-prep/transactions",
    responses=problem_responses([404, 422]),
    tags=["tax"],
)
async def get_tax_prep_transactions(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    period_id: Annotated[UUID | None, Query()] = None,
    direction: Annotated[str | None, Query(pattern="^(input|output|neutral)$")] = None,
    tax_code_id: Annotated[UUID | None, Query()] = None,
    before: Annotated[
        str | None, Query(max_length=80, description="`next_cursor` from the previous page")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=tax_prep.MAX_PAGE_SIZE)] = tax_prep.DEFAULT_PAGE_SIZE,
) -> DataResponse[dict]:
    """The individual tax lines behind the totals, newest first, keyset-paged."""
    period, selected_by = await _tax_prep_period(
        session, access=access, period_id=period_id
    )
    if period is None:
        return DataResponse(data={
            "period": None,
            "period_selected_by": selected_by,
            "transactions": [],
            "next_cursor": None,
            "limit": tax_prep.clamp_limit(limit),
            "filters": {},
        })
    page = await tax_prep.list_transactions(
        session,
        business_id=access.business.id,
        period=period,
        filters=tax_prep.LineFilters(direction=direction, tax_code_id=tax_code_id),
        before=before,
        limit=limit,
    )
    page["period_selected_by"] = selected_by
    return DataResponse(data=page)


@router.get(
    "/businesses/{business_id}/tax-prep/export.csv",
    responses=problem_responses([404, 422]),
    response_class=StreamingResponse,
    tags=["tax"],
)
async def export_tax_prep(
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    _principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    period_id: Annotated[UUID | None, Query()] = None,
) -> StreamingResponse:
    """The period's tax lines as CSV, with the period's totals under them.

    Rows are read in full before streaming starts, so the database session is
    finished with before the response begins — the same shape as the audit
    export, and for the same reason.
    """
    period, _selected_by = await _tax_prep_period(
        session, access=access, period_id=period_id
    )
    if period is None:
        raise ApplicationError(
            status_code=404,
            problem_type="tax-period-not-found",
            title="No tax period to export",
            detail=(
                "This business has no tax periods yet, so there is nothing to "
                "export. The first period appears when a document with tax is posted."
            ),
        )
    lines, truncated = await tax_prep.export_rows(
        session, business_id=access.business.id, period=period
    )
    totals = await tax_prep.summary(session, business_id=access.business.id, period=period)

    headers = {
        "Content-Disposition": (
            f'attachment; filename="tax-prep-{period["period_code"]}.csv"'
        ),
        "Cache-Control": "no-store",
        "X-Amoeba-Export-Row-Limit": str(tax_prep.EXPORT_ROW_LIMIT),
        "X-Amoeba-Export-Rows": str(len(lines)),
        "X-Amoeba-Export-Truncated": "true" if truncated else "false",
    }
    return StreamingResponse(
        tax_prep.render_csv(
            lines, period=period, totals=totals, truncated=truncated
        ),
        media_type="text/csv; charset=utf-8",
        headers=headers,
    )
