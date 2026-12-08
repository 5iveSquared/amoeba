"""The Approval Center: one queue for everything waiting on a person.

Two things wait on a human decision today, and they were built at different
times:

* `approval_requests` — the governance table from migration 0004. The agent
  runtime writes one whenever an agent reaches for a `high` tool, carrying
  `{"tool_key", "input", "agent_run_id", "agent_run_step_id", "summary"}` in
  `request_payload`. Approving one is what finally runs the tool.
* `accounting_proposals` — the accounting agent's drafted fixes (0043). These
  already have their own approve/reject path, with its own guards about
  staleness and expiry, and that path is what decides them here too. The
  Approval Center shows them; it does not re-implement them.

A decision is one transaction with its consequence. Approving a request and
running the tool it asked for either both happen or neither does: an approval
that recorded "yes" while the action failed would be a promise the system made
and did not keep, and the approver would have no way to tell.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import EFFECTIVE_PERMISSION_SQL
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import accounting_agent
from amoeba_api.services.audit import append_audit_event

logger = logging.getLogger(__name__)

Kind = Literal["approval_request", "accounting_proposal"]
Decision = Literal["approved", "rejected"]

KINDS: tuple[str, ...] = ("approval_request", "accounting_proposal")

#: Unified statuses. The two tables use slightly different vocabularies; the
#: queue speaks one. `all` means no filter.
STATUSES: tuple[str, ...] = ("pending", "approved", "rejected", "expired", "cancelled", "all")

#: The permission the existing accounting proposal routes enforce. Named here so
#: the Approval Center cannot quietly decide proposals on a weaker grant than
#: `POST /accounting/proposals/{id}/approve` does.
ACCOUNTING_PROPOSAL_PERMISSION = "accounting.write"

DEFAULT_LIMIT = 50
MAX_LIMIT = 100

_PROPOSAL_TITLES = {
    "assign_tax_code": "Assign a tax code",
    "correct_tax_rate": "Correct a tax rate",
    "unlock_period": "Unlock a tax period",
    "post_as_is": "Post as is",
    "match_bank_line": "Match a bank line",
}


def _error(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(
        status_code=status_code, problem_type=kind, title=title, detail=detail
    )


def _humanize(key: str | None) -> str:
    if not key:
        return "Approval request"
    words = key.replace(".", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def _as_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# The unified list
# ---------------------------------------------------------------------------

#: Both sources projected into one shape and paged together, newest first, so a
#: request from an agent this morning never hides behind last week's proposals.
UNIFIED_LIST_SQL = text("""
    WITH unified AS (
        SELECT
            'approval_request'::text AS kind,
            r.id,
            r.action_key,
            r.resource_type,
            r.risk_level,
            CASE
                WHEN r.status = 'pending'
                     AND r.expires_at IS NOT NULL AND r.expires_at <= now()
                    THEN 'expired'
                ELSE r.status
            END AS status,
            r.request_payload ->> 'tool_key' AS tool_key,
            r.request_payload ->> 'summary' AS summary,
            r.request_payload ->> 'agent_run_id' AS agent_run_id,
            tool.name AS tool_name,
            CASE WHEN r.requested_by_agent_id IS NOT NULL THEN 'agent' ELSE 'user' END
                AS requested_by_type,
            coalesce(agent.name, requester.display_name) AS requested_by_name,
            NULL::text AS origin,
            r.created_at,
            r.expires_at
        FROM amoeba.approval_requests r
        LEFT JOIN amoeba.agents agent
          ON agent.business_id = r.business_id AND agent.id = r.requested_by_agent_id
        LEFT JOIN amoeba.user_profiles requester
          ON requester.id = r.requested_by_user_id
        LEFT JOIN LATERAL (
            SELECT t.name FROM amoeba.tools t
            WHERE t.tool_key = r.request_payload ->> 'tool_key'
              AND (t.business_id = r.business_id OR t.business_id IS NULL)
            ORDER BY t.business_id NULLS LAST
            LIMIT 1
        ) tool ON true
        WHERE r.business_id = :bid
          AND r.archived_at IS NULL

        UNION ALL

        SELECT
            'accounting_proposal'::text AS kind,
            p.id,
            p.action AS action_key,
            p.source_type AS resource_type,
            'high'::text AS risk_level,
            CASE
                WHEN p.status = 'pending' AND p.expires_at <= now() THEN 'expired'
                WHEN p.status IN ('approved', 'applied') THEN 'approved'
                WHEN p.status = 'superseded' THEN 'cancelled'
                ELSE p.status
            END AS status,
            NULL::text AS tool_key,
            p.rationale AS summary,
            NULL::text AS agent_run_id,
            NULL::text AS tool_name,
            'agent'::text AS requested_by_type,
            NULL::text AS requested_by_name,
            p.origin,
            p.created_at,
            p.expires_at
        FROM amoeba.accounting_proposals p
        WHERE p.business_id = :bid
    )
    SELECT *
    FROM unified
    WHERE (CAST(:status AS text) IS NULL OR status = CAST(:status AS text))
      AND (
          CAST(:before_at AS timestamptz) IS NULL
          OR (created_at, id) < (CAST(:before_at AS timestamptz), CAST(:before_id AS uuid))
      )
    ORDER BY created_at DESC, id DESC
    LIMIT :limit
