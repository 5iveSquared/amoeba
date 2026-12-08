"""Ask Amoeba: questions answered by an agent acting as the person asking.

What is under test is the boundary, not the model — the model is a scripted
fake and no test touches the network:

* tools run as the asker, with the asker's access, under `amoeba_app` with the
  tenant set; a tool needing a permission the asker lacks is refused before its
  handler runs, so Ask can never return what a direct request would refuse;
* citations come only from what tools returned, never from ids the model names;
* a conversation is readable and continuable only by the person who started
  it, and only in the business it belongs to;
* the AI budget, the pause switch and the question cap all refuse cleanly.
"""

import json
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.main import create_app
from amoeba_api.services import ask as ask_service
from amoeba_api.services.agent_runtime import registry, runner, store, system_agents
from amoeba_api.services.agent_runtime.registry import ToolSpec

BUSINESS = UUID("10000000-0000-0000-0000-0000000000c1")
OTHER = UUID("10000000-0000-0000-0000-0000000000c2")
ADMIN = UUID("40000000-0000-0000-0000-0000000000c3")
MEMBER = UUID("40000000-0000-0000-0000-0000000000c4")
OUTSIDER = UUID("40000000-0000-0000-0000-0000000000c5")
VENDOR = UUID("50000000-0000-0000-0000-0000000000c1")
OTHER_VENDOR = UUID("50000000-0000-0000-0000-0000000000c2")
BILL = UUID("60000000-0000-0000-0000-0000000000c1")

#: A real permission a plain member does not hold: the one that gates the role
#: matrix. The test tool below requires it, so "can Ask read what the member
#: cannot" has a direct request to compare against.
GATED_PERMISSION = "memberships.manage"


def _principal(profile_id: UUID) -> Principal:
    return Principal(profile_id=profile_id, auth_user_id=profile_id, email=None, display_name="Test")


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
            cursor.execute(
                "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                "VALUES ('agents.configure','agents','high'), (%s,'memberships','high') "
                "ON CONFLICT (permission_key) DO NOTHING",
                (GATED_PERMISSION,),
            )
            for bid, name in ((BUSINESS, "Asking Co"), (OTHER, "Elsewhere Co")):
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                    "VALUES (%s,%s,%s,%s)",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
                )
            admin_role, member_role = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high'), (%s,%s,'viewer','Viewer','low')",
                (admin_role, BUSINESS, member_role, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                "SELECT %s, %s, id FROM amoeba.permissions "
                "WHERE permission_key IN ('agents.configure', %s)",
                (BUSINESS, admin_role, GATED_PERMISSION),
            )
            for profile_id in (ADMIN, MEMBER, OUTSIDER):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                    "VALUES (%s,%s,'Person','active')",
                    (profile_id, profile_id),
                )
            for profile_id, role_id in ((ADMIN, admin_role), (MEMBER, member_role)):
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
            # The admin also belongs to the other business, so isolation is
            # tested against a caller who can legitimately reach it.
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (business_id, user_id, status) "
                "VALUES (%s,%s,'active')",
                (OTHER, ADMIN),
            )
            cursor.execute(
                "INSERT INTO amoeba.parties (id, business_id, party_type, display_name, status) "
                "VALUES (%s,%s,'organization','Acme Software Ltd','active'), "
                "       (%s,%s,'organization','Hidden Vendor Inc','active')",
                (VENDOR, BUSINESS, OTHER_VENDOR, OTHER),
            )
            cursor.execute(
                "INSERT INTO amoeba.vendor_bills (id, business_id, vendor_id, bill_number, status, "
                "bill_date, due_date, currency, subtotal, total, amount_due) VALUES "
                "(%s,%s,%s,'BILL-0001','draft','2026-07-15','2026-08-15','USD',120.10,120.10,120.10), "
                "(gen_random_uuid(),%s,%s,'BILL-0002','draft','2026-08-02','2026-09-02','USD',0.20,0.20,0.20), "
                "(gen_random_uuid(),%s,%s,'BILL-0003','draft','2026-10-02','2026-11-02','USD',99,99,99)",
                (BILL, BUSINESS, VENDOR, BUSINESS, VENDOR, BUSINESS, VENDOR),
            )


