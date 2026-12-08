"""The tools an agent may be given, and how dangerous each one is.

The registry is code, not configuration. A tool is a thin wrapper over a service
function a person's click already calls — an agent is a user with a narrower
badge, so it reaches the books through exactly the same doors.

Each business gets its own `amoeba.tools` row per registered tool, written by
`system_agents.ensure_system_agents`. Grants point at those rows; the risk that
decides whether a call is allowed comes from here, so lowering a tool's risk in
the database cannot talk the runtime into executing it.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

if TYPE_CHECKING:
    from amoeba_api.api.dependencies import BusinessAccess
    from amoeba_api.auth.claims import Principal


RiskLevel = Literal["low", "medium", "high", "prohibited"]

#: Ordering for "is this tool within that ceiling". `prohibited` sits above
#: everything, so no grant or ceiling can ever admit it.
RISK_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2, "prohibited": 3}

#: The Messages API only accepts `[a-zA-Z0-9_-]{1,64}` as a tool name, and our
#: keys are dotted (`search.records`). The model sees the underscored form.
_MODEL_NAME = re.compile(r"[^a-zA-Z0-9_-]")


@dataclass(frozen=True)
class Actor:
    """Who a tool handler is running as.

    `agent` during a run: no membership, so no permission check can pass on its
    behalf. `user` when a person approved a high-risk call and the executor runs
    it with that person's access and principal — the same identity their own
    click would have carried.
    """

    kind: Literal["agent", "user"]
    agent_id: UUID | None = None
    agent_run_id: UUID | None = None
    user_id: UUID | None = None
    access: BusinessAccess | None = None
    principal: Principal | None = None
    request_id: str = "agent-runtime"


@dataclass(frozen=True)
class ToolSpec:
    key: str
    name: str
    #: What the model sees. Written for the model, not for a settings screen.
    description: str
    risk: RiskLevel
    input_schema: dict
    #: `(session, *, business_id, actor, **input) -> dict`.
    handler: Callable[..., Awaitable[dict]]
    #: The permission a person must hold to approve and execute this tool. Only
    #: meaningful for `high` tools, which always run as the approving person.
    permission_key: str | None = None
    #: What an approval request for this tool is about, for the Approval Center.
    resource_type: str = "agent_tool"
    #: The input field naming that resource, if any.
    resource_id_field: str | None = None
    #: For `high` tools: `(session, *, business_id, **input) -> dict`, run when
    #: the agent asks, before any approval request exists. It checks the input
    #: against real records — raising `ApplicationError` refuses the request on
    #: the spot — and returns what the approver must see that the input does not
    #: say (e.g. the recipient an email will go to). Stored as `preview` on the
    #: request. Execution still re-checks everything: a preview is what was true
    #: when the agent asked, not a promise.
    preview: Callable[..., Awaitable[dict]] | None = None
    #: Undoes or cancels something already in the books (a void, an unmatch).
    #: Only a hint to the client, which may ask before calling it; it changes
    #: nothing about who may call it.
    destructive: bool = False

    @property
    def model_name(self) -> str:
        return model_tool_name(self.key)

    def to_model_tool(self) -> dict[str, Any]:
        return {
            "name": self.model_name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


_REGISTRY: dict[str, ToolSpec] = {}


def model_tool_name(key: str) -> str:
    return _MODEL_NAME.sub("_", key)[:64]


def register(spec: ToolSpec) -> None:
    if spec.risk not in RISK_ORDER:
        raise ValueError(f"Unknown risk level {spec.risk!r} for tool {spec.key}")
    for existing in _REGISTRY.values():
        # Two keys that collapse to the same model-facing name would make the
        # model's choice ambiguous, and the wrong one might be the risky one.
        if existing.key != spec.key and existing.model_name == spec.model_name:
            raise ValueError(f"Tool {spec.key} collides with {existing.key}")
    _REGISTRY[spec.key] = spec


def unregister(key: str) -> None:
    """Remove a tool. Tests use this to clean up tools they registered."""
    _REGISTRY.pop(key, None)


def get(key: str) -> ToolSpec:
    _ensure_builtins()
    try:
        return _REGISTRY[key]
    except KeyError:
        raise KeyError(f"No tool registered as {key!r}") from None


def all_specs() -> list[ToolSpec]:
    _ensure_builtins()
    return sorted(_REGISTRY.values(), key=lambda spec: spec.key)


def by_model_name(name: str) -> ToolSpec | None:
    _ensure_builtins()
    return next((spec for spec in _REGISTRY.values() if spec.model_name == name), None)


def risk_within(risk: str, ceiling: str) -> bool:
    """Whether `risk` is at or below `ceiling`. `prohibited` never is."""
    if risk == "prohibited":
        return False
    return RISK_ORDER.get(risk, 99) <= RISK_ORDER.get(ceiling, -1)


def _ensure_builtins() -> None:
    # Imported lazily: the built-in handlers pull in the service layer, and the
    # service layer must be able to import the registry without a cycle.
    from amoeba_api.services.agent_runtime import tools_builtin  # noqa: F401
    from amoeba_api.services.agent_runtime import tools_read  # noqa: F401
    from amoeba_api.services.agent_runtime import tools_write  # noqa: F401
    from amoeba_api.services.agent_runtime import workers

    workers.load_tools()
