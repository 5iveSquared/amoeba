"""The agent runtime: an agent is a user with a narrower badge.

What is under test is the boundary, not the model. The model here is a scripted
fake — no test touches the network — and every test asks one question: did the
runtime let the agent do only what its grants, its risk ceiling, the business's
budget and a person's approval allow, and did it write down what happened?

Everything runs as `amoeba_app` with the tenant set, the way a request does,
and asserts that it did — a test that quietly ran as the table owner would pass
with RLS switched off.
"""

from collections.abc import AsyncIterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import executor, recording, registry, runner, store
from amoeba_api.services.agent_runtime import system_agents
from amoeba_api.services.agent_runtime.registry import ToolSpec
from amoeba_api.services.agent_runtime.store import AgentPaused, BudgetExceeded

BUSINESS = UUID("10000000-0000-0000-0000-0000000000a1")
OTHER = UUID("10000000-0000-0000-0000-0000000000a2")
APPROVER = UUID("40000000-0000-0000-0000-0000000000a3")


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
    with connection:
        with connection.cursor() as cursor:
            for bid, name in ((BUSINESS, "Agent Co"), (OTHER, "Other Co")):
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                    "VALUES (%s,%s,%s,%s)",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
                )
            cursor.execute(
                "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, primary_email, status) "
                "VALUES (%s,%s,'Approver','approver@agent.test','active')",
                (APPROVER, APPROVER),
            )
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (business_id, user_id, status) "
                "VALUES (%s,%s,'active')",
                (BUSINESS, APPROVER),
            )


@pytest.fixture()
async def db(clean_database) -> AsyncIterator[AsyncSession]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    async with AsyncSession(engine) as session:
        await _as_tenant(session, BUSINESS)
        yield session
        await session.rollback()
    await engine.dispose()


async def _as_tenant(session: AsyncSession, business_id: UUID) -> None:
    await session.execute(
        text("SELECT set_config('app.business_id', :b, true)"), {"b": str(business_id)}
    )
    await session.execute(text("SET LOCAL ROLE amoeba_app"))
    # `SET LOCAL` outside a transaction is a silent no-op; prove it took.
    assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"


# ── A scripted model ──────────────────────────────────────────────────────────


def _usage(input_tokens: int = 1000, output_tokens: int = 100) -> SimpleNamespace:
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
    )


def tool_call(name: str, tool_input: dict, *, call_id: str = "toolu_1", usage=None) -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="tool_use",
        usage=usage or _usage(),
        content=[
            SimpleNamespace(type="text", text="Let me check."),
            SimpleNamespace(type="tool_use", id=call_id, name=name, input=tool_input),
        ],
    )


def final(text_out: str = "Done.", usage=None) -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="end_turn",
        usage=usage or _usage(),
        content=[SimpleNamespace(type="text", text=text_out)],
    )


