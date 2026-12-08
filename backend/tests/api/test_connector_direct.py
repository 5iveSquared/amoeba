"""The Claude connector: one tool call, as a person, with no model in the loop.

What is under test is the boundary the MCP server will stand on:

* a call runs as the person, under `amoeba_app` with the tenant set, and a tool
  needing a permission they lack is refused before its handler runs;
* every call is an `agent_runs` row with one step, costing nothing, and the
  model is never called;
* nothing above `MAX_EXPOSED_RISK` (medium: writes yes, approval requests
  no) is listed or run, whatever the grants and the agent's ceiling say;
* a business set up before a tool existed gets the connector's grant for it,
  and a grant a person switched off stays off;
* a non-member, a paused agent and an ungranted tool are all refused.
"""

from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import establish_tenant_context
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import direct, registry, runner, store, system_agents
from amoeba_api.services.agent_runtime.registry import ToolSpec
from amoeba_api.services.agent_runtime.store import AgentPaused
from amoeba_api.services.agent_runtime.system_agents import CONNECTOR_AGENT_KEY, CONNECTOR_GRANTS

BUSINESS = UUID("14000000-0000-0000-0000-0000000000a1")
OWNER = UUID("44000000-0000-0000-0000-0000000000b1")
MEMBER = UUID("44000000-0000-0000-0000-0000000000b2")
OUTSIDER = UUID("44000000-0000-0000-0000-0000000000b3")

#: A real permission a plain member does not hold (as in test_ask_amoeba).
GATED_PERMISSION = "memberships.manage"

