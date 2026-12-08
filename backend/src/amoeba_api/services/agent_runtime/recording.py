"""Recording agents that are not tool loops.

The email classifier and the statement reader each make a model call and hand
the answer to code. They were already careful about what they do with that
answer; what they did not do was leave a trace — no run, no cost, nothing to
hold against the monthly budget. `recorded_run` adds that around them without
changing what they do.

    async with recorded_run(session, business_id=..., agent_key="statement_reader",
                            trigger_type="manual", input={...}) as run:
        response = await client.messages.parse(...)
        run.usage(response.usage)
        run.step("model_call", {"file": "..."}, {"rows": 12})

`step` and `usage` only buffer — the classifier calls models concurrently while
the session sits idle, and an `AsyncSession` cannot take statements from two
tasks at once. Everything is written when the block exits.

Code that makes a model call deep inside a module (and should not grow a new
parameter to receive a handle) calls `note_usage(model, usage)`, which reports
to whichever recorded run is active in the current context, or does nothing.

Recording is additive, so it must never be the reason the work fails. A
database error while recording is logged and swallowed inside a savepoint. The
two refusals that are deliberate — the agent is paused, or the month's budget
is spent — raise `AgentUnavailable` before any work starts.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.services.agent_runtime import store
from amoeba_api.services.agent_runtime.store import (  # noqa: F401 - re-exported
    AgentPaused,
    AgentUnavailable,
    BudgetExceeded,
    UsageTally,
    business_context,
)

logger = logging.getLogger(__name__)

_ACTIVE_RUN: contextvars.ContextVar[RunHandle | None] = contextvars.ContextVar(
    "amoeba_active_agent_run", default=None
)

#: Steps kept per recorded run. A scan of a thousand messages is one run, and a
#: trace with a thousand rows is not one anybody reads.
_MAX_BUFFERED_STEPS = 200


@dataclass
class RunHandle:
    business_id: UUID
    agent_key: str
    run_id: UUID | None
    model_name: str | None
    tally: UsageTally = field(default_factory=UsageTally)
    steps: list[dict[str, Any]] = field(default_factory=list)
    dropped_steps: int = 0
    output: Any = None

    def step(self, step_type: str, input: Any = None, output: Any = None, *, status: str = "completed") -> None:
        if len(self.steps) >= _MAX_BUFFERED_STEPS:
            self.dropped_steps += 1
            return
        self.steps.append(
            {"step_type": step_type, "status": status, "input": input, "output": output}
        )

    def usage(self, usage: Any, *, model: str | None = None) -> Decimal:
        return self.tally.add(model or self.model_name, usage)

    def set_output(self, output: Any) -> None:
        self.output = output

    @property
    def cost(self) -> Decimal:
        return self.tally.cost


def note_usage(model: str | None, usage: Any) -> None:
    """Report a model call's usage to the active recorded run, if any."""
    handle = _ACTIVE_RUN.get()
    if handle is not None:
        handle.usage(usage, model=model)


def current_run() -> RunHandle | None:
    return _ACTIVE_RUN.get()


async def _open_run(
    session: AsyncSession,
    *,
    business_id: UUID,
    agent_key: str,
    trigger_type: str,
    input: Any,
    enforce_budget: bool,
) -> RunHandle:
    from amoeba_api.services.agent_runtime.system_agents import ensure_system_agents

    async with business_context(session, business_id):
        try:
            async with session.begin_nested():
                await ensure_system_agents(session, business_id=business_id)
                agent = await store.load_agent(
                    session, business_id=business_id, agent_key=agent_key
                )
        except Exception:
            logger.warning(
                "agent_runtime.record.setup-failed",
                extra={"business_id": str(business_id), "agent_key": agent_key},
                exc_info=True,
            )
            return RunHandle(business_id=business_id, agent_key=agent_key, run_id=None, model_name=None)

        if agent is None or agent["active_version_id"] is None:
            return RunHandle(business_id=business_id, agent_key=agent_key, run_id=None, model_name=None)
        if not store.is_runnable(agent):
            raise AgentPaused(agent_key)

        if enforce_budget:
            budget = await store.budget_status(session, business_id=business_id)
            if budget["exceeded"]:
                # Recorded, so "why did nothing get classified" has an answer
                # on the agent's own page.
                try:
                    async with session.begin_nested():
                        run_id = await store.create_run(
                            session,
                            business_id=business_id,
                            agent=agent,
                            trigger_type=trigger_type,
                            input=input,
                            status="budget_exceeded",
                        )
                        await store.finish_run(
                            session,
                            business_id=business_id,
                            run_id=run_id,
                            status="budget_exceeded",
                            tally=UsageTally(),
                            error={"code": "budget_exceeded", "cap": budget["cap"], "spent": budget["spent"]},
                        )
                except Exception:
                    logger.warning("agent_runtime.record.budget-row-failed", exc_info=True)
                raise BudgetExceeded(cap=budget["cap"], spent=budget["spent"])

        try:
            async with session.begin_nested():
                run_id = await store.create_run(
                    session,
                    business_id=business_id,
                    agent=agent,
                    trigger_type=trigger_type,
                    input=input,
                )
        except Exception:
            logger.warning("agent_runtime.record.create-failed", exc_info=True)
            run_id = None
        return RunHandle(
            business_id=business_id,
            agent_key=agent_key,
            run_id=run_id,
            model_name=agent["model_name"],
        )


async def _close_run(
    session: AsyncSession, handle: RunHandle, *, status: str, error: Any = None
) -> None:
    if handle.run_id is None:
        return
    try:
        async with business_context(session, handle.business_id):
            async with session.begin_nested():
                for step in handle.steps:
                    await store.add_step(
                        session,
                        business_id=handle.business_id,
                        run_id=handle.run_id,
                        **step,
                    )
                output = handle.output
                if handle.dropped_steps:
                    output = {"result": output, "steps_not_recorded": handle.dropped_steps}
                await store.finish_run(
                    session,
                    business_id=handle.business_id,
                    run_id=handle.run_id,
                    status=status,
                    tally=handle.tally,
                    output=output,
                    error=error,
                )
    except Exception:
        logger.warning(
            "agent_runtime.record.close-failed",
            extra={"run_id": str(handle.run_id)},
            exc_info=True,
        )


@asynccontextmanager
async def recorded_run(
    session: AsyncSession,
    *,
    business_id: UUID,
    agent_key: str,
    trigger_type: str,
    input: Any,
    enforce_budget: bool = True,
) -> AsyncIterator[RunHandle]:
    """Record one invocation of a non-loop agent as an `agent_runs` row.

    Raises `AgentPaused` or `BudgetExceeded` (both `AgentUnavailable`) before
    the body runs when the agent may not run. `enforce_budget=False` is for
    agents that spend nothing, like the deterministic accounting diagnosis.
    """
    handle = await _open_run(
        session,
        business_id=business_id,
        agent_key=agent_key,
        trigger_type=trigger_type,
        input=input,
        enforce_budget=enforce_budget,
    )
    token = _ACTIVE_RUN.set(handle)
    try:
        yield handle
    except Exception as exc:
        _ACTIVE_RUN.reset(token)
        token = None
        # The caller's transaction may be about to roll back, taking this row
        # with it. Recording the failure is still right when it does commit.
        await _close_run(
            session,
            handle,
            status="failed",
            error={"type": type(exc).__name__, "message": str(exc)[:500]},
        )
        raise
    finally:
        if token is not None:
            _ACTIVE_RUN.reset(token)
    await _close_run(session, handle, status="completed")
