"""The agents HTTP surface: roster, detail, grants, runs, and the AI budget.

Reads take membership; changing what an agent may do, or what the business
will spend, takes `agents.configure`. Money is always a string.
"""

from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.main import create_app

BUSINESS = UUID("10000000-0000-0000-0000-0000000000b1")
OTHER = UUID("10000000-0000-0000-0000-0000000000b2")
ADMIN = UUID("40000000-0000-0000-0000-0000000000b3")
MEMBER = UUID("40000000-0000-0000-0000-0000000000b4")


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
                "VALUES ('agents.configure','agents','high'), ('accounting.write','accounting','high') "
                "ON CONFLICT (permission_key) DO NOTHING"
            )
            for bid, name in ((BUSINESS, "Roster Co"), (OTHER, "Elsewhere Co")):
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
                "WHERE permission_key IN ('agents.configure', 'accounting.write')",
                (BUSINESS, admin_role),
            )
            for profile_id, role_id in ((ADMIN, admin_role), (MEMBER, member_role)):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                    "VALUES (%s,%s,'Person','active')",
                    (profile_id, profile_id),
                )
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
            # The admin is also a member of the other business, so tenant
            # isolation is tested against a caller who can legitimately reach it.
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (business_id, user_id, status) "
                "VALUES (%s,%s,'active')",
                (OTHER, ADMIN),
            )


class _Caller:
    profile_id = ADMIN


@pytest.fixture()
def client(clean_database) -> Iterator[TestClient]:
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


def _url(path: str, business: UUID = BUSINESS) -> str:
    return f"/v1/businesses/{business}{path}"


def test_the_roster_lists_the_system_agents_without_setup(client) -> None:
    response = client.get(_url("/agents"))

    assert response.status_code == 200, response.text
    agents = {a["agent_key"]: a for a in response.json()["data"]}
    # The built-ins always, plus whichever worker agents exist (one module each
    # in agent_runtime/workers), so adding a worker needs no edit here.
    from amoeba_api.services.agent_runtime import system_agents

    assert {"accounting", "gmail_classifier", "statement_reader", "ask_amoeba"} <= set(agents)
    assert set(agents) == {a.agent_key for a in system_agents.system_agents()}
    accounting = agents["accounting"]
    assert set(accounting) == {
        "agent_key", "name", "description", "status", "risk_ceiling", "model_name",
        "version_number", "runs_30d", "failed_30d", "cost_30d", "last_run_at",
    }
    assert accounting["model_name"] == "claude-opus-5"
    assert accounting["cost_30d"] == "0.000000"
    assert agents["gmail_classifier"]["model_name"] == "claude-haiku-4-5-20251001"


def test_the_detail_carries_version_grants_and_available_tools(client) -> None:
    response = client.get(_url("/agents/accounting"))

    assert response.status_code == 200, response.text
    detail = response.json()["data"]
    assert detail["active_version"]["version_number"] == 1
    assert detail["active_version"]["system_prompt"]
    assert detail["can_configure"] is True
    assert {g["tool_key"] for g in detail["grants"]} >= {"search.records", "accounting.propose"}
    grant = next(g for g in detail["grants"] if g["tool_key"] == "accounting.propose")
    assert set(grant) == {"tool_key", "name", "description", "risk_level", "max_risk_level", "enabled"}
    tools = {t["tool_key"]: t for t in detail["available_tools"]}
    assert tools["invoices.send"]["risk_level"] == "high"


def test_a_plain_member_can_read_but_not_configure(client) -> None:
    client.get(_url("/agents"))
    _Caller.profile_id = MEMBER

    assert client.get(_url("/agents/accounting")).json()["data"]["can_configure"] is False
    assert client.patch(_url("/agents/accounting"), json={"status": "paused"}).status_code == 403
    assert client.put(_url("/agents/accounting/grants"), json={"grants": []}).status_code == 403
    assert client.put(_url("/ai-budget"), json={"monthly_cap": "10.00"}).status_code == 403


def test_grants_are_replaced_declaratively(client) -> None:
    client.get(_url("/agents"))

    response = client.put(
        _url("/agents/accounting/grants"),
        json={"grants": [{"tool_key": "search.records", "max_risk_level": "low"}]},
    )

    assert response.status_code == 200, response.text
    enabled = {g["tool_key"] for g in response.json()["data"]["grants"] if g["enabled"]}
    assert enabled == {"search.records"}


