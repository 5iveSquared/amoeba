"""The local MCP server: Amoeba's read tools, offered to Claude as one person.

The server is an adapter over `agent_runtime.direct`, so what is under test is
the adapter's own duties: each list and call is its own transaction under the
tenant context; a tool's failure comes back as an `isError` result rather than
a protocol error, and does not poison the next call; nothing above `low` is
listed; and the entry point refuses production and a missing identity before
it touches the database.
"""

import json
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from mcp import Client
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import establish_tenant_context
from amoeba_api.core.config import Environment, Settings
from amoeba_api.db.connection import Database
from amoeba_api.mcp import __main__ as entry
from amoeba_api.mcp.server import build_server, check_identity
from amoeba_api.services.agent_runtime import registry, system_agents
from amoeba_api.services.agent_runtime.registry import ToolSpec
from amoeba_api.services.agent_runtime.system_agents import CONNECTOR_AGENT_KEY

BUSINESS = UUID("15000000-0000-0000-0000-0000000000a1")
OWNER = UUID("45000000-0000-0000-0000-0000000000b1")
OUTSIDER = UUID("45000000-0000-0000-0000-0000000000b3")

BACKEND = Path(__file__).resolve().parents[2]


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
    """One business with an owner; an outsider who is not a member."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                "VALUES (%s,'Server Co LLC','Server Co','server-co')",
                (BUSINESS,),
            )
            owner_role = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high')",
                (owner_role, BUSINESS),
            )
            for profile_id in (OWNER, OUTSIDER):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                    "VALUES (%s,%s,'Person','active')",
                    (profile_id, profile_id),
                )
            membership_id = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                "VALUES (%s,%s,%s,'active')",
                (membership_id, BUSINESS, OWNER),
            )
            cursor.execute(
                "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                "VALUES (%s,%s,%s)",
                (BUSINESS, membership_id, owner_role),
            )


@pytest.fixture()
def big_probe() -> Iterator[None]:
    """A low tool whose output is too large to return whole. Registered before
    the first `ensure_system_agents`, so it gets a `tools` row."""

    async def big(session, *, business_id, actor) -> dict:
        return {"blob": "x" * 30000}

    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    registry.register(ToolSpec("test.big", "Big read", "Returns a lot.", "low", empty, big))
    try:
        yield
    finally:
        registry.unregister("test.big")


@pytest_asyncio.fixture()
async def db(clean_database, big_probe) -> AsyncIterator[Database]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    database = Database.from_engine(engine)
    try:
        async with database.session_factory() as session, session.begin():
            await establish_tenant_context(session, BUSINESS)
            await system_agents.ensure_system_agents(session, business_id=BUSINESS)
        yield database
    finally:
        await engine.dispose()


async def _execute(database: Database, sql: str, **params) -> None:
    async with database.session_factory() as session, session.begin():
        await session.execute(text(sql), {"bid": BUSINESS, "agent": CONNECTOR_AGENT_KEY, **params})


async def _grant(database: Database, keys: tuple[str, ...], *, risk: str = "low") -> None:
    await _execute(database, """
        INSERT INTO amoeba.agent_tool_grants (business_id, agent_id, tool_id, max_risk_level)
        SELECT a.business_id, a.id, t.id, :risk
        FROM amoeba.agents a
        JOIN amoeba.tools t ON t.business_id = a.business_id
        WHERE a.business_id = :bid AND a.agent_key = :agent AND t.tool_key = ANY(:keys)
        ON CONFLICT DO NOTHING
    """, keys=list(keys), risk=risk)


def _server(database: Database, *, profile_id: UUID = OWNER):
    return build_server(database, business_id=BUSINESS, profile_id=profile_id)


@pytest.mark.asyncio
async def test_list_tools_never_above_medium(db):
    await _execute(db, """
        UPDATE amoeba.agents SET risk_ceiling = 'high'
        WHERE business_id = :bid AND agent_key = :agent
    """)
    await _grant(db, ("invoices.send",), risk="high")

    async with Client(_server(db)) as c:
        tools = (await c.list_tools()).tools

    names = {t.name for t in tools}
    assert "briefing_get" in names and "invoices_send" not in names
    assert all(registry.by_model_name(n).risk in ("low", "medium") for n in names)
    # The hint follows the risk: a client may ask before anything that writes.
    for t in tools:
        assert t.annotations.read_only_hint is (registry.by_model_name(t.name).risk == "low")


@pytest.mark.asyncio
async def test_call_tool_returns_text_and_structured(db):
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", {})

    assert result.is_error is False
    assert json.loads(result.content[0].text) == result.structured_content


@pytest.mark.asyncio
async def test_call_tool_error_is_result_not_exception(db):
    async with Client(_server(db)) as c:
        result = await c.call_tool("ledger_general_ledger", {"account_id": "nope"})

    assert result.is_error is True
    assert "account_id" in result.content[0].text


@pytest.mark.asyncio
async def test_unknown_tool_is_error(db):
    async with Client(_server(db)) as c:
        result = await c.call_tool("no_such_tool", {})

    assert result.is_error is True
    assert "no tool named" in result.content[0].text.lower()


@pytest.mark.asyncio
async def test_failure_does_not_poison_next_call(db, clean_database):
    async with Client(_server(db)) as c:
        bad = await c.call_tool("ledger_general_ledger", {"account_id": "nope"})
        good = await c.call_tool("reconciliation_status", {})

    assert bad.is_error is True
    assert good.is_error is False
    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM amoeba.agent_runs "
            "WHERE business_id = %s AND trigger_type = 'mcp'",
            (BUSINESS,),
        )
        assert cursor.fetchone()[0] == 2


@pytest.mark.asyncio
async def test_paused_agent_is_error_result(db):
    await _execute(db, """
        UPDATE amoeba.agents SET status = 'paused'
        WHERE business_id = :bid AND agent_key = :agent
    """)
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", {})

    assert result.is_error is True
    assert "paused" in result.content[0].text.lower()


@pytest.mark.asyncio
async def test_unexpected_exception_is_generic_error(db, monkeypatch):
    from amoeba_api.mcp import server

    async def boom(*_args, **_kwargs):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(server.direct, "call_tool_as_person", boom)
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", {})

    assert result.is_error is True
    assert result.content[0].text == "Amoeba could not run this tool. Nothing was changed."


@pytest.mark.asyncio
async def test_call_tool_oversized_has_no_structured_content(db):
    await _grant(db, ("test.big",))
    async with Client(_server(db)) as c:
        result = await c.call_tool("test_big", {})

    assert result.is_error is False
    assert result.structured_content is None
    assert result.content[0].text.endswith("characters in full]")


@pytest.mark.asyncio
async def test_check_identity_returns_business_name(db):
    assert await check_identity(db, business_id=BUSINESS, profile_id=OWNER) == "Server Co"


@pytest.mark.asyncio
async def test_check_identity_refuses_non_member(db):
    with pytest.raises(SystemExit):
        await check_identity(db, business_id=BUSINESS, profile_id=OUTSIDER)


def _settings(**overrides) -> Settings:
    values = {
        "environment": Environment.TEST,
        "database_url": "postgresql+asyncpg://postgres:postgres@localhost/amoeba",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.mark.parametrize("environment", [Environment.PRODUCTION, Environment.STAGING])
def test_main_refuses_non_local_environments(monkeypatch, environment):
    refused_settings = _settings(
        environment=Environment.TEST,
        mcp_profile_id=OWNER,
        mcp_business_id=BUSINESS,
    ).model_copy(update={"environment": environment})
    monkeypatch.setattr(entry, "get_settings", lambda: refused_settings)

    with pytest.raises(SystemExit) as refused:
        entry.main()
    assert "outside local or test environments" in str(refused.value)


def test_main_requires_ids(monkeypatch):
    monkeypatch.setattr(entry, "get_settings", lambda: _settings())

    with pytest.raises(SystemExit) as refused:
        entry.main()
    assert "AMOEBA_MCP_PROFILE_ID" in str(refused.value)


def test_settings_read_mcp_ids_from_environment(monkeypatch):
    monkeypatch.setenv("AMOEBA_MCP_PROFILE_ID", str(OWNER))
    monkeypatch.setenv("AMOEBA_MCP_BUSINESS_ID", str(BUSINESS))
    settings = Settings()
    assert (settings.mcp_profile_id, settings.mcp_business_id) == (OWNER, BUSINESS)


def test_env_example_documents_mcp_ids():
    example = (BACKEND / ".env.example").read_text()
    assert "AMOEBA_MCP_PROFILE_ID=" in example
    assert "AMOEBA_MCP_BUSINESS_ID=" in example


def test_launcher_is_executable_and_quoted():
    launcher = BACKEND / "scripts/amoeba-mcp"
    assert launcher.exists()
    assert os.access(launcher, os.X_OK)
    assert 'cd "$(dirname "$0")/.."' in launcher.read_text()
