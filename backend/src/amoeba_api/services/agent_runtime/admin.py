"""Read models and settings for the agent screens.

What the Agent Roster, agent detail and run trace show, and the three things a
person with `agents.configure` may change: an agent's grants, its status and
risk ceiling, and the business's monthly AI budget. Money leaves here as
strings.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import registry, store
from amoeba_api.services.audit import append_audit_event

#: Statuses a person may set. `draft` and `archived` are not a switch on a
#: settings screen.
SETTABLE_STATUSES = ("active", "paused")
RISK_CEILINGS = ("low", "medium", "high")
GRANTABLE_RISKS = ("low", "medium", "high")

#: Runs counted as failures on the roster. A run stopped by the budget did not
#: do its job, and the roster is where someone would notice that.
_FAILED_STATUSES = ("failed", "budget_exceeded")

_RUNS_PAGE_DEFAULT = 25
_RUNS_PAGE_MAX = 100


def _error(kind: str, title: str, detail: str, status_code: int = 422) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


def _cost(value: Any) -> str:
    return str(Decimal(str(value or 0)).quantize(Decimal("0.000001")))


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


# ── Roster and detail ─────────────────────────────────────────────────────────


_SUMMARY_SQL = """
    SELECT a.id, a.agent_key, a.name, a.description, a.status, a.risk_ceiling,
           v.version_number, v.model_provider, v.model_name, v.system_prompt,
           v.created_at AS version_created_at,
           COUNT(r.id) AS runs_30d,
           COUNT(r.id) FILTER (WHERE r.status IN ('failed', 'budget_exceeded')) AS failed_30d,
           COALESCE(SUM(r.cost_amount), 0) AS cost_30d,
           (SELECT MAX(lr.created_at) FROM amoeba.agent_runs lr
             WHERE lr.business_id = a.business_id AND lr.agent_id = a.id) AS last_run_at
    FROM amoeba.agents a
    LEFT JOIN amoeba.agent_versions v
      ON v.business_id = a.business_id AND v.id = a.active_version_id
    LEFT JOIN amoeba.agent_runs r
      ON r.business_id = a.business_id AND r.agent_id = a.id
     AND r.created_at >= now() - interval '30 days'
    WHERE a.business_id = :bid AND a.archived_at IS NULL
      AND (CAST(:key AS text) IS NULL OR a.agent_key = :key)
    GROUP BY a.id, v.id
    ORDER BY a.name
"""


def _summary(row: Any) -> dict[str, Any]:
    return {
        "agent_key": row["agent_key"],
        "name": row["name"],
        "description": row["description"],
        "status": row["status"],
        "risk_ceiling": row["risk_ceiling"],
        "model_name": row["model_name"],
        "version_number": row["version_number"],
        "runs_30d": int(row["runs_30d"]),
        "failed_30d": int(row["failed_30d"]),
        "cost_30d": _cost(row["cost_30d"]),
        "last_run_at": _iso(row["last_run_at"]),
    }


async def list_agents(session: AsyncSession, *, business_id: UUID) -> list[dict[str, Any]]:
    rows = (await session.execute(text(_SUMMARY_SQL), {"bid": business_id, "key": None})).mappings().all()
    return [_summary(row) for row in rows]


async def _agent_row(session: AsyncSession, *, business_id: UUID, agent_key: str) -> Any:
    row = (await session.execute(text(_SUMMARY_SQL), {"bid": business_id, "key": agent_key})).mappings().one_or_none()
    if row is None:
        raise _error("agent-not-found", "Agent not found", f"There is no agent called {agent_key}.", 404)
    return row


def _tool_view(spec: registry.ToolSpec) -> dict[str, Any]:
    return {
        "tool_key": spec.key,
        "name": spec.name,
        "description": spec.description,
        "risk_level": spec.risk,
    }


async def _grants(session: AsyncSession, *, business_id: UUID, agent_id: UUID) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT t.tool_key, t.name, t.description, t.risk_level, g.max_risk_level, g.enabled
        FROM amoeba.agent_tool_grants g
        JOIN amoeba.tools t ON t.id = g.tool_id AND t.business_id = g.business_id
        WHERE g.business_id = :bid AND g.agent_id = :agent_id
        ORDER BY t.tool_key
    """), {"bid": business_id, "agent_id": agent_id})).mappings().all()
    grants = []
    for row in rows:
        # The risk that decides anything is the registry's; show that one.
        try:
            risk = registry.get(row["tool_key"]).risk
        except KeyError:
            risk = row["risk_level"]
        grants.append({
            "tool_key": row["tool_key"],
            "name": row["name"],
            "description": row["description"],
            "risk_level": risk,
            "max_risk_level": row["max_risk_level"],
            "enabled": bool(row["enabled"]),
        })
    return grants