def test_a_grant_that_cannot_cover_its_tool_is_refused(client) -> None:
    client.get(_url("/agents"))

    response = client.put(
        _url("/agents/accounting/grants"),
        json={"grants": [{"tool_key": "invoices.send", "max_risk_level": "low"}]},
    )

    assert response.status_code == 422
    assert response.json()["type"].endswith("/grant-below-tool-risk")


def test_an_unknown_tool_cannot_be_granted(client) -> None:
    client.get(_url("/agents"))

    response = client.put(
        _url("/agents/accounting/grants"),
        json={"grants": [{"tool_key": "ledger.anything", "max_risk_level": "low"}]},
    )

    assert response.status_code == 422


def test_an_agent_can_be_paused_and_its_ceiling_changed(client) -> None:
    client.get(_url("/agents"))

    response = client.patch(_url("/agents/accounting"), json={"status": "paused", "risk_ceiling": "low"})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "paused"
    assert response.json()["data"]["risk_ceiling"] == "low"
    assert client.patch(_url("/agents/accounting"), json={"status": "archived"}).status_code == 422


def test_the_budget_defaults_to_fifty_and_can_be_changed(client) -> None:
    budget = client.get(_url("/ai-budget")).json()["data"]
    assert budget["monthly_cap"] == "50.00"
    assert budget["spent_this_month"] == "0.000000"
    assert budget["currency"] == "USD"

    response = client.put(_url("/ai-budget"), json={"monthly_cap": "75.50"})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["monthly_cap"] == "75.50"
    assert client.get(_url("/ai-budget")).json()["data"]["monthly_cap"] == "75.50"
    assert client.put(_url("/ai-budget"), json={"monthly_cap": "-1"}).status_code == 422


def test_the_accounting_run_route_is_recorded_as_a_run(client) -> None:
    response = client.post(_url("/accounting/agent/run"), json={})

    assert response.status_code == 200, response.text
    runs = client.get(_url("/agents/accounting/runs")).json()["data"]["items"]
    assert [(r["status"], r["trigger_type"], r["cost_amount"]) for r in runs] == [
        ("completed", "manual", "0.000000")
    ]
    trace = client.get(_url(f"/agent-runs/{runs[0]['id']}")).json()["data"]
    assert [s["step_type"] for s in trace["steps"]] == ["propose"]


def test_a_paused_accounting_agent_does_not_run(client) -> None:
    client.get(_url("/agents"))
    client.patch(_url("/agents/accounting"), json={"status": "paused"})

    response = client.post(_url("/accounting/agent/run"), json={})

    assert response.status_code == 409
    assert response.json()["type"].endswith("/agent-paused")


def test_runs_are_listed_and_traced_but_not_across_businesses(client, clean_database) -> None:
    client.get(_url("/agents"))
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.agent_runs (business_id, agent_id, agent_version_id, status,
                                               trigger_type, cost_amount, token_usage)
                SELECT business_id, id, active_version_id, 'completed', 'manual', 0.0123,
                       '{"input_tokens": 10, "output_tokens": 2}'::jsonb
                FROM amoeba.agents WHERE business_id = %s AND agent_key = 'accounting'
                RETURNING id, agent_id
                """,
                (BUSINESS,),
            )
            run_id, _ = cursor.fetchone()
            cursor.execute(
                "INSERT INTO amoeba.agent_run_steps (business_id, agent_run_id, step_number, "
                "step_type, status) VALUES (%s,%s,1,'model_call','completed')",
                (BUSINESS, run_id),
            )

    runs = client.get(_url("/agents/accounting/runs?limit=10")).json()["data"]
    assert [r["id"] for r in runs["items"]] == [str(run_id)]
    assert runs["items"][0]["cost_amount"] == "0.012300"
    assert runs["items"][0]["token_usage"]["input_tokens"] == 10

    trace = client.get(_url(f"/agent-runs/{run_id}")).json()["data"]
    assert trace["agent_name"] == "Accounting agent"
    assert trace["version_number"] == 1
    assert [s["step_type"] for s in trace["steps"]] == ["model_call"]
    assert set(trace["steps"][0]) >= {"tool_key", "tool_name", "approval_request_id"}

    # The same caller, through the other business they belong to, sees nothing.
    assert client.get(_url(f"/agent-runs/{run_id}", OTHER)).status_code == 404