""")


def _list_item(row: dict[str, Any]) -> dict[str, Any]:
    if row["kind"] == "accounting_proposal":
        title = _PROPOSAL_TITLES.get(row["action_key"], _humanize(row["action_key"]))
        requested_by = {
            "type": "agent",
            "name": "Accounting rule" if row["origin"] == "rule" else "Accounting agent",
        }
    else:
        title = row["tool_name"] or _humanize(row["tool_key"] or row["action_key"])
        requested_by = {
            "type": row["requested_by_type"],
            "name": row["requested_by_name"]
            or ("Agent" if row["requested_by_type"] == "agent" else "Someone"),
        }
    run_id = _as_uuid(row["agent_run_id"])
    return {
        "kind": row["kind"],
        "id": row["id"],
        "title": title,
        "summary": row["summary"] or "",
        "risk_level": row["risk_level"],
        "status": row["status"],
        "requested_by": requested_by,
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "agent_run_id": run_id,
    }


async def list_approvals(
    session: AsyncSession,
    *,
    business_id: UUID,
    status: str = "pending",
    limit: int = DEFAULT_LIMIT,
    before: tuple[datetime, UUID] | None = None,
) -> dict[str, Any]:
    """One page of the unified queue plus whether another page follows."""
    if status not in STATUSES:
        raise _error(
            "invalid-status",
            "Unknown status",
            f"Status must be one of: {', '.join(STATUSES)}.",
            422,
        )
    limit = max(1, min(limit, MAX_LIMIT))
    rows = (await session.execute(UNIFIED_LIST_SQL, {
        "bid": business_id,
        "status": None if status == "all" else status,
        "before_at": before[0] if before else None,
        "before_id": before[1] if before else None,
        "limit": limit + 1,
    })).mappings().all()
    items = [_list_item(dict(row)) for row in rows[:limit]]
    return {"items": items, "has_more": len(rows) > limit}


# ---------------------------------------------------------------------------
# Authority
# ---------------------------------------------------------------------------


async def _holds_permission(
    session: AsyncSession, *, business_id: UUID, membership_id: UUID, permission_key: str
) -> bool:
    """The same membership → role → permission check `require_permission` makes."""
    return bool((await session.execute(EFFECTIVE_PERMISSION_SQL, {
        "business_id": business_id,
        "membership_id": membership_id,
        "permission_key": permission_key,
    })).scalar_one())


async def _holds_role(
    session: AsyncSession, *, business_id: UUID, membership_id: UUID, role_key: str
) -> bool:
    return bool((await session.execute(text("""
        SELECT EXISTS (
            SELECT 1
            FROM amoeba.business_memberships membership
            JOIN amoeba.membership_roles membership_role
              ON membership_role.business_id = membership.business_id
             AND membership_role.membership_id = membership.id
            JOIN amoeba.business_roles role
              ON role.business_id = membership_role.business_id
             AND role.id = membership_role.role_id
            WHERE membership.id = :membership_id
              AND membership.business_id = :bid
              AND membership.status = 'active'
              AND membership.archived_at IS NULL
              AND role.archived_at IS NULL
              AND role.role_key = :role_key
        )
    """), {"bid": business_id, "membership_id": membership_id, "role_key": role_key})).scalar_one())


async def _permission_exists(session: AsyncSession, permission_key: str) -> bool:
    return bool((await session.execute(text("""
        SELECT EXISTS (SELECT 1 FROM amoeba.permissions WHERE permission_key = :key)
    """), {"key": permission_key})).scalar_one())


def _permission_for(request: dict[str, Any]) -> str:
    """The permission that governs approving this request when no step names a role.

    The agent runtime records the tool's own permission as
    `request_payload.permission_key` (`invoices.send` needs `invoices.write`):
    the approver must be someone who could do the thing themselves. Failing
    that, `required_permission`, and failing that the action key itself.
    """
    payload = request.get("request_payload") or {}
    explicit = payload.get("permission_key") or payload.get("required_permission")
    return str(explicit) if explicit else str(request["action_key"])


def _requesters(request: dict[str, Any]) -> set[UUID]:
    """Everyone who asked for this: the requesting user, and the person an
    agent was acting for. Neither may approve it — an agent must not become a
    way to approve your own request at one remove."""
    payload = request.get("request_payload") or {}
    people = {request.get("requested_by_user_id"), _as_uuid(payload.get("requested_for_user_id"))}
    return {person for person in people if person is not None}


async def _authority_problem(
    session: AsyncSession,
    *,
    business_id: UUID,
    membership_id: UUID,
    request: dict[str, Any],
    step: dict[str, Any] | None,
) -> ApplicationError | None:
    """Why this membership may not decide the current step, or None if it may."""
    if step is not None and step.get("required_role_key"):
        role_key = step["required_role_key"]
        if await _holds_role(
            session, business_id=business_id, membership_id=membership_id, role_key=role_key
        ):
            return None
        return _error(
            "permission-denied",
            "Permission denied",
            f"This approval step needs someone holding the '{role_key}' role.",
            403,
        )

    permission_key = _permission_for(request)
    if not await _permission_exists(session, permission_key):
        # Fail closed. An action nobody can hold a permission for is not an
        # action anybody should be able to wave through.
        return _error(
            "permission-denied",
            "Permission denied",
            f"No permission governs '{permission_key}', so nobody may approve it "
            "until the request names a required role.",
            403,
        )
    if await _holds_permission(
        session, business_id=business_id, membership_id=membership_id,
        permission_key=permission_key,
    ):
        return None
    return _error(
        "permission-denied",
        "Permission denied",
        f"Approving this needs the '{permission_key}' permission.",
        403,
    )


# ---------------------------------------------------------------------------
# Detail
# ---------------------------------------------------------------------------


_REQUEST_SQL = """
    SELECT r.*,
           (r.expires_at IS NOT NULL AND r.expires_at <= now()) AS is_expired,
           agent.name AS agent_name,
           agent.agent_key AS agent_key,
           requester.display_name AS requester_name
    FROM amoeba.approval_requests r
    LEFT JOIN amoeba.agents agent
      ON agent.business_id = r.business_id AND agent.id = r.requested_by_agent_id
    LEFT JOIN amoeba.user_profiles requester ON requester.id = r.requested_by_user_id
    WHERE r.business_id = :bid AND r.id = :id AND r.archived_at IS NULL
