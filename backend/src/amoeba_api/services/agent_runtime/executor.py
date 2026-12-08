"""Carrying out a high-risk tool call once a person has approved it.

Called by the Approval Center after an `approval_requests` row reaches
`approved`. Everything that was true when the agent asked is checked again,
because approval can lag the request by days:

* the request is approved and belongs to an agent's tool call;
* the step is still waiting — executing twice is an error, never a second send;
* the agent is still active, and still holds an enabled grant that covers the
  tool's risk within its ceiling. A grant revoked after the request was made
  means the action does not happen, whatever the approval says;
* the approver is an active member holding the tool's permission.

The tool then runs **as the approving person** — their membership, their
principal — so the service function applies exactly the checks it would apply
to their own click, and the audit trail names them.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import authorize_business_access, require_permission
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import registry, store
from amoeba_api.services.agent_runtime.registry import Actor
from amoeba_api.services.agent_runtime.runner import allowed, validate_input
from amoeba_api.services.audit import append_audit_event


def _conflict(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


async def _approver(session: AsyncSession, *, business_id: UUID, user_id: UUID):
    profile = (await session.execute(text("""
        SELECT id, auth_user_id, primary_email, display_name
        FROM amoeba.user_profiles WHERE id = :id
    """), {"id": user_id})).mappings().one_or_none()
    if profile is None:
        raise _conflict("approver-not-found", "Approver not found", "The approving person does not exist.", 404)
    principal = Principal(
        profile_id=profile["id"],
        auth_user_id=profile["auth_user_id"] or profile["id"],
        email=profile["primary_email"],
        display_name=profile["display_name"] or "",
    )
    access = await authorize_business_access(session, principal, business_id)
    return principal, access


async def execute_approved(
    session: AsyncSession,
    *,
    business_id: UUID,
    approval_request_id: UUID,
    decided_by_user_id: UUID,
) -> dict:
    """Run the approved tool call once. Returns the tool's result."""
    request = (await session.execute(text("""
        SELECT id, status, requested_by_agent_id, request_payload, action_key
        FROM amoeba.approval_requests
        WHERE business_id = :bid AND id = :id
        FOR UPDATE
    """), {"bid": business_id, "id": approval_request_id})).mappings().one_or_none()
    if request is None:
        raise _conflict("approval-not-found", "Approval not found", "The approval request does not exist.", 404)
    payload = store.from_json(request["request_payload"]) or {}
    if request["requested_by_agent_id"] is None or "tool_key" not in payload:
        raise _conflict(
            "not-an-agent-action", "Nothing to carry out",
            "Only requests raised by an agent can be carried out on approval for now. "
            "This one was raised by a person, so approving it cannot run anything; "
            "reject it and make the change directly instead.",
        )
    if request["status"] != "approved":
        raise _conflict(
            "approval-not-approved", "Not approved",
            f"The request is {request['status']}; only an approved request can be carried out.",
        )

    step_id = UUID(str(payload["agent_run_step_id"]))
    step = (await session.execute(text("""
        SELECT id, status, agent_run_id FROM amoeba.agent_run_steps
        WHERE business_id = :bid AND id = :id
        FOR UPDATE
    """), {"bid": business_id, "id": step_id})).mappings().one_or_none()
    if step is None:
        raise _conflict("agent-step-not-found", "Agent step not found", "The requesting step no longer exists.", 404)
    if step["status"] != "awaiting_approval":
        raise _conflict(
            "approval-already-executed", "Already carried out",
            f"This action is already {step['status']}. It will not be run again.",
        )

    try:
        spec = registry.get(payload["tool_key"])
    except KeyError:
        raise _conflict(
            "tool-not-registered", "Tool no longer exists",
            "The tool this request names is no longer available.",
        ) from None

    agent = (await session.execute(text("""
        SELECT id, name, status, risk_ceiling, archived_at FROM amoeba.agents
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": request["requested_by_agent_id"]})).mappings().one()
    if agent["status"] != "active" or agent["archived_at"] is not None:
        raise _conflict(
            "agent-not-active", "Agent is not active",
            "The agent that asked for this is paused or archived, so it will not be carried out.",
        )
    grants = await store.enabled_grants(session, business_id=business_id, agent_id=agent["id"])
    if not allowed(spec, grant=grants.get(spec.key), risk_ceiling=agent["risk_ceiling"]):
        raise _conflict(
            "agent-grant-revoked", "Permission withdrawn",
            "The agent no longer has permission to use this tool, so the approved action will not be carried out.",
        )

    tool_input = payload.get("input") or {}
    problem = validate_input(spec.input_schema, tool_input)
    if problem is not None:
        raise _conflict("invalid-tool-input", "Invalid request", problem, 422)

    principal, access = await _approver(session, business_id=business_id, user_id=decided_by_user_id)
    if spec.permission_key:
        await require_permission(access, spec.permission_key, session, None)  # type: ignore[arg-type]

    actor = Actor(
        kind="user",
        agent_id=agent["id"],
        agent_run_id=step["agent_run_id"],
        user_id=principal.profile_id,
        access=access,
        principal=principal,
        request_id=f"approval:{approval_request_id}",
    )
    async with session.begin_nested():
        result = await spec.handler(session, business_id=business_id, actor=actor, **tool_input)

    recorded = store.jsonable(result)
    await session.execute(text("""
        UPDATE amoeba.agent_run_steps
        SET status = 'completed', output = CAST(:output AS jsonb), completed_at = now()
        WHERE business_id = :bid AND id = :id
    """), {
        "bid": business_id,
        "id": step_id,
        "output": json.dumps({
            "approval_request_id": str(approval_request_id),
            "executed_by_user_id": str(principal.profile_id),
            "result": recorded,
        }),
    })
    await _settle_run(session, business_id=business_id, run_id=step["agent_run_id"])
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="agent.tool_executed",
        resource_type="approval_request",
        resource_id=approval_request_id,
        before_state=None,
        after_state={
            "tool_key": spec.key,
            "risk": spec.risk,
            "input": store.jsonable(tool_input),
            "agent_id": str(agent["id"]),
            "agent_run_id": str(step["agent_run_id"]),
            "agent_run_step_id": str(step_id),
            "result": recorded,
        },
        request_id=actor.request_id,
    )
    return result


async def _settle_run(session: AsyncSession, *, business_id: UUID, run_id: Any) -> None:
    """A run waiting on approvals is complete once none are left waiting."""
    await session.execute(text("""
        UPDATE amoeba.agent_runs r
        SET status = 'completed', completed_at = COALESCE(r.completed_at, now())
        WHERE r.business_id = :bid AND r.id = :run_id
          AND r.status = 'awaiting_approval'
          AND NOT EXISTS (
              SELECT 1 FROM amoeba.agent_run_steps s
              WHERE s.business_id = r.business_id AND s.agent_run_id = r.id
                AND s.status = 'awaiting_approval'
          )
    """), {"bid": business_id, "run_id": run_id})


async def record_rejection(
    session: AsyncSession,
    *,
    business_id: UUID,
    approval_request_id: UUID,
    decided_by_user_id: UUID,
    reason: str | None,
) -> None:
    """Close the agent's step when a person declines its request.

    Called by the Approval Center in the same transaction as the rejection; it
    does not commit. A request with no linked agent step (raised by a person,
    or already closed) is a no-op, so calling it twice is harmless. Without it
    the run trace would read "awaiting approval" forever after the answer was
    no.
    """
    request = (await session.execute(text("""
        SELECT request_payload FROM amoeba.approval_requests
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": approval_request_id})).mappings().one_or_none()
    payload = store.from_json(request["request_payload"]) if request else None
    if not payload or "agent_run_step_id" not in payload:
        return
    try:
        step_id = UUID(str(payload["agent_run_step_id"]))
    except ValueError:
        return
    step = (await session.execute(text("""
        UPDATE amoeba.agent_run_steps
        SET status = 'rejected',
            completed_at = now(),
            error = CAST(:error AS jsonb)
        WHERE business_id = :bid AND id = :id AND status = 'awaiting_approval'
        RETURNING agent_run_id
    """), {
        "bid": business_id,
        "id": step_id,
        "error": json.dumps({
            "code": "rejected",
            "approval_request_id": str(approval_request_id),
            "decided_by_user_id": str(decided_by_user_id),
            "reason": reason,
        }),
    })).mappings().one_or_none()
    if step is None:
        return
    await _settle_run(session, business_id=business_id, run_id=step["agent_run_id"])

    principal, _ = await _approver(session, business_id=business_id, user_id=decided_by_user_id)
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="agent.tool_rejected",
        resource_type="approval_request",
        resource_id=approval_request_id,
        before_state={"agent_run_step_id": str(step_id), "status": "awaiting_approval"},
        after_state={
            "agent_run_step_id": str(step_id),
            "agent_run_id": str(step["agent_run_id"]),
            "status": "rejected",
            "tool_key": payload.get("tool_key"),
            "reason": reason,
        },
        request_id=f"approval:{approval_request_id}",
    )