class FakeClient:
    """Plays back scripted responses and remembers every request."""

    def __init__(self, *responses: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        # Snapshot the conversation: the runner keeps appending to the list.
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self._responses:
            raise AssertionError("the runner called the model more times than scripted")
        return self._responses.pop(0)


# ── Test tools ────────────────────────────────────────────────────────────────


@pytest.fixture()
def counter_tools() -> AsyncIterator[dict[str, int]]:
    """A low and a high tool whose only effect is counting their executions."""
    counts = {"low": 0, "high": 0}

    async def low(session, *, business_id, actor, note: str = "") -> dict:
        counts["low"] += 1
        return {"ok": True}

    async def high(session, *, business_id, actor, target: str) -> dict:
        assert actor.kind == "user", "a high tool must only ever run as a person"
        counts["high"] += 1
        return {"sent": target, "by": str(actor.user_id)}

    schema_low = {"type": "object", "properties": {"note": {"type": "string"}}, "additionalProperties": False}
    schema_high = {
        "type": "object",
        "properties": {"target": {"type": "string"}},
        "required": ["target"],
        "additionalProperties": False,
    }
    registry.register(ToolSpec("test.low", "Test low", "Counts.", "low", schema_low, low))
    registry.register(ToolSpec("test.high", "Test high", "Counts, riskily.", "high", schema_high, high))
    try:
        yield counts
    finally:
        registry.unregister("test.low")
        registry.unregister("test.high")


async def _agent(session: AsyncSession, key: str = "accounting") -> dict:
    await system_agents.ensure_system_agents(session, business_id=BUSINESS)
    agent = await store.load_agent(session, business_id=BUSINESS, agent_key=key)
    assert agent is not None
    return agent


async def _grant(session: AsyncSession, agent: dict, tool_key: str, max_risk: str) -> None:
    await session.execute(text("""
        INSERT INTO amoeba.agent_tool_grants (business_id, agent_id, tool_id, max_risk_level)
        SELECT :bid, :agent_id, id, :risk FROM amoeba.tools
        WHERE business_id = :bid AND tool_key = :key
        ON CONFLICT (business_id, agent_id, tool_id)
        DO UPDATE SET max_risk_level = EXCLUDED.max_risk_level, enabled = true
    """), {"bid": BUSINESS, "agent_id": agent["id"], "risk": max_risk, "key": tool_key})


async def _set_ceiling(session: AsyncSession, agent: dict, ceiling: str) -> None:
    await session.execute(
        text("UPDATE amoeba.agents SET risk_ceiling = :c WHERE business_id = :bid AND id = :id"),
        {"c": ceiling, "bid": BUSINESS, "id": agent["id"]},
    )


async def _steps(session: AsyncSession, run_id: UUID) -> list[dict]:
    rows = (await session.execute(text("""
        SELECT s.step_number, s.step_type, s.status, s.output, s.error, t.tool_key
        FROM amoeba.agent_run_steps s LEFT JOIN amoeba.tools t ON t.id = s.tool_id
        WHERE s.business_id = :bid AND s.agent_run_id = :run_id ORDER BY s.step_number
    """), {"bid": BUSINESS, "run_id": run_id})).mappings().all()
    return [dict(row) for row in rows]


async def _run(session, client, key: str = "accounting") -> dict:
    return await runner.run_agent(
        session,
        business_id=BUSINESS,
        agent_key=key,
        trigger_type="manual",
        input={"question": "What needs attention?"},
        acting_user_id=APPROVER,
        client=client,
    )


# ── System agents ─────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_system_agents_are_created_once_with_versions_and_default_grants(db) -> None:
    await system_agents.ensure_system_agents(db, business_id=BUSINESS)
    await system_agents.ensure_system_agents(db, business_id=BUSINESS)

    rows = (await db.execute(text("""
        SELECT a.agent_key, count(v.id) AS versions, a.active_version_id IS NOT NULL AS has_active
        FROM amoeba.agents a JOIN amoeba.agent_versions v ON v.agent_id = a.id
        GROUP BY a.agent_key, a.active_version_id
    """))).mappings().all()
    versions = {r["agent_key"]: r["versions"] for r in rows}
    assert {"accounting", "gmail_classifier", "statement_reader", "ask_amoeba"} <= set(versions)
    assert versions == {a.agent_key: 1 for a in system_agents.system_agents()}
    assert all(r["has_active"] for r in rows)

    agent = await store.load_agent(db, business_id=BUSINESS, agent_key="accounting")
    grants = await store.enabled_grants(db, business_id=BUSINESS, agent_id=agent["id"])
    assert "accounting.propose" in grants
    # Nothing that leaves the system is granted by default.
    assert "invoices.send" not in grants


@pytest.mark.anyio
async def test_a_changed_prompt_in_code_becomes_a_new_version(db, monkeypatch) -> None:
    await system_agents.ensure_system_agents(db, business_id=BUSINESS)
    monkeypatch.setattr(system_agents, "ACCOUNTING_SYSTEM_PROMPT", "A different prompt.")

    await system_agents.ensure_system_agents(db, business_id=BUSINESS)

    agent = await store.load_agent(db, business_id=BUSINESS, agent_key="accounting")
    assert agent["version_number"] == 2
    assert agent["system_prompt"] == "A different prompt."


@pytest.mark.anyio
async def test_a_revoked_default_grant_is_not_put_back(db) -> None:
    agent = await _agent(db)
    await db.execute(text("""
        UPDATE amoeba.agent_tool_grants SET enabled = false
        WHERE business_id = :bid AND agent_id = :agent_id
    """), {"bid": BUSINESS, "agent_id": agent["id"]})

    await system_agents.ensure_system_agents(db, business_id=BUSINESS)

    assert await store.enabled_grants(db, business_id=BUSINESS, agent_id=agent["id"]) == {}


# ── The loop ──────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_granted_low_tool_runs_and_every_step_is_recorded(db) -> None:
    client = FakeClient(tool_call("search_records", {"query": "acme"}), final("Nothing found."))

    result = await _run(db, client)

    assert result["status"] == "completed"
    assert result["output"]["text"] == "Nothing found."
    # 2 calls x (1000 in @ $5/M + 100 out @ $25/M) = $0.015, exact.
    assert result["cost_amount"] == Decimal("0.015000")
    steps = await _steps(db, result["run_id"])
    assert [(s["step_type"], s["status"], s["tool_key"]) for s in steps] == [
        ("model_call", "completed", None),
        ("tool_call", "completed", "search.records"),
        ("model_call", "completed", None),
    ]
    run = (await db.execute(text(
        "SELECT cost_amount, token_usage FROM amoeba.agent_runs WHERE id = :id"
    ), {"id": result["run_id"]})).mappings().one()
    assert run["cost_amount"] == Decimal("0.015000")
    assert store.from_json(run["token_usage"])["input_tokens"] == 2000


@pytest.mark.anyio
async def test_the_request_uses_adaptive_thinking_and_keeps_tool_output_out_of_the_system_prompt(db) -> None:
    client = FakeClient(tool_call("search_records", {"query": "acme"}), final())

    await _run(db, client)

    first, second = client.calls
    assert first["model"] == "claude-opus-5"
    assert first["thinking"] == {"type": "adaptive"}
    assert "budget_tokens" not in str(first)
    assert first["system"] == system_agents.ACCOUNTING_SYSTEM_PROMPT
    assert second["system"] == first["system"]
    # The tool output came back as a tool_result block in a user turn.
    last = second["messages"][-1]
    assert last["role"] == "user"
    assert last["content"][0]["type"] == "tool_result"
    assert last["content"][0]["tool_use_id"] == "toolu_1"
    # Only granted tools are offered, by their API-safe names.
    offered = {tool["name"] for tool in first["tools"]}
    assert "search_records" in offered
    assert "invoices_send" not in offered


@pytest.mark.anyio
async def test_a_tool_without_a_grant_is_refused_and_never_executed(db, counter_tools) -> None:
    client = FakeClient(tool_call("test_low", {}), final())

    result = await _run(db, client)

    assert counter_tools["low"] == 0
    denied = [s for s in await _steps(db, result["run_id"]) if s["step_type"] == "tool_call"]
    assert denied[0]["status"] == "denied"
    assert store.from_json(denied[0]["error"])["code"] == "not_granted"
    tool_result = client.calls[1]["messages"][-1]["content"][0]
    assert tool_result["is_error"] is True


@pytest.mark.anyio
async def test_a_tool_above_the_agents_ceiling_is_refused_even_with_a_grant(db, counter_tools) -> None:
    agent = await _agent(db)
    await _grant(db, agent, "test.high", "high")  # ceiling stays `medium`
    client = FakeClient(tool_call("test_high", {"target": "x"}), final())

    result = await _run(db, client)

    steps = [s for s in await _steps(db, result["run_id"]) if s["step_type"] == "tool_call"]
    assert steps[0]["status"] == "denied"
    assert store.from_json(steps[0]["error"])["code"] == "above_risk_ceiling"
    assert (await db.execute(text("SELECT count(*) FROM amoeba.approval_requests"))).scalar_one() == 0


@pytest.mark.anyio
async def test_invalid_tool_input_is_refused_before_the_handler(db, counter_tools) -> None:
    agent = await _agent(db)
    await _grant(db, agent, "test.low", "low")
    client = FakeClient(tool_call("test_low", {"surprise": 1}), final())

    result = await _run(db, client)

    assert counter_tools["low"] == 0
    steps = [s for s in await _steps(db, result["run_id"]) if s["step_type"] == "tool_call"]
    assert store.from_json(steps[0]["error"])["code"] == "invalid_input"


async def _request_high(db, counter_tools) -> tuple[dict, dict, UUID]:
    agent = await _agent(db)
    await _set_ceiling(db, agent, "high")
    await _grant(db, agent, "test.high", "high")
    client = FakeClient(tool_call("test_high", {"target": "customer@x.test"}), final("Waiting on approval."))
    result = await _run(db, client)
    approval_id = (await db.execute(text(
        "SELECT id FROM amoeba.approval_requests WHERE business_id = :bid"
    ), {"bid": BUSINESS})).scalar_one()
    return agent, result, approval_id


async def _approve(db, approval_id: UUID) -> None:
    await db.execute(text(
        "UPDATE amoeba.approval_requests SET status = 'approved' WHERE id = :id"
    ), {"id": approval_id})


@pytest.mark.anyio
async def test_a_high_risk_call_becomes_an_approval_request_not_an_action(db, counter_tools) -> None:
    agent, result, approval_id = await _request_high(db, counter_tools)

    assert counter_tools["high"] == 0
    assert result["status"] == "awaiting_approval"
    request = (await db.execute(text("""
        SELECT status, risk_level, action_key, requested_by_agent_id, request_payload
        FROM amoeba.approval_requests WHERE id = :id
    """), {"id": approval_id})).mappings().one()
    payload = store.from_json(request["request_payload"])
    assert request["status"] == "pending"
    assert request["risk_level"] == "high"
    assert request["action_key"] == "test.high"
    assert request["requested_by_agent_id"] == agent["id"]
    assert payload["tool_key"] == "test.high"
    assert payload["input"] == {"target": "customer@x.test"}
    assert payload["agent_run_id"] == str(result["run_id"])
    assert {"agent_run_step_id", "summary"} <= set(payload)
    tool_step = [s for s in await _steps(db, result["run_id"]) if s["step_type"] == "tool_call"][0]
    assert tool_step["status"] == "awaiting_approval"
    assert str(tool_step["output"]) and payload["agent_run_step_id"]


@pytest.fixture()
def previewed_tool() -> AsyncIterator[None]:
    """A high tool whose preview checks the input against "records"."""

    async def high(session, *, business_id, actor, target: str) -> dict:
        return {"sent": target}

    async def preview(session, *, business_id, target: str) -> dict:
        if target == "nobody":
            raise ApplicationError(
                status_code=404, problem_type="no-such-target", title="Not found",
                detail="There is no such target.",
            )
        return {"recipient": f"{target}@records.test"}

    schema = {
        "type": "object",
        "properties": {"target": {"type": "string"}},
        "required": ["target"],
        "additionalProperties": False,
    }
    registry.register(ToolSpec("test.previewed", "Test previewed", "Checks first.", "high", schema, high, preview=preview))
    try:
        yield
    finally:
        registry.unregister("test.previewed")


@pytest.mark.anyio
async def test_a_preview_is_stored_on_the_request_for_the_approver(db, previewed_tool) -> None:
    agent = await _agent(db)
    await _set_ceiling(db, agent, "high")
    await _grant(db, agent, "test.previewed", "high")

    result = await _run(db, FakeClient(tool_call("test_previewed", {"target": "acme"}), final()))

    payload = store.from_json((await db.execute(text("""
        SELECT request_payload FROM amoeba.approval_requests WHERE id = :id
    """), {"id": result["output"]["pending_approvals"][0]})).scalar_one())
    assert payload["preview"] == {"recipient": "acme@records.test"}


@pytest.mark.anyio
async def test_a_request_its_preview_refuses_never_reaches_a_person(db, previewed_tool) -> None:
    agent = await _agent(db)
    await _set_ceiling(db, agent, "high")
    await _grant(db, agent, "test.previewed", "high")
    client = FakeClient(tool_call("test_previewed", {"target": "nobody"}), final())

    result = await _run(db, client)

    assert (await db.execute(text("SELECT count(*) FROM amoeba.approval_requests"))).scalar_one() == 0
    tool_result = client.calls[1]["messages"][-1]["content"][0]
    assert tool_result["is_error"] is True
    assert "no such target" in tool_result["content"]
    step = [s for s in await _steps(db, result["run_id"]) if s["step_type"] == "tool_call"][0]
    assert step["status"] == "failed"


@pytest.mark.anyio
async def test_the_model_is_told_the_action_is_pending(db, counter_tools) -> None:
    agent = await _agent(db)
    await _set_ceiling(db, agent, "high")
    await _grant(db, agent, "test.high", "high")
    client = FakeClient(tool_call("test_high", {"target": "x"}), final())

    await _run(db, client)

    tool_result = client.calls[1]["messages"][-1]["content"][0]
    assert "is_error" not in tool_result
    assert "pending_approval" in tool_result["content"]


@pytest.mark.anyio
async def test_an_approved_request_executes_once_as_the_approver(db, counter_tools) -> None:
    _, result, approval_id = await _request_high(db, counter_tools)
    await _approve(db, approval_id)

    outcome = await executor.execute_approved(
        db, business_id=BUSINESS, approval_request_id=approval_id, decided_by_user_id=APPROVER
    )

    assert counter_tools["high"] == 1
    assert outcome == {"sent": "customer@x.test", "by": str(APPROVER)}
    run_status = (await db.execute(text(
        "SELECT status FROM amoeba.agent_runs WHERE id = :id"
    ), {"id": result["run_id"]})).scalar_one()
    assert run_status == "completed"
    audit = (await db.execute(text("""
        SELECT actor_user_id, action_key FROM amoeba.audit_events
        WHERE business_id = :bid AND resource_id = :id
    """), {"bid": BUSINESS, "id": approval_id})).mappings().one()
    assert audit["actor_user_id"] == APPROVER
    assert audit["action_key"] == "agent.tool_executed"

    with pytest.raises(ApplicationError) as second:
        await executor.execute_approved(
            db, business_id=BUSINESS, approval_request_id=approval_id, decided_by_user_id=APPROVER
        )
    assert second.value.problem_type == "approval-already-executed"
    assert counter_tools["high"] == 1


@pytest.mark.anyio
async def test_a_pending_request_is_not_executed(db, counter_tools) -> None:
    _, _, approval_id = await _request_high(db, counter_tools)

    with pytest.raises(ApplicationError) as refused:
        await executor.execute_approved(
            db, business_id=BUSINESS, approval_request_id=approval_id, decided_by_user_id=APPROVER
        )
    assert refused.value.problem_type == "approval-not-approved"
    assert counter_tools["high"] == 0


@pytest.mark.anyio
async def test_a_grant_revoked_after_the_request_blocks_execution(db, counter_tools) -> None:
    agent, _, approval_id = await _request_high(db, counter_tools)
    await db.execute(text("""
        UPDATE amoeba.agent_tool_grants SET enabled = false
        WHERE business_id = :bid AND agent_id = :agent_id
    """), {"bid": BUSINESS, "agent_id": agent["id"]})
    await _approve(db, approval_id)

    with pytest.raises(ApplicationError) as refused:
        await executor.execute_approved(
            db, business_id=BUSINESS, approval_request_id=approval_id, decided_by_user_id=APPROVER
        )
    assert refused.value.problem_type == "agent-grant-revoked"
    assert counter_tools["high"] == 0


@pytest.mark.anyio
async def test_a_paused_agent_cannot_have_its_request_executed(db, counter_tools) -> None:
    agent, _, approval_id = await _request_high(db, counter_tools)
    await db.execute(text("UPDATE amoeba.agents SET status = 'paused' WHERE id = :id"), {"id": agent["id"]})
    await _approve(db, approval_id)

    with pytest.raises(ApplicationError) as refused:
        await executor.execute_approved(
            db, business_id=BUSINESS, approval_request_id=approval_id, decided_by_user_id=APPROVER
        )
    assert refused.value.problem_type == "agent-not-active"
    assert counter_tools["high"] == 0


@pytest.mark.anyio
async def test_a_rejection_closes_the_step_and_settles_the_run(db, counter_tools) -> None:
    _, result, approval_id = await _request_high(db, counter_tools)

    await executor.record_rejection(
        db, business_id=BUSINESS, approval_request_id=approval_id,
        decided_by_user_id=APPROVER, reason="Wrong customer.",
    )
    # Twice is harmless.
    await executor.record_rejection(
        db, business_id=BUSINESS, approval_request_id=approval_id,
        decided_by_user_id=APPROVER, reason="Wrong customer.",
    )

    step = [s for s in await _steps(db, result["run_id"]) if s["step_type"] == "tool_call"][0]
    assert step["status"] == "rejected"
    assert store.from_json(step["error"])["reason"] == "Wrong customer."
    assert counter_tools["high"] == 0
    run_status = (await db.execute(text(
        "SELECT status FROM amoeba.agent_runs WHERE id = :id"
    ), {"id": result["run_id"]})).scalar_one()
    assert run_status == "completed"
    audits = (await db.execute(text(
        "SELECT count(*) FROM amoeba.audit_events WHERE action_key = 'agent.tool_rejected'"
    ))).scalar_one()
    assert audits == 1

    with pytest.raises(ApplicationError) as refused:
        await _approve(db, approval_id)
        await executor.execute_approved(
            db, business_id=BUSINESS, approval_request_id=approval_id, decided_by_user_id=APPROVER
        )
    assert refused.value.problem_type == "approval-already-executed"


@pytest.mark.anyio
async def test_rejecting_a_request_with_no_agent_step_is_a_no_op(db) -> None:
    await executor.record_rejection(
        db, business_id=BUSINESS, approval_request_id=UUID(int=0),
        decided_by_user_id=APPROVER, reason=None,
    )


# ── Budget ────────────────────────────────────────────────────────────────────


async def _cap(db, amount: str) -> None:
    await db.execute(text(
        "INSERT INTO amoeba.ai_budgets (business_id, monthly_cap) VALUES (:bid, :cap)"
    ), {"bid": BUSINESS, "cap": Decimal(amount)})


@pytest.mark.anyio
async def test_the_run_stops_when_the_monthly_budget_is_spent(db) -> None:
    # One call costs $0.0075; a cap of $0.005 is exceeded after the first.
    await _cap(db, "0.005")
    client = FakeClient(tool_call("search_records", {"query": "acme"}), final())

    result = await _run(db, client)

    assert result["status"] == "budget_exceeded"
    assert len(client.calls) == 1
    status = await store.budget_status(db, business_id=BUSINESS)
    assert status["exceeded"] is True


@pytest.mark.anyio
async def test_an_already_spent_budget_makes_no_model_call(db) -> None:
    await _cap(db, "0")
    client = FakeClient()

    result = await _run(db, client)

    assert result["status"] == "budget_exceeded"
    assert client.calls == []
    assert result["cost_amount"] == Decimal("0")


@pytest.mark.anyio
async def test_the_default_cap_is_fifty_dollars(db) -> None:
    assert await store.monthly_cap(db, business_id=BUSINESS) == Decimal("50.00")


def test_cost_is_exact_decimal_arithmetic() -> None:
    usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000,
             "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 1_000_000}
    # Opus 5: 5 + 25 + 0.5 (read) + 6.25 (write).
    assert store.cost_of("claude-opus-5", usage) == Decimal("36.750000")
    assert store.cost_of("claude-haiku-4-5-20251001", {"input_tokens": 1000}) == Decimal("0.001000")


# ── Paused agents ─────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_paused_agent_does_not_run(db) -> None:
    agent = await _agent(db)
    await db.execute(text("UPDATE amoeba.agents SET status = 'paused' WHERE id = :id"), {"id": agent["id"]})
    client = FakeClient()

    with pytest.raises(AgentPaused):
        await _run(db, client)
    assert client.calls == []


# ── Tenant isolation ──────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_another_business_cannot_see_a_run(db) -> None:
    from amoeba_api.services.agent_runtime import admin

    result = await _run(db, FakeClient(final()))
    assert (await admin.run_detail(db, business_id=BUSINESS, run_id=result["run_id"], viewer_user_id=APPROVER))["status"] == "completed"

    await _as_tenant(db, OTHER)
    # Asking for it by id, even naming the right business, finds nothing: RLS
    # hides every row of the other tenant.
    with pytest.raises(ApplicationError) as missing:
        await admin.run_detail(db, business_id=BUSINESS, run_id=result["run_id"], viewer_user_id=APPROVER)
    assert missing.value.status_code == 404
    visible = (await db.execute(text("SELECT count(*) FROM amoeba.agent_runs"))).scalar_one()
    assert visible == 0


@pytest.mark.anyio
async def test_a_run_made_for_someone_is_only_theirs_to_open(db) -> None:
    from amoeba_api.services.agent_runtime import admin

    # The run was made on APPROVER's behalf, so its question and tool results
    # are theirs. Anyone else in the same business sees the same 404 as a run
    # that does not exist.
    result = await _run(db, FakeClient(final()))
    with pytest.raises(ApplicationError) as hidden:
        await admin.run_detail(db, business_id=BUSINESS, run_id=result["run_id"], viewer_user_id=uuid4())
    assert hidden.value.status_code == 404


# ── Recording single-call agents ──────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_recorded_run_captures_usage_reported_from_deep_inside(db) -> None:
    async with recording.recorded_run(
        db, business_id=BUSINESS, agent_key="gmail_classifier", trigger_type="test", input={"n": 1}
    ) as run:
        recording.note_usage("claude-haiku-4-5-20251001", _usage(1000, 100))
        run.step("classify", {"gmail_message_id": "m1"}, {"classification": "bill"})

    row = (await db.execute(text("""
        SELECT r.status, r.cost_amount, v.model_name,
               (SELECT count(*) FROM amoeba.agent_run_steps s WHERE s.agent_run_id = r.id) AS steps
        FROM amoeba.agent_runs r JOIN amoeba.agent_versions v ON v.id = r.agent_version_id
        WHERE r.id = :id
    """), {"id": run.run_id})).mappings().one()
    assert row["status"] == "completed"
    # Haiku 4.5: 1000 in @ $1/M + 100 out @ $5/M.
    assert row["cost_amount"] == Decimal("0.001500")
    assert row["model_name"] == "claude-haiku-4-5-20251001"
    assert row["steps"] == 1


@pytest.mark.anyio
async def test_outside_a_recorded_run_usage_reporting_is_a_no_op() -> None:
    recording.note_usage("claude-opus-5", _usage())
    assert recording.current_run() is None


@pytest.mark.anyio
async def test_a_recorded_agent_over_budget_refuses_before_the_work(db) -> None:
    await _cap(db, "0")
    ran = False

    with pytest.raises(BudgetExceeded):
        async with recording.recorded_run(
            db, business_id=BUSINESS, agent_key="statement_reader", trigger_type="test", input={}
        ):
            ran = True

    assert ran is False
    status = (await db.execute(text("SELECT status FROM amoeba.agent_runs"))).scalar_one()
    assert status == "budget_exceeded"


@pytest.mark.anyio
async def test_the_statement_reader_is_recorded_with_its_cost(db) -> None:
    from amoeba_api.services import statement_pdf
    from amoeba_api.services.statement_pdf import _ExtractedStatementPayload

    payload = _ExtractedStatementPayload(
        rows=[], opening_balance=None, closing_balance=None,
        period_start=None, period_end=None, account_hint=None,
    )

    class _Messages:
        async def parse(self, **kwargs):
            return SimpleNamespace(
                parsed_output=payload, stop_reason="end_turn",
                model="claude-opus-5", usage=_usage(10_000, 1_000),
            )

    async with recording.recorded_run(
        db, business_id=BUSINESS, agent_key="statement_reader", trigger_type="test", input={}
    ) as run:
        await statement_pdf.extract_statement(b"%PDF-1.4 x", client=SimpleNamespace(messages=_Messages()))

    # 10k in @ $5/M + 1k out @ $25/M.
    assert run.cost == Decimal("0.075000")