# ── A scripted model ──────────────────────────────────────────────────────────


def _usage() -> SimpleNamespace:
    return SimpleNamespace(
        input_tokens=1000, output_tokens=100, cache_creation_input_tokens=0, cache_read_input_tokens=0
    )


def tool_call(name: str, tool_input: dict, *, call_id: str = "toolu_1") -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="tool_use",
        usage=_usage(),
        content=[
            SimpleNamespace(type="text", text="Let me look."),
            SimpleNamespace(type="tool_use", id=call_id, name=name, input=tool_input),
        ],
    )


def final(text_out: str) -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="end_turn",
        usage=_usage(),
        content=[SimpleNamespace(type="text", text=text_out)],
    )


class FakeClient:
    def __init__(self, *responses: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)
        self.messages = self

    def script(self, *responses: Any) -> None:
        self._responses.extend(responses)

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self._responses:
            raise AssertionError("the runner called the model more times than scripted")
        return self._responses.pop(0)


# ── Fixtures ──────────────────────────────────────────────────────────────────


class _Caller:
    profile_id = ADMIN


def _stub_client(fake: Any):
    """`runner._default_client` is async and takes the session.

    It resolves the Anthropic key through `deployment_settings`, which a
    self-hoster may have entered on the Setup screen rather than given to the
    environment, so it needs something to query with.
    """

    async def make(_session: Any) -> Any:
        return fake

    return make


@pytest.fixture()
def model(monkeypatch) -> FakeClient:
    fake = FakeClient()
    monkeypatch.setattr(runner, "_default_client", _stub_client(fake))
    return fake


@pytest.fixture()
def client(clean_database, model) -> Iterator[TestClient]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused"))
    app.dependency_overrides[get_principal] = lambda: _principal(_Caller.profile_id)

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    _Caller.profile_id = ADMIN
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        import asyncio

        asyncio.run(engine.dispose())


@pytest.fixture()
def probe_tools() -> Iterator[list[dict[str, Any]]]:
    """Two low tools that record who they ran as, one of them permission-gated.

    Registered before the first request, so `ensure_system_agents` gives them
    `tools` rows; granted to Ask Amoeba by `_grant_probes`.
    """
    seen: list[dict[str, Any]] = []

    async def whoami(session, *, business_id, actor) -> dict:
        row = (await session.execute(text(
            "SELECT current_user AS role, current_setting('app.business_id', true) AS bid"
        ))).mappings().one()
        seen.append({
            "tool": "whoami",
            "kind": actor.kind,
            "user_id": actor.user_id,
            "membership_id": actor.access.membership_id if actor.access else None,
            "role": row["role"],
            "bid": row["bid"],
        })
        return {"you": str(actor.user_id)}

    async def gated(session, *, business_id, actor) -> dict:
        seen.append({"tool": "gated", "user_id": actor.user_id})
        return {"secret": "the role matrix"}

    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    registry.register(ToolSpec("test.whoami", "Who am I", "Reports the actor.", "low", empty, whoami))
    registry.register(ToolSpec(
        "test.gated", "Gated read", "Reads something permissioned.", "low", empty, gated,
        permission_key=GATED_PERMISSION,
    ))
    try:
        yield seen
    finally:
        registry.unregister("test.whoami")
        registry.unregister("test.gated")