async def agent_detail(
    session: AsyncSession, *, business_id: UUID, agent_key: str, can_configure: bool
) -> dict[str, Any]:
    row = await _agent_row(session, business_id=business_id, agent_key=agent_key)
    return {
        **_summary(row),
        "active_version": (
            {
                "version_number": row["version_number"],
                "model_provider": row["model_provider"],
                "model_name": row["model_name"],
                "system_prompt": row["system_prompt"],
                "created_at": _iso(row["version_created_at"]),
            }
            if row["version_number"] is not None
            else None
        ),
        "grants": await _grants(session, business_id=business_id, agent_id=row["id"]),
        "available_tools": [_tool_view(spec) for spec in registry.all_specs()],
        "can_configure": can_configure,
    }


# ── Changing an agent ─────────────────────────────────────────────────────────


async def _locked_agent(session: AsyncSession, *, business_id: UUID, agent_key: str) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT id, agent_key, status, risk_ceiling FROM amoeba.agents
        WHERE business_id = :bid AND agent_key = :key AND archived_at IS NULL
        FOR UPDATE
    """), {"bid": business_id, "key": agent_key})).mappings().one_or_none()
    if row is None:
        raise _error("agent-not-found", "Agent not found", f"There is no agent called {agent_key}.", 404)
    return dict(row)


async def set_grants(
    session: AsyncSession,
    *,
    business_id: UUID,
    agent_key: str,
    grants: list[dict[str, str]],
    principal: Principal,
    request_id: str,
) -> dict[str, Any]:
    """Replace the agent's grants with exactly the set given.

    Anything granted and absent from `grants` is disabled — the row stays, so
    the trace of what an agent could once do survives, but it grants nothing.
    """
    agent = await _locked_agent(session, business_id=business_id, agent_key=agent_key)

    wanted: dict[str, str] = {}
    for grant in grants:
        key, max_risk = grant["tool_key"], grant["max_risk_level"]
        try:
            spec = registry.get(key)
        except KeyError:
            raise _error("unknown-tool", "Unknown tool", f"There is no tool called {key}.") from None
        if max_risk not in GRANTABLE_RISKS:
            raise _error(
                "invalid-risk-level", "Invalid risk level",
                f"max_risk_level must be one of {', '.join(GRANTABLE_RISKS)}.",
            )
        if not registry.risk_within(spec.risk, max_risk):
            # A grant that can never admit its own tool reads as permission
            # while granting nothing. Refused so the screen cannot say one
            # thing while the runtime does another.
            raise _error(
                "grant-below-tool-risk", "Grant does not cover the tool",
                f"{key} is {spec.risk} risk; a grant capped at {max_risk} would never allow it.",
            )
        wanted[key] = max_risk

    tool_ids = await store.tool_row_ids(session, business_id=business_id)
    before = await _grants(session, business_id=business_id, agent_id=agent["id"])

    for key, max_risk in wanted.items():
        await session.execute(text("""
            INSERT INTO amoeba.agent_tool_grants (business_id, agent_id, tool_id, max_risk_level, enabled)
            VALUES (:bid, :agent_id, :tool_id, :risk, true)
            ON CONFLICT (business_id, agent_id, tool_id)
            DO UPDATE SET max_risk_level = EXCLUDED.max_risk_level, enabled = true
        """), {"bid": business_id, "agent_id": agent["id"], "tool_id": tool_ids[key]["id"], "risk": max_risk})
    keep = [tool_ids[key]["id"] for key in wanted]
    await session.execute(text("""
        UPDATE amoeba.agent_tool_grants
        SET enabled = false
        WHERE business_id = :bid AND agent_id = :agent_id AND enabled
          AND NOT (tool_id = ANY(CAST(:keep AS uuid[])))
    """), {"bid": business_id, "agent_id": agent["id"], "keep": keep})

    after = await _grants(session, business_id=business_id, agent_id=agent["id"])
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="agent.grants_updated",
        resource_type="agent",
        resource_id=agent["id"],
        before_state={"agent_key": agent_key, "grants": [g for g in before if g["enabled"]]},
        after_state={"agent_key": agent_key, "grants": [g for g in after if g["enabled"]]},
        request_id=request_id,
    )
    return {"agent_id": agent["id"]}


async def update_agent(
    session: AsyncSession,
    *,
    business_id: UUID,
    agent_key: str,
    status: str | None,
    risk_ceiling: str | None,
    principal: Principal,
    request_id: str,
) -> None:
    agent = await _locked_agent(session, business_id=business_id, agent_key=agent_key)
    if status is not None and status not in SETTABLE_STATUSES:
        raise _error("invalid-agent-status", "Invalid status", "status must be active or paused.")
    if risk_ceiling is not None and risk_ceiling not in RISK_CEILINGS:
        raise _error("invalid-risk-ceiling", "Invalid risk ceiling", "risk_ceiling must be low, medium or high.")
    new_status = status or agent["status"]
    new_ceiling = risk_ceiling or agent["risk_ceiling"]
    if (new_status, new_ceiling) == (agent["status"], agent["risk_ceiling"]):
        return
    await session.execute(text("""
        UPDATE amoeba.agents SET status = :status, risk_ceiling = :ceiling
        WHERE business_id = :bid AND id = :id
    """), {"bid": business_id, "id": agent["id"], "status": new_status, "ceiling": new_ceiling})
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="agent.updated",
        resource_type="agent",
        resource_id=agent["id"],
        before_state={"agent_key": agent_key, "status": agent["status"], "risk_ceiling": agent["risk_ceiling"]},
        after_state={"agent_key": agent_key, "status": new_status, "risk_ceiling": new_ceiling},
        request_id=request_id,
    )


# ── Runs ──────────────────────────────────────────────────────────────────────


def _run_view(row: Any) -> dict[str, Any]:
    usage = store.from_json(row["token_usage"]) or {}
    return {
        "id": str(row["id"]),
        "status": row["status"],
        "trigger_type": row["trigger_type"],
        "created_at": _iso(row["created_at"]),
        "started_at": _iso(row["started_at"]),
        "completed_at": _iso(row["completed_at"]),
        "cost_amount": _cost(row["cost_amount"]),
        "token_usage": {
            "input_tokens": int(usage.get("input_tokens", 0)),
            "output_tokens": int(usage.get("output_tokens", 0)),
            "cache_creation_input_tokens": int(usage.get("cache_creation_input_tokens", 0)),
            "cache_read_input_tokens": int(usage.get("cache_read_input_tokens", 0)),
        },
        "error": store.from_json(row["error"]),
    }


async def list_runs(
    session: AsyncSession,
    *,
    business_id: UUID,
    agent_key: str,
    limit: int | None,
    before: datetime | None,
) -> dict[str, Any]:
    agent = await _agent_row(session, business_id=business_id, agent_key=agent_key)
    page = max(1, min(limit or _RUNS_PAGE_DEFAULT, _RUNS_PAGE_MAX))
    rows = (await session.execute(text("""
        SELECT id, status, trigger_type, created_at, started_at, completed_at,
               cost_amount, token_usage, error
        FROM amoeba.agent_runs
        WHERE business_id = :bid AND agent_id = :agent_id
          AND (CAST(:before AS timestamptz) IS NULL OR created_at < :before)
        ORDER BY created_at DESC, id DESC
        LIMIT :limit
    """), {"bid": business_id, "agent_id": agent["id"], "before": before, "limit": page + 1})).mappings().all()
    items = [_run_view(row) for row in rows[:page]]
    return {
        "items": items,
        "next_before": items[-1]["created_at"] if len(rows) > page else None,
    }


async def run_detail(
    session: AsyncSession, *, business_id: UUID, run_id: UUID, viewer_user_id: UUID
) -> dict[str, Any]:
    """One run and its steps.

    A run made on someone's behalf (`input.acting_user_id`, e.g. an Ask Amoeba
    question) holds their question and tool results fetched with *their*
    permissions, so only that person can open it. Anyone else gets the same 404
    as a run that does not exist.
    """
    row = (await session.execute(text("""
        SELECT r.id, r.status, r.trigger_type, r.created_at, r.started_at, r.completed_at,
               r.cost_amount, r.token_usage, r.error, r.input, r.output,
               a.agent_key, a.name AS agent_name, v.version_number, v.model_name
        FROM amoeba.agent_runs r
        JOIN amoeba.agents a ON a.business_id = r.business_id AND a.id = r.agent_id
        JOIN amoeba.agent_versions v ON v.business_id = r.business_id AND v.id = r.agent_version_id
        WHERE r.business_id = :bid AND r.id = :run_id
    """), {"bid": business_id, "run_id": run_id})).mappings().one_or_none()
    if row is None:
        raise _error("agent-run-not-found", "Run not found", "The agent run does not exist.", 404)
    run_input = store.from_json(row["input"])
    owner = run_input.get("acting_user_id") if isinstance(run_input, dict) else None
    if owner and str(owner) != str(viewer_user_id):
        raise _error("agent-run-not-found", "Run not found", "The agent run does not exist.", 404)
    steps = (await session.execute(text("""
        SELECT s.id, s.step_number, s.step_type, s.status, s.input, s.output, s.error,
               s.started_at, s.completed_at, t.tool_key, t.name AS tool_name
        FROM amoeba.agent_run_steps s
        LEFT JOIN amoeba.tools t ON t.id = s.tool_id AND t.business_id = s.business_id
        WHERE s.business_id = :bid AND s.agent_run_id = :run_id
        ORDER BY s.step_number
    """), {"bid": business_id, "run_id": run_id})).mappings().all()

    def step_view(step: Any) -> dict[str, Any]:
        output = store.from_json(step["output"])
        approval_id = output.get("approval_request_id") if isinstance(output, dict) else None
        return {
            "id": str(step["id"]),
            "step_number": step["step_number"],
            "step_type": step["step_type"],
            "status": step["status"],
            "tool_key": step["tool_key"],
            "tool_name": step["tool_name"],
            "input": store.from_json(step["input"]),
            "output": output,
            "error": store.from_json(step["error"]),
            "started_at": _iso(step["started_at"]),
            "completed_at": _iso(step["completed_at"]),
            "approval_request_id": str(approval_id) if approval_id else None,
        }

    return {
        **_run_view(row),
        "agent_key": row["agent_key"],
        "agent_name": row["agent_name"],
        "version_number": row["version_number"],
        "model_name": row["model_name"],
        "input": store.from_json(row["input"]),
        "output": store.from_json(row["output"]),
        "steps": [step_view(step) for step in steps],
    }


# ── Budget ────────────────────────────────────────────────────────────────────


async def budget_view(session: AsyncSession, *, business_id: UUID, can_configure: bool) -> dict[str, Any]:
    status = await store.budget_status(session, business_id=business_id)
    return {
        "monthly_cap": str(status["cap"].quantize(Decimal("0.01"))),
        "spent_this_month": _cost(status["spent"]),
        "remaining": _cost(status["remaining"]),
        "exceeded": status["exceeded"],
        "currency": "USD",
        "can_configure": can_configure,
    }


async def set_budget(
    session: AsyncSession,
    *,
    business_id: UUID,
    monthly_cap: Decimal,
    principal: Principal,
    request_id: str,
) -> None:
    if monthly_cap < 0:
        raise _error("invalid-budget", "Invalid budget", "monthly_cap cannot be negative.")
    if monthly_cap.as_tuple().exponent < -2:  # type: ignore[operator]
        raise _error("invalid-budget", "Invalid budget", "monthly_cap is in dollars and cents.")
    before = await store.monthly_cap(session, business_id=business_id)
    budget_id = (await session.execute(text("""
        INSERT INTO amoeba.ai_budgets (business_id, monthly_cap, updated_by_user_id)
        VALUES (:bid, :cap, :user_id)
        ON CONFLICT (business_id)
        DO UPDATE SET monthly_cap = EXCLUDED.monthly_cap,
                      updated_by_user_id = EXCLUDED.updated_by_user_id
        RETURNING id
    """), {"bid": business_id, "cap": monthly_cap, "user_id": principal.profile_id})).scalar_one()
    await append_audit_event(
        session,
        business_id=business_id,
        principal=principal,
        action_key="ai_budget.updated",
        resource_type="ai_budget",
        resource_id=budget_id,
        before_state={"monthly_cap": str(before)},
        after_state={"monthly_cap": str(monthly_cap)},
        request_id=request_id,
    )
