"""One tool call, as a person, with no model in the loop.

The Claude connector (the local MCP server) brings its own model: Claude, on
the person's side, decides which tool to call. What Amoeba owes that call is
everything the runner does around a tool call and nothing it does around a
model call. So a connector call goes through `_Run.handle_tool_call` — the same
grant, ceiling, input and permission checks, the same `amoeba_app` session,
the same `agent_run_steps` row — inside a run of its own, under the
`claude_connector` agent. There is no prompt, no budget check and no spend:
nothing here calls a model.

Writes run directly, as the person (D2 (d), 2026-10-29): a `medium` tool does
what the person's own click would, with their permissions, and nothing waits
in the Approval Center. When Claude asks first is the person's choice, made in
their Cowork instructions. `MAX_EXPOSED_RISK` still sits above the agent's
ceiling and above every grant: a tool riskier than it is neither listed nor
run, even if a person raises the ceiling and grants it. In particular a `high`
tool — one that leaves the business, like emailing an invoice — which the
runner would turn into an approval request, never reaches the runner at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import registry, store
from amoeba_api.services.agent_runtime.registry import ToolSpec
from amoeba_api.services.agent_runtime.runner import (
    _MAX_TOOL_RESULT_CHARS,
    RUN_AS_ACTING_USER,
    _Run,
    acting_person,
    allowed,
)
from amoeba_api.services.agent_runtime.store import AgentPaused
from amoeba_api.services.agent_runtime.system_agents import CONNECTOR_AGENT_KEY, ensure_system_agents

#: D2 (d): writes yes, approval requests no.
MAX_EXPOSED_RISK = "medium"

#: Recorded as `agent_runs.trigger_type`, so connector calls can be told apart.
TRIGGER_TYPE = "mcp"


@dataclass(frozen=True)
class DirectResult:
    run_id: UUID
    is_error: bool
    #: Exactly what the runner's `tool_result` content would be.
    text: str
    #: The full JSON output; None on error, or when `text` was truncated.
    output: dict | None


async def _load(session: AsyncSession, *, business_id: UUID, agent_key: str) -> dict[str, Any]:
    await ensure_system_agents(session, business_id=business_id)
    agent = await store.load_agent(session, business_id=business_id, agent_key=agent_key)
    if agent is None:
        raise ApplicationError(
            status_code=404,
            problem_type="agent-not-found",
            title="Agent not found",
            detail=f"There is no agent called {agent_key} in this business.",
        )
    return agent


def _exposed(spec: ToolSpec) -> bool:
    return registry.risk_within(spec.risk, MAX_EXPOSED_RISK)


async def connector_tools(
    session: AsyncSession, *, business_id: UUID, agent_key: str = CONNECTOR_AGENT_KEY
) -> list[ToolSpec]:
    """The tools the connector may offer: granted, within the ceiling, and exposed.

    Not a promise for any one person: a listed tool with a `permission_key`
    is still refused, at call time, for someone who lacks it.
    """
    agent = await _load(session, business_id=business_id, agent_key=agent_key)
    grants = await store.enabled_grants(session, business_id=business_id, agent_id=agent["id"])
    return [
        spec
        for spec in registry.all_specs()
        if allowed(spec, grant=grants.get(spec.key), risk_ceiling=agent["risk_ceiling"])
        and _exposed(spec)
    ]


async def call_tool_as_person(
    session: AsyncSession,
    *,
    business_id: UUID,
    acting_user_id: UUID,
    tool_name: str,
    tool_input: dict,
    agent_key: str = CONNECTOR_AGENT_KEY,
) -> DirectResult:
    """Run one tool as `acting_user_id`, recorded as a one-step `mcp` run.

    `tool_name` is the model-facing name (`search_records`), as an MCP client
    sends it. A refusal is a result, not an exception — the run and its step
    say why — except for the refusals that happen before there is a run: a
    paused agent, an agent not set up to act for a person, and a person who is
    not a member of the business. The caller owns the transaction.
    """
    agent = await _load(session, business_id=business_id, agent_key=agent_key)
    if not store.is_runnable(agent):
        raise AgentPaused(agent_key)
    if agent["active_version_id"] is None:
        raise ApplicationError(
            status_code=409,
            problem_type="agent-has-no-version",
            title="Agent has no version",
            detail="This agent has no active version to run.",
        )
    configuration = store.from_json(agent["configuration"]) or {}
    if configuration.get("run_as") != RUN_AS_ACTING_USER:
        # Running as the agent would read with no membership at all; the
        # connector only ever speaks for a person.
        raise ApplicationError(
            status_code=422,
            problem_type="agent-needs-a-person",
            title="Agent needs a person",
            detail=f"The {agent_key} agent does not act on behalf of a person.",
        )
    person = await acting_person(session, business_id=business_id, user_id=acting_user_id)

    run_id = await store.create_run(
        session,
        business_id=business_id,
        agent=agent,
        trigger_type=TRIGGER_TYPE,
        input={
            "request": {"tool": tool_name, "input": tool_input},
            "acting_user_id": str(acting_user_id),
        },
    )
    run = _Run(
        session,
        business_id=business_id,
        agent=agent,
        run_id=run_id,
        acting_user_id=acting_user_id,
        grants=await store.enabled_grants(session, business_id=business_id, agent_id=agent["id"]),
        tool_ids=await store.tool_row_ids(session, business_id=business_id),
        person=person,
        tool_outputs=[],
    )

    spec = registry.by_model_name(tool_name)
    if spec is not None and not _exposed(spec):
        # Checked before `handle_tool_call`, whatever the grants say: past this
        # line a high tool would become an approval request, and a medium one
        # would run.
        await run._step(
            step_type="tool_call", status="denied", tool_id=run._tool_id(spec.key),
            input={"tool": spec.key, "input": tool_input},
            error={"code": "not_exposed", "risk": spec.risk},
        )
        block: dict[str, Any] = {
            "content": f"{spec.key} is not available through the connector. Nothing was run.",
            "is_error": True,
        }
    else:
        block = await run.handle_tool_call({"id": "mcp", "name": tool_name, "input": tool_input})

    is_error = bool(block.get("is_error"))
    await store.finish_run(
        session,
        business_id=business_id,
        run_id=run_id,
        status="failed" if is_error else "completed",
        tally=run.tally,
        output={"tool": tool_name},
    )
    content: str = block["content"]
    output = None
    if not is_error and run.tool_outputs and len(content) <= _MAX_TOOL_RESULT_CHARS:
        output = run.tool_outputs[-1]["output"]
    return DirectResult(run_id=run_id, is_error=is_error, text=content, output=output)
