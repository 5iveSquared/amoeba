"""Reading and writing runs, steps, spend and budgets.

Shared by the runner (tool loops), the recorder (single-call agents) and the
executor (approved high-risk calls), so the three agree on what a run row looks
like and on how much a month has cost.
"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError

logger = logging.getLogger(__name__)

#: Applies to a business with no `ai_budgets` row. A standing decision
#: (docs/features/agent-runtime.md), not a tuning knob.
DEFAULT_MONTHLY_CAP = Decimal("50.00")

#: `agent_runs.cost_amount` is numeric(20,6).
_COST_QUANTUM = Decimal("0.000001")

#: USD per million tokens: (input, output). Matched by prefix so a dated model
#: id (`claude-haiku-4-5-20251001`) prices as its family. An unknown model is
#: priced as the most expensive one we run rather than as free — a budget that
#: under-counts is a budget that does not hold.
_PRICING: tuple[tuple[str, Decimal, Decimal], ...] = (
    ("claude-fable-5", Decimal("10"), Decimal("50")),
    ("claude-opus-5", Decimal("5"), Decimal("25")),
    ("claude-opus-4", Decimal("5"), Decimal("25")),
    ("claude-sonnet-5", Decimal("2"), Decimal("10")),
    ("claude-sonnet-4", Decimal("3"), Decimal("15")),
    ("claude-haiku-4-5", Decimal("1"), Decimal("5")),
)
_FALLBACK_PRICE = (Decimal("10"), Decimal("50"))
_CACHE_WRITE_MULTIPLIER = Decimal("1.25")
_CACHE_READ_MULTIPLIER = Decimal("0.1")
_PER_TOKEN = Decimal("1000000")


# ── Errors ────────────────────────────────────────────────────────────────────


class AgentUnavailable(ApplicationError):
    """The agent may not run right now. Callers skip the work, not crash."""


class AgentPaused(AgentUnavailable):
    def __init__(self, agent_key: str) -> None:
        super().__init__(
            status_code=409,
            problem_type="agent-paused",
            title="Agent paused",
            detail=f"The {agent_key} agent is paused. Resume it to let it run.",
        )


class BudgetExceeded(AgentUnavailable):
    def __init__(self, *, cap: Decimal, spent: Decimal) -> None:
        super().__init__(
            status_code=402,
            problem_type="ai-budget-exceeded",
            title="AI budget reached",
            detail=(
                f"This business has spent {spent} of its {cap} monthly AI budget. "
                "Raise the budget or wait for next month."
            ),
        )
        self.cap = cap
        self.spent = spent


# ── Serialisation ─────────────────────────────────────────────────────────────


def jsonable(value: Any) -> Any:
    """Plain JSON types, with money as strings — never floats."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float):
        # Floats only arrive from model-produced JSON; keep them faithful but
        # as text, so nothing downstream mistakes them for money.
        return str(Decimal(repr(value)))
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def from_json(value: Any) -> Any:
    """A jsonb column as Python. asyncpg hands jsonb back as text."""
    if isinstance(value, (str, bytes)):
        return json.loads(value)
    return value


def dumps(value: Any) -> str | None:
    return None if value is None else json.dumps(jsonable(value))


def money(value: Any) -> str | None:
    return None if value is None else str(Decimal(str(value)).quantize(Decimal("0.01")))


# ── Usage and cost ────────────────────────────────────────────────────────────


def _usage_field(usage: Any, name: str) -> int:
    raw = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def price_for(model: str | None) -> tuple[Decimal, Decimal]:
    for prefix, input_price, output_price in _PRICING:
        if model and model.startswith(prefix):
            return input_price, output_price
    return _FALLBACK_PRICE


def cost_of(model: str | None, usage: Any) -> Decimal:
    input_price, output_price = price_for(model)
    cost = (
        Decimal(_usage_field(usage, "input_tokens")) * input_price
        + Decimal(_usage_field(usage, "cache_creation_input_tokens"))
        * input_price
        * _CACHE_WRITE_MULTIPLIER
        + Decimal(_usage_field(usage, "cache_read_input_tokens"))
        * input_price
        * _CACHE_READ_MULTIPLIER
        + Decimal(_usage_field(usage, "output_tokens")) * output_price
    ) / _PER_TOKEN
    return cost.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)


