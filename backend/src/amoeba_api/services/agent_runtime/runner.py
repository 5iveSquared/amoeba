"""Running a tool-use agent: the loop, and the checks around every call.

The loop is the ordinary Messages API tool loop. What makes it safe to point
at a business's books is what happens around each step:

* **Before every model call** the month's spend is checked against the
  business's cap. Reaching it stops the run with `budget_exceeded`.
* **Before every tool call** the agent must hold an enabled grant for the tool,
  and the tool's risk must sit within both the grant and the agent's ceiling.
  A call that fails either check is refused, recorded as `denied`, and the
  model is told it did not happen.
* **A `high` tool is never executed here.** It becomes an approval request, the
  step is recorded as `awaiting_approval`, and the model is told a person has
  to decide. `executor.execute_approved` runs it later, as that person.
* **Tool output is data.** It goes back to the model in `tool_result` blocks and
  nowhere else — never into the system prompt, which comes only from the
  agent's recorded version.
* **An agent can run as the person who asked.** A version whose configuration
  says `"run_as": "acting_user"` (Ask Amoeba) makes every tool call as that
  person — their principal, their membership — so a tool returns only what they
  could open themselves, and a tool whose `permission_key` they lack is refused
  before its handler runs. Every other agent runs as itself, as before.

Every model call and tool call is a row in `agent_run_steps`; tokens and cost
(Decimal) accumulate on the run as they happen.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

import anthropic
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess, authorize_business_access, has_permission
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import registry, store
from amoeba_api.services.agent_runtime.registry import Actor, ToolSpec
from amoeba_api.services.agent_runtime.store import AgentPaused, UsageTally
from amoeba_api.services.agent_runtime.system_agents import DEFAULT_MODEL, ensure_system_agents

logger = logging.getLogger(__name__)

#: A run that has not finished in this many model turns is not going to.
DEFAULT_MAX_ITERATIONS = 12

#: Per response. Large enough for a considered answer with adaptive thinking,
#: small enough to stay well inside non-streaming request timeouts.
_MAX_TOKENS = 16000

#: What the model gets back from one tool, in characters. A bounded result it
#: can read beats a complete one that crowds out everything else.
_MAX_TOOL_RESULT_CHARS = 20000

_PENDING_MESSAGE = (
    "Not done. This action needs a person's approval and has been sent to them. "
    "They may approve or decline it. Tell the user it is waiting for approval; "
    "do not say it has happened."
)


#: The configuration value that makes a run act as the person who started it.
RUN_AS_ACTING_USER = "acting_user"


def _attr(block: Any, name: str, default: Any = None) -> Any:
    if isinstance(block, dict):
        return block.get(name, default)
    return getattr(block, name, default)


def _bounded(result: Any) -> tuple[str, Any]:
    """The tool result as the model sees it, and as the step records it."""
    data = store.jsonable(result)
    rendered = json.dumps(data)
    if len(rendered) <= _MAX_TOOL_RESULT_CHARS:
        return rendered, data
    preview = rendered[:_MAX_TOOL_RESULT_CHARS]
    return (
        preview + f"\n[truncated: {len(rendered)} characters in full]",
        {"truncated": True, "characters": len(rendered), "preview": preview},
    )


_JSON_TYPES = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
}


def validate_input(schema: dict, value: Any) -> str | None:
    """A deliberately small check of a tool input against its JSON Schema.

    Covers what the registered schemas use: object shape, required keys, no
    unknown keys, primitive types, enums and integer bounds. The handler's own
    keyword-only signature is the second line of defence.
    """
    if not isinstance(value, dict):
        return "Input must be an object."
    properties = schema.get("properties", {})
    missing = [key for key in schema.get("required", []) if key not in value]
    if missing:
        return f"Missing required input: {', '.join(missing)}."
    if schema.get("additionalProperties") is False:
        unknown = sorted(set(value) - set(properties))
        if unknown:
            return f"Unknown input: {', '.join(unknown)}."
    for key, item in value.items():
        rule = properties.get(key, {})
        expected = _JSON_TYPES.get(rule.get("type", ""))
        if expected and (not isinstance(item, expected) or (isinstance(item, bool) and bool not in expected)):
            return f"{key} must be a {rule['type']}."
        if "enum" in rule and item not in rule["enum"]:
            return f"{key} must be one of {', '.join(map(str, rule['enum']))}."
        if rule.get("type") == "integer":
            if "minimum" in rule and item < rule["minimum"]:
                return f"{key} must be at least {rule['minimum']}."
            if "maximum" in rule and item > rule["maximum"]:
                return f"{key} must be at most {rule['maximum']}."
    return None


def allowed(spec: ToolSpec, *, grant: dict[str, Any] | None, risk_ceiling: str) -> bool:
    """The whole authorisation rule for an agent's tool call."""
    return (
        grant is not None
        and registry.risk_within(spec.risk, grant["max_risk_level"])
        and registry.risk_within(spec.risk, risk_ceiling)
    )