"""


async def _request_row(
    session: AsyncSession, *, business_id: UUID, request_id: UUID, lock: bool = False
) -> dict[str, Any]:
    # `FOR UPDATE OF r` — the outer joins cannot be locked, and should not be.
    sql = _REQUEST_SQL + (" FOR UPDATE OF r" if lock else "")
    row = (await session.execute(
        text(sql), {"bid": business_id, "id": request_id}
    )).mappings().one_or_none()
    if row is None:
        raise _error(
            "approval-not-found", "Approval not found",
            "The requested approval is not available.", 404,
        )
    return dict(row)


async def _steps(
    session: AsyncSession, *, business_id: UUID, request_id: UUID, lock: bool = False
) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT id, step_number, required_role_key, required_approvals, status
        FROM amoeba.approval_steps
        WHERE business_id = :bid AND approval_request_id = :id
        ORDER BY step_number
    """ + (" FOR UPDATE" if lock else "")), {"bid": business_id, "id": request_id})).mappings().all()
    return [dict(row) for row in rows]


async def _decisions(
    session: AsyncSession, *, business_id: UUID, request_id: UUID
) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT d.id, d.approval_step_id, d.decision, d.reason, d.decided_at,
               d.decided_by_user_id, profile.display_name AS decided_by_name
        FROM amoeba.approval_decisions d
        LEFT JOIN amoeba.user_profiles profile ON profile.id = d.decided_by_user_id
        WHERE d.business_id = :bid AND d.approval_request_id = :id
        ORDER BY d.decided_at, d.id
    """), {"bid": business_id, "id": request_id})).mappings().all()
    return [dict(row) for row in rows]


def _current_step(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((step for step in steps if step["status"] == "pending"), None)


async def _request_detail(
    session: AsyncSession,
    *,
    business_id: UUID,
    membership_id: UUID,
    principal: Principal,
    request_id: UUID,
) -> dict[str, Any]:
    row = await _request_row(session, business_id=business_id, request_id=request_id)
    steps = await _steps(session, business_id=business_id, request_id=request_id)
    decisions = await _decisions(session, business_id=business_id, request_id=request_id)
    payload = row["request_payload"] or {}

    status = "expired" if row["status"] == "pending" and row["is_expired"] else row["status"]
    can_decide = False
    blocked_reason: str | None = None
    if status != "pending":
        blocked_reason = f"This request is {status}."
    elif principal.profile_id in _requesters(row):
        blocked_reason = "You asked for this, so someone else has to approve it."
    elif any(d["decided_by_user_id"] == principal.profile_id for d in decisions):
        blocked_reason = "You have already decided this request."
    else:
        problem = await _authority_problem(
            session, business_id=business_id, membership_id=membership_id,
            request=row, step=_current_step(steps),
        )
        can_decide = problem is None
        blocked_reason = problem.detail if problem else None

    item = _list_item({
        "kind": "approval_request",
        "id": row["id"],
        "action_key": row["action_key"],
        "risk_level": row["risk_level"],
        "status": status,
        "tool_key": payload.get("tool_key"),
        "summary": payload.get("summary"),
        "agent_run_id": payload.get("agent_run_id"),
        "tool_name": None,
        "requested_by_type": "agent" if row["requested_by_agent_id"] else "user",
        "requested_by_name": row["agent_name"] or row["requester_name"],
        "origin": None,
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
    })
    return {
        **item,
        "action_key": row["action_key"],
        "resource_type": row["resource_type"],
        "resource_id": row["resource_id"],
        "tool_key": payload.get("tool_key"),
        "input": payload.get("input") or {},
        # What the tool checked against the records when the agent asked — for
        # an email, who it will go to. Absent for tools with no preview.
        "request_preview": payload.get("preview"),
        "agent_run_step_id": _as_uuid(payload.get("agent_run_step_id")),
        "agent_key": row["agent_key"],
        "steps": [
            {
                "step_number": step["step_number"],
                "required_role_key": step["required_role_key"],
                "required_approvals": step["required_approvals"],
                "status": step["status"],
            }
            for step in steps
        ],
        "decisions": [
            {
                "decision": d["decision"],
                "reason": d["reason"],
                "decided_at": d["decided_at"],
                "decided_by": d["decided_by_name"],
            }
            for d in decisions
        ],
        "resolved_at": row["resolved_at"],
        "can_decide": can_decide,
        "blocked_reason": blocked_reason,
    }


async def _proposal_detail(
    session: AsyncSession, *, business_id: UUID, membership_id: UUID, proposal_id: UUID
) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT p.*, (p.expires_at <= now()) AS is_expired,
               review.reason_code, review.detail AS review_detail,
               decider.display_name AS decided_by_name
        FROM amoeba.accounting_proposals p
        LEFT JOIN amoeba.accounting_review_items review
          ON review.business_id = p.business_id AND review.id = p.review_item_id
        LEFT JOIN amoeba.user_profiles decider ON decider.id = p.decided_by_user_id
        WHERE p.business_id = :bid AND p.id = :id
    """), {"bid": business_id, "id": proposal_id})).mappings().one_or_none()
    if row is None:
        raise _error(
            "approval-not-found", "Approval not found",
            "The requested approval is not available.", 404,
        )
    row = dict(row)
    if row["status"] == "pending" and row["is_expired"]:
        status = "expired"
    elif row["status"] in ("approved", "applied"):
        status = "approved"
    elif row["status"] == "superseded":
        status = "cancelled"
    else:
        status = row["status"]

    can_decide = False
    blocked_reason: str | None = None
    if status != "pending":
        blocked_reason = f"This proposal is {status}."
    elif await _holds_permission(
        session, business_id=business_id, membership_id=membership_id,
        permission_key=ACCOUNTING_PROPOSAL_PERMISSION,
    ):
        can_decide = True
    else:
        blocked_reason = (
            f"Deciding accounting proposals needs the "
            f"'{ACCOUNTING_PROPOSAL_PERMISSION}' permission."
        )

    item = _list_item({
        "kind": "accounting_proposal",
        "id": row["id"],
        "action_key": row["action"],
        "risk_level": "high",
        "status": status,
        "summary": row["rationale"],
        "agent_run_id": None,
        "tool_key": None,
        "tool_name": None,
        "requested_by_type": "agent",
        "requested_by_name": None,
        "origin": row["origin"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
    })
    return {
        **item,
        "action_key": row["action"],
        "resource_type": row["source_type"],
        "resource_id": row["source_id"],
        "parameters": row["parameters"] or {},
        "rationale": row["rationale"],
        "preview": row["preview"] or {},
        "confidence": str(row["confidence"]) if row["confidence"] is not None else None,
        "model": row["model"],
        "origin": row["origin"],
        "review_item": {
            "id": row["review_item_id"],
            "reason_code": row["reason_code"],
            "detail": row["review_detail"],
        },
        "decided_at": row["decided_at"],
        "decided_by": row["decided_by_name"],
        "decision_note": row["decision_note"],
        "can_decide": can_decide,
        "blocked_reason": blocked_reason,
    }


async def get_approval(
    session: AsyncSession,
    *,
    business_id: UUID,
    membership_id: UUID,
    principal: Principal,
    kind: str,
    item_id: UUID,
) -> dict[str, Any]:
    if kind == "accounting_proposal":
        return await _proposal_detail(
            session, business_id=business_id, membership_id=membership_id, proposal_id=item_id
        )
    if kind == "approval_request":
        return await _request_detail(
            session, business_id=business_id, membership_id=membership_id,
            principal=principal, request_id=item_id,
        )
    raise _error(
        "approval-not-found", "Approval not found",
        f"Unknown approval kind '{kind}'.", 404,
    )


# ---------------------------------------------------------------------------
# Deciding
# ---------------------------------------------------------------------------


async def _execute_approved(
    session: AsyncSession,
    *,
    business_id: UUID,
    approval_request_id: UUID,
    decided_by_user_id: UUID,
) -> dict[str, Any]:
    """Run what was approved, through the agent runtime.

    Imported lazily: the runtime is its own package, and the Approval Center
    must still list and reject requests if it fails to import.
    """
    try:
        from amoeba_api.services.agent_runtime.executor import execute_approved
    except ImportError as error:
        raise _error(
            "approval-execution-unavailable",
            "The action cannot be run right now",
            "The agent runtime is not available, so nothing was approved. Try again later.",
            503,
        ) from error
    return await execute_approved(
        session,
        business_id=business_id,
        approval_request_id=approval_request_id,
        decided_by_user_id=decided_by_user_id,
    )


def _validated_reason(decision: str, reason: str | None) -> str | None:
    if decision not in ("approved", "rejected"):
        raise _error(
            "invalid-decision", "Unknown decision",
            "A decision is either 'approved' or 'rejected'.", 422,
        )
    cleaned = (reason or "").strip() or None
    if decision == "rejected" and cleaned is None:
        # The agent — and whoever reads the history — learns nothing from a
        # bare "no".
        raise _error(
            "reason-required", "Say why",
            "A rejection needs a reason.", 422,
        )
    return cleaned


async def _decide_request(
    session: AsyncSession,
    *,
    business_id: UUID,
    membership_id: UUID,
    principal: Principal,
    request_id: UUID,
    decision: str,
    reason: str | None,
    audit_request_id: str,
) -> dict[str, Any]:
    row = await _request_row(session, business_id=business_id, request_id=request_id, lock=True)
    if row["status"] != "pending":
        raise _error(
            "approval-already-decided", "Already decided",
            f"This request is {row['status']} and can no longer be acted on.",
        )
    if row["is_expired"]:
        raise _error(
            "approval-expired", "Request has expired",
            "This request expired before anyone decided it. The agent has to ask again.",
        )
    if decision == "approved" and principal.profile_id in _requesters(row):
        raise _error(
            "self-approval-refused", "You cannot approve your own request",
            "Someone other than the person who asked has to approve this.", 403,
        )

    steps = await _steps(session, business_id=business_id, request_id=request_id, lock=True)
    step = _current_step(steps)
    if steps and step is None:
        raise _error(
            "approval-already-decided", "Already decided",
            "Every step of this request has already been decided.",
        )

    problem = await _authority_problem(
        session, business_id=business_id, membership_id=membership_id, request=row, step=step,
    )
    if problem is not None:
        raise problem

    already = (await session.execute(text("""
        SELECT EXISTS (
            SELECT 1 FROM amoeba.approval_decisions
            WHERE business_id = :bid AND approval_request_id = :id
              AND decided_by_user_id = :user_id
        )
    """), {"bid": business_id, "id": request_id, "user_id": principal.profile_id})).scalar_one()
    if already:
        # One person, one voice. Otherwise "two approvals required" is satisfied
        # by one person clicking twice.
        raise _error(
            "approval-already-decided", "You already decided this",
            "You have already recorded a decision on this request.",
        )

    await session.execute(text("""
        INSERT INTO amoeba.approval_decisions (
            business_id, approval_request_id, approval_step_id,
            decided_by_user_id, decision, reason
        ) VALUES (:bid, :id, :step_id, :user_id, :decision, :reason)
    """), {
        "bid": business_id, "id": request_id,
        "step_id": step["id"] if step else None,
        "user_id": principal.profile_id, "decision": decision, "reason": reason,
    })

    final_status: str | None = None
    if decision == "rejected":
        if step is not None:
            await session.execute(text("""
                UPDATE amoeba.approval_steps SET status = 'rejected'
                WHERE business_id = :bid AND id = :step_id
            """), {"bid": business_id, "step_id": step["id"]})
        final_status = "rejected"
        # Close the agent's waiting step, so its run trace shows the "no".
        # A no-op for a request no agent step is waiting on.
        from amoeba_api.services.agent_runtime.executor import record_rejection

        await record_rejection(
            session,
            business_id=business_id,
            approval_request_id=request_id,
            decided_by_user_id=principal.profile_id,
            reason=reason,
        )
    else:
        step_done = True
        if step is not None:
            approvals = (await session.execute(text("""
                SELECT count(*) FROM amoeba.approval_decisions
                WHERE business_id = :bid AND approval_step_id = :step_id
                  AND decision = 'approved'
            """), {"bid": business_id, "step_id": step["id"]})).scalar_one()
            step_done = approvals >= step["required_approvals"]
            if step_done:
                await session.execute(text("""
                    UPDATE amoeba.approval_steps SET status = 'approved'
                    WHERE business_id = :bid AND id = :step_id
                """), {"bid": business_id, "step_id": step["id"]})
        remaining = [s for s in steps if s["status"] == "pending" and s is not step]
        if step_done and not remaining:
            final_status = "approved"

    if final_status is not None:
        await session.execute(text("""
            UPDATE amoeba.approval_requests
            SET status = :status, resolved_at = now(), version = version + 1
            WHERE business_id = :bid AND id = :id
        """), {"bid": business_id, "id": request_id, "status": final_status})

    execution_result: dict[str, Any] | None = None
    if final_status == "approved":
        try:
            execution_result = await _execute_approved(
                session,
                business_id=business_id,
                approval_request_id=request_id,
                decided_by_user_id=principal.profile_id,
            )
        except ApplicationError:
            raise
        except Exception as error:  # noqa: BLE001 - reported as a problem, then rolled back
            logger.exception(
                "approved action failed", extra={"approval_request_id": str(request_id)}
            )
            raise _error(
                "approval-execution-failed",
                "The approved action failed",
                "The action could not be carried out, so the approval was not "
                "recorded. Nothing changed.",
                422,
            ) from error

    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key=f"approval_request.{decision}",
        resource_type="approval_request",
        resource_id=request_id,
        before_state={"status": "pending"},
        after_state={
            "status": final_status or "pending",
            "decision": decision,
            "reason": reason,
            "step_number": step["step_number"] if step else None,
            "action_key": row["action_key"],
        },
        request_id=audit_request_id,
    )

    detail = await _request_detail(
        session, business_id=business_id, membership_id=membership_id,
        principal=principal, request_id=request_id,
    )
    detail["execution_result"] = (
        jsonable_encoder(execution_result) if execution_result is not None else None
    )
    return detail