def _grant_probes(clean_database) -> None:
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.agent_tool_grants (business_id, agent_id, tool_id, max_risk_level)
                SELECT a.business_id, a.id, t.id, 'low'
                FROM amoeba.agents a
                JOIN amoeba.tools t ON t.business_id = a.business_id
                WHERE a.business_id = %s AND a.agent_key = 'ask_amoeba'
                  AND t.tool_key IN ('test.whoami', 'test.gated')
                ON CONFLICT DO NOTHING
                """,
                (BUSINESS,),
            )


def _url(path: str, business: UUID = BUSINESS) -> str:
    return f"/v1/businesses/{business}{path}"


def _ask(client: TestClient, question: str, conversation_id: str | None = None, business: UUID = BUSINESS):
    body: dict[str, Any] = {"question": question}
    if conversation_id:
        body["conversation_id"] = conversation_id
    return client.post(_url("/ask", business), json=body)


def _steps(clean_database, run_id: str) -> list[dict[str, Any]]:
    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT s.step_type, s.status, s.error, t.tool_key FROM amoeba.agent_run_steps s "
            "LEFT JOIN amoeba.tools t ON t.id = s.tool_id "
            "WHERE s.agent_run_id = %s ORDER BY s.step_number",
            (run_id,),
        )
        columns = [c.name for c in cursor.description]
        rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    clean_database.commit()
    return rows


# ── Answering ─────────────────────────────────────────────────────────────────


def test_a_question_is_answered_and_cites_what_the_tools_returned(client, model) -> None:
    model.script(
        tool_call("search_records", {"query": "Acme"}),
        final("Your software vendor is Acme Software Ltd."),
    )

    response = _ask(client, "Who do we buy software from?")

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["answer"] == "Your software vendor is Acme Software Ltd."
    assert data["status"] == "completed"
    assert data["citations"] == [
        {"type": "party", "id": str(VENDOR), "label": "Acme Software Ltd", "view": "customers"}
    ]
    # Money as a string: two calls at 1000 in / 100 out on Opus 5.
    assert data["cost_amount"] == "0.015000"
    UUID(data["conversation_id"])
    UUID(data["run_id"])


def test_the_request_is_opus_5_with_adaptive_thinking_and_the_ask_prompt(client, model) -> None:
    model.script(final("I could not find that."))

    assert _ask(client, "Anything?").status_code == 200

    request = model.calls[0]
    assert request["model"] == "claude-opus-5"
    assert request["thinking"] == {"type": "adaptive"}
    assert "budget_tokens" not in request["thinking"]
    assert request["system"] == system_agents.ASK_AMOEBA_SYSTEM_PROMPT
    # The question is data in the user turn, never part of the system prompt.
    assert "Anything?" in request["messages"][-1]["content"]
    offered = {tool["name"] for tool in request["tools"]}
    assert {"search_records", "accounting_profit_and_loss", "bills_list", "bills_get",
            "invoices_list_open"} <= offered
    # Read tools only: nothing that drafts, posts or sends.
    assert not offered & {"accounting_propose", "invoices_send"}


def test_a_citation_can_never_be_an_id_the_model_made_up(client, model) -> None:
    """The model names another business's vendor and a fabricated id. Neither
    appeared in a tool result, so neither becomes a link."""
    invented = uuid4()
    model.script(final(f"See Hidden Vendor Inc ({OTHER_VENDOR}) and record {invented}."))

    data = _ask(client, "Tell me about Hidden Vendor").json()["data"]

    assert data["citations"] == []


def test_citations_only_include_returned_records_the_answer_names(client, model) -> None:
    model.script(
        tool_call("bills_list", {"vendor": "acme"}),
        final("BILL-0001 is the largest open bill."),
    )

    data = _ask(client, "Largest bill from Acme?").json()["data"]

    assert [(c["type"], c["id"], c["label"], c["view"]) for c in data["citations"]] == [
        ("bill", str(BILL), "BILL-0001", "bills")
    ]


def test_bill_totals_are_exact_and_filtered_by_date(client, model) -> None:
    model.script(
        tool_call("bills_list", {"vendor": "ACME", "date_from": "2026-07-01", "date_to": "2026-09-30"}),
        final("Two bills."),
    )

    run_id = _ask(client, "Acme bills in Q3?").json()["data"]["run_id"]

    tool_step = model.calls[1]["messages"][-1]["content"][0]
    assert tool_step["type"] == "tool_result" and "is_error" not in tool_step
    result = json.loads(tool_step["content"])
    assert result["count"] == 2
    assert result["complete"] is True
    # 120.10 + 0.20, in Decimal — as a float sum this is 120.30000000000001.
    assert result["totals_by_currency"] == {"USD": {"total": "120.300000", "amount_due": "120.300000"}}
    assert {b["bill_number"] for b in result["bills"]} == {"BILL-0001", "BILL-0002"}
    assert run_id


def test_the_profit_and_loss_tool_is_posted_only_and_cited_as_a_report(client, model) -> None:
    model.script(
        tool_call("accounting_profit_and_loss", {"date_from": "2026-07-01", "date_to": "2026-09-30"}),
        final("No expenses were posted for 2026-07-01 to 2026-09-30."),
    )

    data = _ask(client, "What did we spend in Q3?").json()["data"]

    result = json.loads(model.calls[1]["messages"][-1]["content"][0]["content"])
    assert result["date_from"] == "2026-07-01" and result["date_to"] == "2026-09-30"
    assert result["expenses"]["total"] == "0"
    assert data["citations"] == [{
        "type": "report",
        "id": "profit-loss:2026-07-01:2026-09-30",
        "label": "Profit and loss, 2026-07-01 to 2026-09-30",
        "view": "accounting",
    }]


def test_a_bill_detail_includes_why_it_is_held(client, model, clean_database) -> None:
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.accounting_review_items (business_id, source_type, source_id, "
                "reason_code, detail, status) VALUES (%s,'vendor_bill',%s,'no_tax_code','{}'::jsonb,'open')",
                (BUSINESS, BILL),
            )
    model.script(
        tool_call("bills_get", {"bill_id": str(BILL)}),
        final("BILL-0001 is held because a line has no tax code."),
    )

    data = _ask(client, "Why is BILL-0001 held?").json()["data"]

    result = json.loads(model.calls[1]["messages"][-1]["content"][0]["content"])
    assert result["bill"]["bill_number"] == "BILL-0001"
    assert [h["reason_code"] for h in result["open_review_items"]] == ["no_tax_code"]
    # Offered no actions: the viewer cannot write bills, and Ask never does.
    assert result["bill"]["can_post"] is False
    assert data["citations"][0]["id"] == str(BILL)


# ── Acting as the person asking ──────────────────────────────────────────────


def test_tools_run_as_the_person_asking_under_the_app_role(client, model, probe_tools, clean_database) -> None:
    client.get(_url("/agents"))
    _grant_probes(clean_database)
    _Caller.profile_id = MEMBER
    model.script(tool_call("test_whoami", {}), final("You are you."))

    assert _ask(client, "Who am I?").status_code == 200

    (seen,) = probe_tools
    assert seen["kind"] == "user"
    assert seen["user_id"] == MEMBER
    assert seen["membership_id"] is not None
    # RLS applies to what the tool reads: the app role, this tenant.
    assert seen["role"] == "amoeba_app"
    assert seen["bid"] == str(BUSINESS)


def test_a_member_cannot_get_through_ask_what_they_cannot_get_directly(
    client, model, probe_tools, clean_database
) -> None:
    client.get(_url("/agents"))
    _grant_probes(clean_database)
    _Caller.profile_id = MEMBER

    # Directly, the member is refused.
    assert client.get(_url("/roles")).status_code == 403

    model.script(tool_call("test_gated", {}), final("You do not have access to that."))
    data = _ask(client, "Show me the role matrix").json()["data"]

    # Through Ask, the handler never ran, and the model was told why.
    assert probe_tools == []
    refusal = model.calls[1]["messages"][-1]["content"][0]
    assert refusal["is_error"] is True
    assert GATED_PERMISSION in refusal["content"]
    assert "the role matrix" not in refusal["content"]
    steps = _steps(clean_database, data["run_id"])
    denied = [s for s in steps if s["step_type"] == "tool_call"]
    assert [(s["status"], s["error"]["code"], s["tool_key"]) for s in denied] == [
        ("denied", "permission_denied", "test.gated")
    ]


def test_a_person_holding_the_permission_gets_the_result(client, model, probe_tools, clean_database) -> None:
    client.get(_url("/agents"))
    _grant_probes(clean_database)
    _Caller.profile_id = ADMIN
    model.script(tool_call("test_gated", {}), final("Here it is."))

    assert _ask(client, "Show me the role matrix").status_code == 200

    assert probe_tools == [{"tool": "gated", "user_id": ADMIN}]


def test_someone_outside_the_business_cannot_ask(client, model) -> None:
    _Caller.profile_id = OUTSIDER

    response = _ask(client, "What did we spend?")

    assert response.status_code == 404
    assert model.calls == []


# ── Conversations ────────────────────────────────────────────────────────────


def test_a_follow_up_continues_the_conversation(client, model) -> None:
    model.script(final("Nothing is overdue."), final("Still nothing."))

    first = _ask(client, "Which invoices are overdue?").json()["data"]
    second = _ask(client, "And last month?", first["conversation_id"]).json()["data"]

    assert second["conversation_id"] == first["conversation_id"]
    replay = model.calls[1]["messages"]
    assert replay[0] == {"role": "user", "content": "Which invoices are overdue?"}
    assert replay[1] == {"role": "assistant", "content": "Nothing is overdue."}
    assert "And last month?" in replay[2]["content"]

    turns = client.get(_url(f"/ask/conversations/{first['conversation_id']}")).json()["data"]["turns"]
    assert [(t["question"], t["answer"]) for t in turns] == [
        ("Which invoices are overdue?", "Nothing is overdue."),
        ("And last month?", "Still nothing."),
    ]
    assert turns[0]["run_id"] == first["run_id"]
    assert turns[0]["cost_amount"] == "0.007500"


def test_another_person_cannot_read_or_continue_my_conversation(client, model) -> None:
    model.script(final("Private answer."))
    conversation = _ask(client, "My private question").json()["data"]["conversation_id"]

    _Caller.profile_id = MEMBER

    read = client.get(_url(f"/ask/conversations/{conversation}"))
    assert read.status_code == 404
    assert read.json()["type"].endswith("/conversation-not-found")
    assert _ask(client, "Continue theirs", conversation).status_code == 404
    assert len(model.calls) == 1


def test_another_person_cannot_open_my_run_trace(client, model) -> None:
    model.script(final("Private answer."))
    run_id = _ask(client, "My private question").json()["data"]["run_id"]
    assert client.get(_url(f"/agent-runs/{run_id}")).status_code == 200

    _Caller.profile_id = MEMBER

    trace = client.get(_url(f"/agent-runs/{run_id}"))
    assert trace.status_code == 404
    assert "My private question" not in trace.text


def test_a_conversation_is_not_visible_from_another_business(client, model) -> None:
    model.script(final("Answer."))
    conversation = _ask(client, "Question here").json()["data"]["conversation_id"]

    # The same person, through the other business they belong to.
    assert client.get(_url(f"/ask/conversations/{conversation}", OTHER)).status_code == 404
    assert _ask(client, "Continue", conversation, OTHER).status_code == 404


def test_an_unknown_conversation_is_not_found(client, model) -> None:
    assert client.get(_url(f"/ask/conversations/{uuid4()}")).status_code == 404
    assert _ask(client, "Hello", str(uuid4())).status_code == 404
    assert model.calls == []


# ── Refusals ─────────────────────────────────────────────────────────────────


def test_a_spent_budget_is_a_clear_402_and_no_model_call(client, model, clean_database) -> None:
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.ai_budgets (business_id, monthly_cap) VALUES (%s, 0)", (BUSINESS,)
            )

    response = _ask(client, "What did we spend?")

    assert response.status_code == 402
    assert response.json()["type"].endswith("/ai-budget-exceeded")
    assert model.calls == []


def test_a_budget_reached_mid_answer_keeps_the_run_and_refuses(client, model, clean_database) -> None:
    with clean_database:
        with clean_database.cursor() as cursor:
            # One Opus 5 call at 1000 in / 100 out costs 0.0075.
            cursor.execute(
                "INSERT INTO amoeba.ai_budgets (business_id, monthly_cap) VALUES (%s, 0.005)", (BUSINESS,)
            )
    model.script(tool_call("search_records", {"query": "Acme"}))

    response = _ask(client, "Who is Acme?")

    assert response.status_code == 402
    with clean_database.cursor() as cursor:
        cursor.execute("SELECT status FROM amoeba.agent_runs WHERE business_id = %s", (BUSINESS,))
        assert [row[0] for row in cursor.fetchall()] == ["budget_exceeded"]
    clean_database.commit()


def test_a_paused_ask_amoeba_is_a_409(client, model) -> None:
    client.get(_url("/agents"))
    assert client.patch(_url("/agents/ask_amoeba"), json={"status": "paused"}).status_code == 200

    response = _ask(client, "Anything?")

    assert response.status_code == 409
    assert response.json()["type"].endswith("/agent-paused")


def test_a_question_over_the_cap_or_blank_is_refused(client, model) -> None:
    assert _ask(client, "x" * (ask_service.MAX_QUESTION_LENGTH + 1)).status_code == 422
    assert _ask(client, "   ").status_code == 422
    assert client.post(_url("/ask"), json={"question": "hi", "extra": 1}).status_code == 422
    assert model.calls == []


def test_a_failed_model_call_answers_plainly_without_citations(client, model) -> None:
    class Broken(FakeClient):
        async def create(self, **kwargs: Any) -> Any:
            raise RuntimeError("network down")

    broken = Broken()
    runner_default = runner._default_client
    try:
        runner._default_client = _stub_client(broken)  # type: ignore[assignment]
        data = _ask(client, "Anything?").json()["data"]
    finally:
        runner._default_client = runner_default  # type: ignore[assignment]

    assert data["status"] == "failed"
    assert data["citations"] == []
    assert "couldn't answer" in data["answer"]


# ── The runtime change, for every other agent ────────────────────────────────


@pytest.fixture()
async def db(clean_database) -> AsyncIterator[AsyncSession]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    async with AsyncSession(engine) as session:
        await session.execute(text("SELECT set_config('app.business_id', :b, true)"), {"b": str(BUSINESS)})
        await session.execute(text("SET LOCAL ROLE amoeba_app"))
        assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"
        yield session
        await session.rollback()
    await engine.dispose()


@pytest.mark.anyio
async def test_other_agents_still_run_as_themselves(db, probe_tools) -> None:
    await system_agents.ensure_system_agents(db, business_id=BUSINESS)
    agent = await store.load_agent(db, business_id=BUSINESS, agent_key="accounting")
    await db.execute(text("""
        INSERT INTO amoeba.agent_tool_grants (business_id, agent_id, tool_id, max_risk_level)
        SELECT :bid, :agent_id, id, 'low' FROM amoeba.tools
        WHERE business_id = :bid AND tool_key IN ('test.whoami', 'test.gated')
    """), {"bid": BUSINESS, "agent_id": agent["id"]})
    fake = FakeClient(
        tool_call("test_whoami", {}, call_id="a"),
        tool_call("test_gated", {}, call_id="b"),
        final("Done."),
    )

    await runner.run_agent(
        db, business_id=BUSINESS, agent_key="accounting", trigger_type="test",
        input={}, acting_user_id=MEMBER, client=fake,
    )

    # Unchanged: an agent actor with no membership, whoever started the run —
    # and a low tool's permission key is not checked for an agent actor.
    assert probe_tools[0]["kind"] == "agent"
    assert probe_tools[0]["membership_id"] is None
    assert probe_tools[1] == {"tool": "gated", "user_id": None}


@pytest.mark.anyio
async def test_ask_amoeba_refuses_to_run_without_a_person(db) -> None:
    from amoeba_api.core.errors import ApplicationError

    with pytest.raises(ApplicationError) as refused:
        await runner.run_agent(
            db, business_id=BUSINESS, agent_key="ask_amoeba", trigger_type="test",
            input={"question": "?"}, acting_user_id=None, client=FakeClient(),
        )
    assert refused.value.status_code == 422


def test_citations_are_deduplicated_and_ignore_short_labels() -> None:
    outputs = [
        {"tool": "invoices.list_open", "output": {"invoices": [
            {"id": "i-1", "invoice_number": "INV-7"},
            {"id": "i-2", "invoice_number": "A1"},
        ]}},
        {"tool": "invoices.list_open", "output": {"invoices": [{"id": "i-1", "invoice_number": "INV-7"}]}},
    ]

    cited = ask_service.citations_from(outputs, "INV-7 is overdue; A1 is a word here.")

    assert cited == [{"type": "invoice", "id": "i-1", "label": "INV-7", "view": "invoices"}]