def _task_message(trigger_type: str, input: Any) -> str:
    # The request is data about what to do, framed as such. Whatever it says,
    # the system prompt — from the agent's recorded version — is the only
    # operator instruction the model receives.
    return (
        f"A run was requested ({trigger_type}). The request follows as JSON.\n"
        f"<request>\n{json.dumps(store.jsonable(input or {}), indent=2)}\n</request>"
    )


async def acting_person(
    session: AsyncSession, *, business_id: UUID, user_id: UUID
) -> tuple[Principal, BusinessAccess]:
    """The principal and business access of the person a run acts for.

    Built exactly as a request would build them: the same directory lookup, so
    a removed or suspended membership refuses here as it would at the door.
    The profile must be active too, as `get_principal` requires. The directory
    checks only the membership, so without this a suspended person whose
    membership was left active would still be acted for.
    """
    profile = (await session.execute(text("""
        SELECT id, auth_user_id, primary_email, display_name
        FROM amoeba.user_profiles WHERE id = :id AND status = 'active'
    """), {"id": user_id})).mappings().one_or_none()
    if profile is None:
        raise ApplicationError(
            status_code=404,
            problem_type="business-not-found",
            title="Business not found",
            detail="The business does not exist or is not available to this user.",
        )
    principal = Principal(
        profile_id=profile["id"],
        auth_user_id=profile["auth_user_id"] or profile["id"],
        email=profile["primary_email"],
        display_name=profile["display_name"] or "",
    )
    access = await authorize_business_access(session, principal, business_id)
    return principal, access