async def _decide_proposal(
    session: AsyncSession,
    *,
    business_id: UUID,
    membership_id: UUID,
    principal: Principal,
    proposal_id: UUID,
    decision: str,
    reason: str | None,
    audit_request_id: str,
) -> dict[str, Any]:
    if not await _holds_permission(
        session, business_id=business_id, membership_id=membership_id,
        permission_key=ACCOUNTING_PROPOSAL_PERMISSION,
    ):
        # Word for word what `require_permission` says on the proposal routes.
        raise _error(
            "permission-denied", "Permission denied",
            "The active membership does not have the required permission.", 403,
        )
    decide = (
        accounting_agent.approve_proposal
        if decision == "approved"
        else accounting_agent.reject_proposal
    )
    proposal = await decide(
        session, business_id=business_id, proposal_id=proposal_id,
        principal=principal, note=reason,
    )
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key=f"accounting_proposal.{decision}",
        resource_type="accounting_proposal",
        resource_id=proposal_id,
        before_state={"status": "pending"},
        after_state={
            "status": proposal["status"],
            "decision": decision,
            "reason": reason,
            "action": proposal["action"],
        },
        request_id=audit_request_id,
    )
    return await _proposal_detail(
        session, business_id=business_id, membership_id=membership_id, proposal_id=proposal_id
    )


async def decide(
    session: AsyncSession,
    *,
    business_id: UUID,
    membership_id: UUID,
    principal: Principal,
    kind: str,
    item_id: UUID,
    decision: str,
    reason: str | None,
    audit_request_id: str,
) -> dict[str, Any]:
    """Record a person's decision and carry out its consequence.

    Does not commit. The caller commits once this returns; if it raises,
    nothing it did — the decision, the status change, the executed action or
    the audit event — survives.
    """
    reason = _validated_reason(decision, reason)
    arguments = dict(
        business_id=business_id,
        membership_id=membership_id,
        principal=principal,
        decision=decision,
        reason=reason,
        audit_request_id=audit_request_id,
    )
    if kind == "accounting_proposal":
        return await _decide_proposal(session, proposal_id=item_id, **arguments)
    if kind == "approval_request":
        return await _decide_request(session, request_id=item_id, **arguments)
    raise _error(
        "approval-not-found", "Approval not found",
        f"Unknown approval kind '{kind}'.", 404,
    )