#: Probes granted to the connector by `_grant_probes`. `test.ungranted` is
#: registered but never granted.
GRANTED_PROBES = ("test.whoami", "test.gated", "test.big")


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
    """One business; an owner holding the gated permission, a viewer, an outsider."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                "VALUES (%s,'memberships','high') ON CONFLICT (permission_key) DO NOTHING",
                (GATED_PERMISSION,),
            )
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                "VALUES (%s,'Connector Co LLC','Connector Co','connector-co')",
                (BUSINESS,),
            )
            owner_role, member_role = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high'), (%s,%s,'viewer','Viewer','low')",
                (owner_role, BUSINESS, member_role, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = %s",
                (BUSINESS, owner_role, GATED_PERMISSION),
            )
            for profile_id in (OWNER, MEMBER, OUTSIDER):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                    "VALUES (%s,%s,'Person','active')",
                    (profile_id, profile_id),
                )
            for profile_id, role_id in ((OWNER, owner_role), (MEMBER, member_role)):
                membership_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                    "VALUES (%s,%s,%s,'active')",
                    (membership_id, BUSINESS, profile_id),
                )
                cursor.execute(
                    "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                    "VALUES (%s,%s,%s)",
                    (BUSINESS, membership_id, role_id),
                )


@pytest.fixture()
def seen() -> list[dict[str, Any]]:
    return []


@pytest.fixture()
def probe_tools(seen) -> Iterator[None]:
    """Low tools that record who they ran as. Registered before the first
    `ensure_system_agents`, so they get `tools` rows."""

    async def whoami(session, *, business_id, actor) -> dict:
        row = (await session.execute(text(
            "SELECT current_user AS role, current_setting('app.business_id', true) AS bid"
        ))).mappings().one()
        seen.append({
            "tool": "whoami",
            "kind": actor.kind,
            "user_id": actor.user_id,
            "role": row["role"],
            "bid": row["bid"],
        })
        return {"you": str(actor.user_id)}

    async def gated(session, *, business_id, actor) -> dict:
        seen.append({"tool": "gated", "user_id": actor.user_id})
        return {"secret": "the role matrix"}

    async def big(session, *, business_id, actor) -> dict:
        return {"blob": "x" * 30000}

    async def ungranted(session, *, business_id, actor) -> dict:
        seen.append({"tool": "ungranted"})
        return {}

    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    registry.register(ToolSpec("test.whoami", "Who am I", "Reports the actor.", "low", empty, whoami))
    registry.register(ToolSpec(
        "test.gated", "Gated read", "Reads something permissioned.", "low", empty, gated,
        permission_key=GATED_PERMISSION,
    ))
    registry.register(ToolSpec("test.big", "Big read", "Returns a lot.", "low", empty, big))
    registry.register(ToolSpec("test.ungranted", "Not granted", "Never granted.", "low", empty, ungranted))
    try:
        yield
    finally:
        for key in ("test.whoami", "test.gated", "test.big", "test.ungranted"):
            registry.unregister(key)


@pytest.fixture()
async def session(clean_database, probe_tools) -> AsyncIterator[AsyncSession]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            await establish_tenant_context(db, BUSINESS)
            await system_agents.ensure_system_agents(db, business_id=BUSINESS)
            yield db
    finally:
        await engine.dispose()


async def _grant(db: AsyncSession, keys: tuple[str, ...], *, risk: str = "low") -> None:
    await db.execute(text("""
        INSERT INTO amoeba.agent_tool_grants (business_id, agent_id, tool_id, max_risk_level)
        SELECT a.business_id, a.id, t.id, :risk
        FROM amoeba.agents a
        JOIN amoeba.tools t ON t.business_id = a.business_id
        WHERE a.business_id = :bid AND a.agent_key = :agent AND t.tool_key = ANY(:keys)
        ON CONFLICT DO NOTHING
    """), {"bid": BUSINESS, "agent": CONNECTOR_AGENT_KEY, "keys": list(keys), "risk": risk})


async def _grant_probes(db: AsyncSession) -> None:
    await _grant(db, GRANTED_PROBES)


async def _call(db: AsyncSession, tool: str, *, user: UUID = OWNER, **tool_input) -> direct.DirectResult:
    return await direct.call_tool_as_person(
        db, business_id=BUSINESS, acting_user_id=user,
        tool_name=registry.model_tool_name(tool), tool_input=tool_input,
    )


async def _steps(db: AsyncSession, run_id: UUID) -> list[dict[str, Any]]:
    rows = (await db.execute(text("""
        SELECT s.step_type, s.status, s.error, t.tool_key
        FROM amoeba.agent_run_steps s LEFT JOIN amoeba.tools t ON t.id = s.tool_id
        WHERE s.agent_run_id = :run_id ORDER BY s.step_number
    """), {"run_id": run_id})).mappings().all()
    return [dict(row) for row in rows]


@pytest.mark.anyio
async def test_connector_agent_defined(session):
    agent = (await session.execute(text("""
        SELECT a.risk_ceiling, a.status, v.model_provider, v.model_name, v.configuration
        FROM amoeba.agents a JOIN amoeba.agent_versions v ON v.id = a.active_version_id
        WHERE a.business_id = :bid AND a.agent_key = :key
    """), {"bid": BUSINESS, "key": CONNECTOR_AGENT_KEY})).mappings().one()
    assert agent["risk_ceiling"] == "medium"
    assert agent["status"] == "active"
    assert (agent["model_provider"], agent["model_name"]) == ("external", "claude-connector")
    assert store.from_json(agent["configuration"])["run_as"] == "acting_user"

    granted = (await session.execute(text("""
        SELECT t.tool_key, g.max_risk_level
        FROM amoeba.agent_tool_grants g
        JOIN amoeba.agents a ON a.id = g.agent_id
        JOIN amoeba.tools t ON t.id = g.tool_id
        WHERE a.business_id = :bid AND a.agent_key = :key
    """), {"bid": BUSINESS, "key": CONNECTOR_AGENT_KEY})).all()
    assert {key for key, _ in granted} == set(CONNECTOR_GRANTS)
    assert dict(granted) == CONNECTOR_GRANTS

    listed = {spec.key for spec in await direct.connector_tools(session, business_id=BUSINESS)}
    assert listed == set(CONNECTOR_GRANTS)


@pytest.mark.anyio
async def test_runs_as_person_under_app_role(session, seen):
    await _grant_probes(session)
    result = await _call(session, "test.whoami")

    assert result.is_error is False
    assert result.output == {"you": str(OWNER)}
    assert seen == [{
        "tool": "whoami", "kind": "user", "user_id": OWNER,
        "role": "amoeba_app", "bid": str(BUSINESS),
    }]


@pytest.mark.anyio
async def test_records_one_mcp_run_with_one_step(session):
    await _grant_probes(session)
    result = await _call(session, "test.whoami")

    runs = (await session.execute(text("""
        SELECT id, status, cost_amount, input, output FROM amoeba.agent_runs
        WHERE business_id = :bid AND trigger_type = 'mcp'
    """), {"bid": BUSINESS})).mappings().all()
    assert len(runs) == 1
    run = runs[0]
    assert run["id"] == result.run_id
    assert run["status"] == "completed"
    assert run["cost_amount"] == 0
    assert run["input"] == {
        "request": {"tool": "test_whoami", "input": {}},
        "acting_user_id": str(OWNER),
    }
    assert run["output"] == {"tool": "test_whoami"}
    assert [(s["step_type"], s["status"]) for s in await _steps(session, result.run_id)] == [
        ("tool_call", "completed")
    ]


@pytest.mark.anyio
async def test_never_calls_the_model(session, monkeypatch):
    async def no_model(_session):
        raise AssertionError("the connector must never call the model")

    monkeypatch.setattr(runner, "_default_client", no_model)
    await _grant_probes(session)

    result = await _call(session, "test.whoami")

    assert result.is_error is False


@pytest.mark.anyio
async def test_ungranted_tool_denied(session, seen):
    await _grant_probes(session)
    result = await _call(session, "test.ungranted")

    assert result.is_error is True
    assert result.output is None
    steps = await _steps(session, result.run_id)
    assert [(s["status"], s["error"]["code"]) for s in steps] == [("denied", "not_granted")]
    assert seen == []
    listed = {spec.key for spec in await direct.connector_tools(session, business_id=BUSINESS)}
    assert "test.ungranted" not in listed


@pytest.mark.anyio
@pytest.mark.parametrize("risk", ["high", "prohibited"])
async def test_tool_above_max_exposed_risk_never_exposed_even_when_granted(session, risk):
    called: list[str] = []
    key = f"test.exposed_{risk}"

    async def handler(_session, **_kwargs) -> dict:
        called.append("handler")
        return {}

    async def preview(_session, **_kwargs) -> dict:
        called.append("preview")
        return {}

    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    registry.register(ToolSpec(
        key, "Above the line", "Must never be reachable.", risk, empty, handler,
        preview=preview if risk == "high" else None,
    ))
    try:
        # Tools only get `tools` rows when agents are (re)ensured.
        await system_agents.ensure_system_agents(session, business_id=BUSINESS)
        await session.execute(text("""
            UPDATE amoeba.agents SET risk_ceiling = 'high'
            WHERE business_id = :bid AND agent_key = :key
        """), {"bid": BUSINESS, "key": CONNECTOR_AGENT_KEY})
        await _grant(session, (key,), risk=risk)
        requests_before = (await session.execute(text(
            "SELECT count(*) FROM amoeba.approval_requests"
        ))).scalar_one()

        listed = {spec.key for spec in await direct.connector_tools(session, business_id=BUSINESS)}
        assert key not in listed

        result = await _call(session, key)

        assert result.is_error is True
        assert result.text == f"{key} is not available through the connector. Nothing was run."
        assert result.output is None
        steps = await _steps(session, result.run_id)
        assert [(s["status"], s["error"], s["tool_key"]) for s in steps] == [
            ("denied", {"code": "not_exposed", "risk": risk}, key)
        ]
        assert called == []
        status = (await session.execute(text(
            "SELECT status FROM amoeba.agent_runs WHERE id = :id"
        ), {"id": result.run_id})).scalar_one()
        assert status == "failed"
        requests_after = (await session.execute(text(
            "SELECT count(*) FROM amoeba.approval_requests"
        ))).scalar_one()
        assert requests_after == requests_before
    finally:
        registry.unregister(key)


@pytest.mark.anyio
async def test_medium_tool_runs_directly_without_an_approval_request(session):
    key = "test.write_medium"
    called: list[Any] = []

    async def handler(_session, *, business_id, actor) -> dict:
        called.append(actor.user_id)
        return {"written": True}

    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    registry.register(ToolSpec(key, "A write", "Changes something.", "medium", empty, handler))
    try:
        await system_agents.ensure_system_agents(session, business_id=BUSINESS)
        await _grant(session, (key,), risk="medium")
        requests_before = (await session.execute(text(
            "SELECT count(*) FROM amoeba.approval_requests"
        ))).scalar_one()

        listed = {spec.key for spec in await direct.connector_tools(session, business_id=BUSINESS)}
        assert key in listed
        result = await _call(session, key)

        assert result.is_error is False
        assert result.output == {"written": True}
        assert called == [OWNER]
        requests_after = (await session.execute(text(
            "SELECT count(*) FROM amoeba.approval_requests"
        ))).scalar_one()
        assert requests_after == requests_before
    finally:
        registry.unregister(key)


@pytest.mark.anyio
async def test_existing_business_gets_new_connector_grants_but_keeps_switched_off_ones(session, monkeypatch):
    first, second = "test.grant_first", "test.grant_second"

    async def handler(_session, **_kwargs) -> dict:
        return {}

    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    registry.register(ToolSpec(first, "First", "First.", "medium", empty, handler))
    registry.register(ToolSpec(second, "Second", "Second.", "medium", empty, handler))
    try:
        monkeypatch.setitem(CONNECTOR_GRANTS, first, "medium")
        await system_agents.ensure_system_agents(session, business_id=BUSINESS)
        # A person switches the first off in the roster.
        await session.execute(text("""
            UPDATE amoeba.agent_tool_grants g SET enabled = false
            FROM amoeba.tools t
            WHERE g.tool_id = t.id AND t.tool_key = :key AND g.business_id = :bid
        """), {"key": first, "bid": BUSINESS})

        # A later release adds the second.
        monkeypatch.setitem(CONNECTOR_GRANTS, second, "medium")
        await system_agents.ensure_system_agents(session, business_id=BUSINESS)

        listed = {spec.key for spec in await direct.connector_tools(session, business_id=BUSINESS)}
        assert second in listed
        assert first not in listed
    finally:
        registry.unregister(first)
        registry.unregister(second)


@pytest.mark.anyio
async def test_permission_gated_tool_refused_for_member_without_it(session, seen):
    await _grant_probes(session)
    result = await _call(session, "test.gated", user=MEMBER)

    assert result.is_error is True
    assert result.output is None
    steps = await _steps(session, result.run_id)
    assert [(s["status"], s["error"]["code"]) for s in steps] == [("denied", "permission_denied")]
    assert seen == []

    allowed = await _call(session, "test.gated", user=OWNER)
    assert allowed.output == {"secret": "the role matrix"}


@pytest.mark.anyio
async def test_non_member_is_refused(session):
    await _grant_probes(session)
    with pytest.raises(ApplicationError) as refused:
        await _call(session, "test.whoami", user=OUTSIDER)
    assert refused.value.problem_type == "business-not-found"


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["suspended", "deactivated", "invited"])
async def test_inactive_profile_is_refused(session, status):
    """A request refuses a profile that is not active; the connector must too.

    The membership stays active here on purpose: it is the profile's own status
    that has to stop the call.
    """
    await _grant_probes(session)
    await session.execute(
        text("UPDATE amoeba.user_profiles SET status = :status WHERE id = :id"),
        {"status": status, "id": OWNER},
    )
    with pytest.raises(ApplicationError) as refused:
        await _call(session, "test.whoami")
    assert refused.value.problem_type == "business-not-found"


@pytest.mark.anyio
async def test_paused_agent_refused(session):
    await _grant_probes(session)
    await session.execute(text("""
        UPDATE amoeba.agents SET status = 'paused'
        WHERE business_id = :bid AND agent_key = :key
    """), {"bid": BUSINESS, "key": CONNECTOR_AGENT_KEY})
    with pytest.raises(AgentPaused):
        await _call(session, "test.whoami")


@pytest.mark.anyio
async def test_oversized_output_is_bounded(session):
    await _grant_probes(session)
    result = await _call(session, "test.big")

    assert result.is_error is False
    assert result.text.endswith("characters in full]")
    assert len(result.text) < 30000
    assert result.output is None