class _Run:
    """State for one run. Exists so the loop below reads as the loop."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        business_id: UUID,
        agent: dict[str, Any],
        run_id: UUID,
        acting_user_id: UUID | None,
        grants: dict[str, dict[str, Any]],
        tool_ids: dict[str, dict[str, Any]],
        person: tuple[Principal, BusinessAccess] | None = None,
        tool_outputs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.session = session
        self.business_id = business_id
        self.agent = agent
        self.run_id = run_id
        self.acting_user_id = acting_user_id
        self.grants = grants
        self.tool_ids = tool_ids
        self.tally = UsageTally()
        self.pending_approvals: list[UUID] = []
        #: Set when the run acts as a person: every tool call carries their access.
        self.person = person
        #: When the caller passes a list, each completed call's full output is
        #: appended as `{"tool", "output"}` — for callers (Ask Amoeba's
        #: citations) that must work from what tools returned, not from what
        #: the model says they returned.
        self.tool_outputs = tool_outputs

    def actor(self) -> Actor:
        if self.person is None:
            return Actor(kind="agent", agent_id=self.agent["id"], agent_run_id=self.run_id)
        principal, access = self.person
        return Actor(
            kind="user",
            agent_id=self.agent["id"],
            agent_run_id=self.run_id,
            user_id=principal.profile_id,
            access=access,
            principal=principal,
        )

    def _tool_id(self, key: str) -> UUID | None:
        row = self.tool_ids.get(key)
        return row["id"] if row else None

    async def _step(self, **kwargs: Any) -> UUID:
        return await store.add_step(
            self.session, business_id=self.business_id, run_id=self.run_id, **kwargs
        )

    def offered_tools(self) -> list[ToolSpec]:
        return [
            spec
            for spec in registry.all_specs()
            if allowed(spec, grant=self.grants.get(spec.key), risk_ceiling=self.agent["risk_ceiling"])
        ]

    async def handle_tool_call(self, block: Any) -> dict[str, Any]:
        tool_use_id = _attr(block, "id")
        name = _attr(block, "name")
        tool_input = _attr(block, "input") or {}

        def result(content: Any, *, is_error: bool = False) -> dict[str, Any]:
            rendered = content if isinstance(content, str) else json.dumps(store.jsonable(content))
            block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": rendered}
            if is_error:
                block["is_error"] = True
            return block

        spec = registry.by_model_name(name)
        if spec is None:
            await self._step(
                step_type="tool_call", status="denied",
                input={"tool": name, "input": tool_input},
                error={"code": "unknown_tool"},
            )
            return result(f"There is no tool named {name}. Nothing was run.", is_error=True)

        grant = self.grants.get(spec.key)
        if not allowed(spec, grant=grant, risk_ceiling=self.agent["risk_ceiling"]):
            await self._step(
                step_type="tool_call", status="denied", tool_id=self._tool_id(spec.key),
                input={"tool": spec.key, "input": tool_input},
                error={
                    "code": "not_granted" if grant is None else "above_risk_ceiling",
                    "risk": spec.risk,
                },
            )
            return result(
                f"This agent is not permitted to use {spec.key}. It was not run.",
                is_error=True,
            )

        problem = validate_input(spec.input_schema, tool_input)
        if problem is not None:
            await self._step(
                step_type="tool_call", status="failed", tool_id=self._tool_id(spec.key),
                input={"tool": spec.key, "input": tool_input},
                error={"code": "invalid_input", "message": problem},
            )
            return result(problem, is_error=True)

        if spec.risk == "high":
            preview: dict[str, Any] | None = None
            if spec.preview is not None:
                try:
                    preview = await spec.preview(self.session, business_id=self.business_id, **tool_input)
                except ApplicationError as exc:
                    # Refused before a person is ever asked: a request that
                    # cannot be carried out should not sit in their queue.
                    await self._step(
                        step_type="tool_call", status="failed", tool_id=self._tool_id(spec.key),
                        input={"tool": spec.key, "input": tool_input},
                        error={"code": exc.problem_type, "message": exc.detail},
                    )
                    return result(exc.detail, is_error=True)
            approval_id = await self._request_approval(spec, tool_input, preview=preview)
            return result(
                {"status": "pending_approval", "approval_request_id": str(approval_id), "message": _PENDING_MESSAGE}
            )

        if self.person is not None and spec.permission_key:
            # The person this run acts for must hold what the tool needs, exactly
            # as their own click would. Checked before the handler, so a refusal
            # reads nothing.
            if not await has_permission(self.person[1], spec.permission_key, self.session, None):  # type: ignore[arg-type]
                await self._step(
                    step_type="tool_call", status="denied", tool_id=self._tool_id(spec.key),
                    input={"tool": spec.key, "input": tool_input},
                    error={"code": "permission_denied", "permission_key": spec.permission_key},
                )
                return result(
                    f"The person you are acting for does not have the {spec.permission_key} "
                    f"permission, so {spec.key} was not run and returned nothing. Tell them "
                    "this needs access they do not have.",
                    is_error=True,
                )

        actor = self.actor()
        try:
            async with self.session.begin_nested():
                output = await spec.handler(
                    self.session, business_id=self.business_id, actor=actor, **tool_input
                )
        except ApplicationError as exc:
            await self._step(
                step_type="tool_call", status="failed", tool_id=self._tool_id(spec.key),
                input={"tool": spec.key, "input": tool_input},
                error={"code": exc.problem_type, "message": exc.detail},
            )
            return result(exc.detail, is_error=True)
        except Exception as exc:  # noqa: BLE001 - a tool failure is a result, not a crash
            logger.warning(
                "agent_runtime.tool-failed",
                extra={"tool": spec.key, "run_id": str(self.run_id)},
                exc_info=True,
            )
            await self._step(
                step_type="tool_call", status="failed", tool_id=self._tool_id(spec.key),
                input={"tool": spec.key, "input": tool_input},
                error={"code": "tool_error", "type": type(exc).__name__},
            )
            return result("The tool failed. Nothing further is known.", is_error=True)

        if self.tool_outputs is not None:
            self.tool_outputs.append({"tool": spec.key, "output": store.jsonable(output)})
        rendered, recorded = _bounded(output)
        await self._step(
            step_type="tool_call", status="completed", tool_id=self._tool_id(spec.key),
            input={"tool": spec.key, "input": tool_input},
            output=recorded,
        )
        return result(rendered)

    async def _request_approval(
        self, spec: ToolSpec, tool_input: dict[str, Any], *, preview: dict[str, Any] | None = None
    ) -> UUID:
        step_id = await self._step(
            step_type="tool_call", status="awaiting_approval", tool_id=self._tool_id(spec.key),
            input={"tool": spec.key, "input": tool_input}, completed=False,
        )
        resource_id: UUID | None = None
        if spec.resource_id_field and tool_input.get(spec.resource_id_field):
            try:
                resource_id = UUID(str(tool_input[spec.resource_id_field]))
            except ValueError:
                resource_id = None
        summary = f"{self.agent['name']} asks to {spec.name.lower()}"
        payload = {
            "tool_key": spec.key,
            "input": tool_input,
            "agent_run_id": str(self.run_id),
            "agent_run_step_id": str(step_id),
            "summary": summary,
            "permission_key": spec.permission_key,
            "requested_for_user_id": str(self.acting_user_id) if self.acting_user_id else None,
        }
        if preview is not None:
            payload["preview"] = store.jsonable(preview)
        approval_id = (await self.session.execute(text("""
            INSERT INTO amoeba.approval_requests (
                business_id, resource_type, resource_id, action_key, risk_level,
                status, requested_by_agent_id, request_payload
            ) VALUES (
                :bid, :resource_type, :resource_id, :action_key, 'high',
                'pending', :agent_id, CAST(:payload AS jsonb)
            )
            RETURNING id
        """), {
            "bid": self.business_id,
            "resource_type": spec.resource_type,
            "resource_id": resource_id,
            "action_key": spec.key,
            "agent_id": self.agent["id"],
            "payload": store.dumps(payload),
        })).scalar_one()
        await self.session.execute(text("""
            INSERT INTO amoeba.approval_steps (
                business_id, approval_request_id, step_number, required_approvals, status
            ) VALUES (:bid, :request_id, 1, 1, 'pending')
        """), {"bid": self.business_id, "request_id": approval_id})
        await self.session.execute(text("""
            UPDATE amoeba.agent_run_steps
            SET output = CAST(:output AS jsonb)
            WHERE business_id = :bid AND id = :step_id
        """), {
            "bid": self.business_id,
            "step_id": step_id,
            "output": store.dumps({"approval_request_id": approval_id, "summary": summary}),
        })
        self.pending_approvals.append(approval_id)
        return approval_id


async def _default_client(session: AsyncSession) -> Any:
    """The Anthropic client every agent runs through.

    The key comes from `deployment_settings`, so a deployment that was never
    given `AMOEBA_ANTHROPIC_API_KEY` can be handed one on the Setup screen
    instead — hence the session. The problem type is unchanged: `agent_tasks`
    reads it to decide that a queued task should wait rather than burn an
    attempt on something no retry can fix.
    """
    from amoeba_api.services import deployment_settings

    api_key = await deployment_settings.effective(session, "anthropic_api_key")
    if not api_key:
        raise deployment_settings.not_configured(
            "anthropic_api_key",
            problem_type="agents-not-configured",
            title="Agents are not configured",
        )
    return anthropic.AsyncAnthropic(api_key=api_key)


async def run_agent(
    session: AsyncSession,
    *,
    business_id: UUID,
    agent_key: str,
    trigger_type: str,
    input: dict,
    acting_user_id: UUID | None,
    client: Any = None,
    history: list[dict[str, Any]] | None = None,
    tool_outputs: list[dict[str, Any]] | None = None,
) -> dict:
    """Run one agent to completion. Returns `{run_id, status, output, cost_amount}`.

    `cost_amount` is a Decimal. The run's rows are written on `session`; the
    caller owns the transaction, as every route here does.

    `history` is earlier turns of a conversation as plain `{"role", "content"}`
    messages, placed before this run's request. `tool_outputs`, when given a
    list, receives every completed tool call's output (see `_Run`).

    An agent whose version configuration has `"run_as": "acting_user"` runs
    every tool as `acting_user_id`, and refuses to start without one.
    """
    await ensure_system_agents(session, business_id=business_id)
    agent = await store.load_agent(session, business_id=business_id, agent_key=agent_key)
    if agent is None:
        raise ApplicationError(
            status_code=404,
            problem_type="agent-not-found",
            title="Agent not found",
            detail=f"There is no agent called {agent_key} in this business.",
        )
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
    person: tuple[Principal, BusinessAccess] | None = None
    if configuration.get("run_as") == RUN_AS_ACTING_USER:
        if acting_user_id is None:
            raise ApplicationError(
                status_code=422,
                problem_type="agent-needs-a-person",
                title="Agent needs a person",
                detail=f"The {agent_key} agent acts on behalf of a person and cannot run without one.",
            )
        person = await acting_person(session, business_id=business_id, user_id=acting_user_id)
    client = client if client is not None else await _default_client(session)

    run_id = await store.create_run(
        session,
        business_id=business_id,
        agent=agent,
        trigger_type=trigger_type,
        input={
            "request": input,
            "acting_user_id": str(acting_user_id) if acting_user_id else None,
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
        tool_outputs=tool_outputs,
    )
    tools = [spec.to_model_tool() for spec in run.offered_tools()]
    max_iterations = int(configuration.get("max_iterations") or DEFAULT_MAX_ITERATIONS)
    model = agent["model_name"] or DEFAULT_MODEL

    messages: list[dict[str, Any]] = [
        {"role": message["role"], "content": message["content"]} for message in history or []
    ]
    messages.append({"role": "user", "content": _task_message(trigger_type, input)})
    status = "failed"
    output: dict[str, Any] | None = None
    error: dict[str, Any] | None = None

    for iteration in range(1, max_iterations + 1):
        budget = await store.budget_status(session, business_id=business_id)
        if budget["exceeded"]:
            status = "budget_exceeded"
            error = {"code": "budget_exceeded", "cap": budget["cap"], "spent": budget["spent"]}
            await run._step(step_type="budget_check", status="budget_exceeded", output=error)
            break

        request: dict[str, Any] = {
            "model": model,
            "max_tokens": _MAX_TOKENS,
            "system": agent["system_prompt"],
            "messages": messages,
            "thinking": {"type": "adaptive"},
        }
        if tools:
            request["tools"] = tools
        try:
            response = await client.messages.create(**request)
        except Exception as exc:  # noqa: BLE001 - recorded on the run, not raised
            logger.warning("agent_runtime.model-call-failed", extra={"run_id": str(run_id)}, exc_info=True)
            error = {"code": "model_error", "type": type(exc).__name__, "message": str(exc)[:500]}
            await run._step(
                step_type="model_call", status="failed", input={"iteration": iteration}, error=error
            )
            break

        call_cost = run.tally.add(_attr(response, "model") or model, _attr(response, "usage"))
        await store.update_run_usage(session, business_id=business_id, run_id=run_id, tally=run.tally)

        content = list(_attr(response, "content") or [])
        stop_reason = _attr(response, "stop_reason")
        text_out = "\n".join(
            _attr(block, "text") or "" for block in content if _attr(block, "type") == "text"
        ).strip()
        tool_calls = [block for block in content if _attr(block, "type") == "tool_use"]
        await run._step(
            step_type="model_call",
            status="completed",
            input={"iteration": iteration},
            output={
                "stop_reason": stop_reason,
                "text": text_out,
                "tool_calls": [_attr(block, "name") for block in tool_calls],
                "cost_amount": call_cost,
            },
        )
        # Appended as returned, thinking blocks included: the API expects them
        # back unchanged on the next turn of a tool loop.
        messages.append({"role": "assistant", "content": content})

        if stop_reason == "tool_use" and tool_calls:
            results = [await run.handle_tool_call(block) for block in tool_calls]
            # All results in one user turn, in call order.
            messages.append({"role": "user", "content": results})
            continue

        if stop_reason == "refusal":
            error = {"code": "refusal"}
            output = {"text": text_out}
            break
        status = "completed"
        output = {"text": text_out, "stop_reason": stop_reason}
        break
    else:
        error = {"code": "iteration_limit", "max_iterations": max_iterations}

    if run.pending_approvals:
        output = {**(output or {}), "pending_approvals": run.pending_approvals}
        if status == "completed":
            status = "awaiting_approval"

    await store.finish_run(
        session,
        business_id=business_id,
        run_id=run_id,
        status=status,
        tally=run.tally,
        output=output,
        error=error,
    )
    return {
        "run_id": run_id,
        "status": status,
        "output": store.jsonable(output),
        "cost_amount": run.tally.cost,
    }