@dataclass
class UsageTally:
    """Tokens and cost accumulated over one run."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    model_calls: int = 0
    cost: Decimal = field(default_factory=lambda: Decimal("0"))
    models: set[str] = field(default_factory=set)

    def add(self, model: str | None, usage: Any) -> Decimal:
        if usage is None:
            return Decimal("0")
        self.input_tokens += _usage_field(usage, "input_tokens")
        self.output_tokens += _usage_field(usage, "output_tokens")
        self.cache_creation_input_tokens += _usage_field(usage, "cache_creation_input_tokens")
        self.cache_read_input_tokens += _usage_field(usage, "cache_read_input_tokens")
        self.model_calls += 1
        if model:
            self.models.add(model)
        call_cost = cost_of(model, usage)
        self.cost += call_cost
        return call_cost

    def to_json(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "model_calls": self.model_calls,
            "models": sorted(self.models),
        }


# ── Tenant context ────────────────────────────────────────────────────────────


@asynccontextmanager
async def business_context(session: AsyncSession, business_id: UUID):
    """Make RLS see `business_id` for the duration, then put it back.

    Request paths already have it set and this is a no-op. A scheduler sweep
    runs across tenants with no business set, and agent rows are tenant rows,
    so recording a run there needs the business for exactly as long as the
    write takes — and must not leave it set for the next tenant's work.
    """
    previous = (
        await session.execute(text("SELECT current_setting('app.business_id', true)"))
    ).scalar_one_or_none() or ""
    changed = previous != str(business_id)
    if changed:
        await session.execute(
            text("SELECT set_config('app.business_id', :bid, true)"),
            {"bid": str(business_id)},
        )
    try:
        yield
    finally:
        if changed:
            await session.execute(
                text("SELECT set_config('app.business_id', :bid, true)"),
                {"bid": previous},
            )


# ── Budget ────────────────────────────────────────────────────────────────────


async def monthly_cap(session: AsyncSession, *, business_id: UUID) -> Decimal:
    cap = (await session.execute(text("""
        SELECT monthly_cap FROM amoeba.ai_budgets WHERE business_id = :bid
    """), {"bid": business_id})).scalar_one_or_none()
    return DEFAULT_MONTHLY_CAP if cap is None else Decimal(str(cap))


async def month_to_date_spend(session: AsyncSession, *, business_id: UUID) -> Decimal:
    spent = (await session.execute(text("""
        SELECT COALESCE(SUM(cost_amount), 0)
        FROM amoeba.agent_runs
        WHERE business_id = :bid
          AND created_at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
    """), {"bid": business_id})).scalar_one()
    return Decimal(str(spent))


async def budget_status(session: AsyncSession, *, business_id: UUID) -> dict[str, Any]:
    cap = await monthly_cap(session, business_id=business_id)
    spent = await month_to_date_spend(session, business_id=business_id)
    return {
        "cap": cap,
        "spent": spent,
        "remaining": max(cap - spent, Decimal("0")),
        "exceeded": spent >= cap,
    }


# ── Agents, runs and steps ────────────────────────────────────────────────────


async def load_agent(
    session: AsyncSession, *, business_id: UUID, agent_key: str
) -> dict[str, Any] | None:
    row = (await session.execute(text("""
        SELECT a.id, a.agent_key, a.name, a.description, a.status, a.risk_ceiling,
               a.active_version_id, a.archived_at,
               v.version_number, v.model_provider, v.model_name, v.system_prompt,
               v.configuration
        FROM amoeba.agents a
        LEFT JOIN amoeba.agent_versions v
          ON v.business_id = a.business_id AND v.id = a.active_version_id
        WHERE a.business_id = :bid AND a.agent_key = :key
    """), {"bid": business_id, "key": agent_key})).mappings().one_or_none()
    return dict(row) if row is not None else None


def is_runnable(agent: dict[str, Any]) -> bool:
    return agent["status"] == "active" and agent["archived_at"] is None


async def create_run(
    session: AsyncSession,
    *,
    business_id: UUID,
    agent: dict[str, Any],
    trigger_type: str,
    input: Any,
    status: str = "running",
) -> UUID:
    return (await session.execute(text("""
        INSERT INTO amoeba.agent_runs (
            business_id, agent_id, agent_version_id, status, trigger_type,
            input, started_at, cost_amount
        ) VALUES (
            :bid, :agent_id, :version_id, :status, :trigger_type,
            CAST(:input AS jsonb), now(), 0
        )
        RETURNING id
    """), {
        "bid": business_id,
        "agent_id": agent["id"],
        "version_id": agent["active_version_id"],
        "status": status,
        "trigger_type": trigger_type,
        "input": dumps(input or {}),
    })).scalar_one()


async def update_run_usage(
    session: AsyncSession, *, business_id: UUID, run_id: UUID, tally: UsageTally
) -> None:
    """Persist spend as it happens, so the budget sees a run still in flight."""
    await session.execute(text("""
        UPDATE amoeba.agent_runs
        SET token_usage = CAST(:usage AS jsonb), cost_amount = :cost
        WHERE business_id = :bid AND id = :run_id
    """), {
        "bid": business_id,
        "run_id": run_id,
        "usage": json.dumps(tally.to_json()),
        "cost": tally.cost,
    })


async def finish_run(
    session: AsyncSession,
    *,
    business_id: UUID,
    run_id: UUID,
    status: str,
    tally: UsageTally,
    output: Any = None,
    error: Any = None,
) -> None:
    await session.execute(text("""
        UPDATE amoeba.agent_runs
        SET status = :status,
            output = CAST(:output AS jsonb),
            error = CAST(:error AS jsonb),
            token_usage = CAST(:usage AS jsonb),
            cost_amount = :cost,
            completed_at = CASE WHEN CAST(:status AS text) = 'awaiting_approval'
                                THEN NULL ELSE now() END
        WHERE business_id = :bid AND id = :run_id
    """), {
        "bid": business_id,
        "run_id": run_id,
        "status": status,
        "output": dumps(output),
        "error": dumps(error),
        "usage": json.dumps(tally.to_json()),
        "cost": tally.cost,
    })


async def add_step(
    session: AsyncSession,
    *,
    business_id: UUID,
    run_id: UUID,
    step_type: str,
    status: str,
    input: Any = None,
    output: Any = None,
    error: Any = None,
    tool_id: UUID | None = None,
    completed: bool = True,
) -> UUID:
    return (await session.execute(text("""
        INSERT INTO amoeba.agent_run_steps (
            business_id, agent_run_id, step_number, step_type, status, tool_id,
            input, output, error, started_at, completed_at
        )
        SELECT CAST(:bid AS uuid), CAST(:run_id AS uuid),
               COALESCE(MAX(step_number), 0) + 1,
               CAST(:step_type AS text), CAST(:status AS text), CAST(:tool_id AS uuid),
               CAST(:input AS jsonb), CAST(:output AS jsonb), CAST(:error AS jsonb),
               now(), CASE WHEN CAST(:completed AS boolean) THEN now() END
        FROM amoeba.agent_run_steps
        WHERE business_id = :bid AND agent_run_id = :run_id
        RETURNING id
    """), {
        "bid": business_id,
        "run_id": run_id,
        "step_type": step_type,
        "status": status,
        "tool_id": tool_id,
        "input": dumps(input),
        "output": dumps(output),
        "error": dumps(error),
        "completed": completed,
    })).scalar_one()


async def tool_row_ids(session: AsyncSession, *, business_id: UUID) -> dict[str, dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT id, tool_key, enabled FROM amoeba.tools WHERE business_id = :bid
    """), {"bid": business_id})).mappings().all()
    return {row["tool_key"]: dict(row) for row in rows}


async def enabled_grants(
    session: AsyncSession, *, business_id: UUID, agent_id: UUID
) -> dict[str, dict[str, Any]]:
    """The agent's enabled grants on enabled tools, keyed by tool key."""
    rows = (await session.execute(text("""
        SELECT t.tool_key, t.id AS tool_id, g.id AS grant_id, g.max_risk_level
        FROM amoeba.agent_tool_grants g
        JOIN amoeba.tools t ON t.id = g.tool_id AND t.business_id = g.business_id
        WHERE g.business_id = :bid AND g.agent_id = :agent_id
          AND g.enabled AND t.enabled
    """), {"bid": business_id, "agent_id": agent_id})).mappings().all()
    return {row["tool_key"]: dict(row) for row in rows}
