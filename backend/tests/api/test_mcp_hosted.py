"""The hosted connector's tools: the signed-in person, for a business they name.

The local server acts as one configured profile in one business. The hosted
one acts as whoever the token names, so what is under test is that resolution:
an identity Amoeba never admitted, a suspended profile, and a business the
person doesn't belong to are each refused as a tool result, and a call that is
allowed runs, and is recorded, as that person.
"""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from mcp import Client
from mcp.server.auth.provider import AccessToken
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import establish_tenant_context
from amoeba_api.db.connection import Database
from amoeba_api.mcp import hosted
from amoeba_api.mcp.hosted import build_hosted_server
from amoeba_api.services.agent_runtime import registry, system_agents
from amoeba_api.services.agent_runtime.system_agents import CONNECTOR_AGENT_KEY
from tests.api.test_mcp_server import BUSINESS, OUTSIDER, OWNER, _async_url, _seed

OTHER = UUID("15000000-0000-0000-0000-0000000000a2")


@pytest_asyncio.fixture()
async def db(clean_database) -> AsyncIterator[Database]:
    _seed(clean_database)
    with clean_database, clean_database.cursor() as cursor:
        # A second business the owner has no membership in.
        cursor.execute(
            "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
            "VALUES (%s,'Other Co LLC','Other Co','other-co')",
            (OTHER,),
        )
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    database = Database.from_engine(engine)
    try:
        async with database.session_factory() as session, session.begin():
            await establish_tenant_context(session, BUSINESS)
            await system_agents.ensure_system_agents(session, business_id=BUSINESS)
        yield database
    finally:
        await engine.dispose()


@pytest.fixture()
def signed_in(monkeypatch):
    """Patch the SDK's auth context to a fixed person; returns a setter."""
    current = {"subject": str(OWNER)}

    def access() -> AccessToken:
        return AccessToken(
            token="t", client_id="claude", scopes=[], subject=current["subject"],
            claims={"email": None, "email_verified": False},
        )

    monkeypatch.setattr(hosted, "get_access_token", access)

    def sign_in_as(subject: str) -> None:
        current["subject"] = subject

    return sign_in_as


def _server(database: Database):
    return build_hosted_server(database)


async def _execute(database: Database, sql: str, **params) -> None:
    async with database.session_factory() as session, session.begin():
        await establish_tenant_context(session, BUSINESS)
        await session.execute(text(sql), {"bid": BUSINESS, "agent": CONNECTOR_AGENT_KEY, **params})


@pytest.mark.asyncio
async def test_hosted_lists_businesses_and_tools_with_business_id(db, signed_in):
    async with Client(_server(db)) as c:
        tools = (await c.list_tools()).tools

    by_name = {t.name: t for t in tools}
    assert "businesses_list" in by_name
    assert "briefing_get" in by_name
    for name, tool in by_name.items():
        if name == "businesses_list":
            continue
        assert "business_id" in tool.input_schema["required"], name
        assert tool.input_schema["properties"]["business_id"]["type"] == "string"


@pytest.mark.asyncio
async def test_businesses_list_returns_the_callers_businesses(db, signed_in):
    async with Client(_server(db)) as c:
        result = await c.call_tool("businesses_list", {})

    assert result.is_error is False
    assert result.structured_content == {
        "businesses": [{"id": str(BUSINESS), "name": "Server Co"}]
    }


@pytest.mark.asyncio
async def test_hosted_call_runs_as_signed_in_person(db, signed_in, clean_database):
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", {"business_id": str(BUSINESS)})

    assert result.is_error is False
    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT input ->> 'acting_user_id' FROM amoeba.agent_runs "
            "WHERE business_id = %s AND trigger_type = 'mcp'",
            (BUSINESS,),
        )
        assert [row[0] for row in cursor.fetchall()] == [str(OWNER)]


@pytest.mark.asyncio
async def test_call_refuses_unadmitted_identity(db, signed_in):
    signed_in(str(uuid4()))
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", {"business_id": str(BUSINESS)})

    assert result.is_error is True
    assert "admitted" in result.content[0].text


@pytest.mark.asyncio
async def test_call_refuses_inactive_profile(db, signed_in, clean_database):
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "UPDATE amoeba.user_profiles SET status = 'suspended' WHERE id = %s", (OWNER,)
        )
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", {"business_id": str(BUSINESS)})

    assert result.is_error is True
    assert "admitted" in result.content[0].text


@pytest.mark.asyncio
async def test_call_refuses_foreign_business(db, signed_in, clean_database):
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", {"business_id": str(OTHER)})

    assert result.is_error is True
    assert "not available" in result.content[0].text
    with clean_database.cursor() as cursor:
        # Refused before anything was set up or recorded in that business.
        cursor.execute("SELECT count(*) FROM amoeba.agents WHERE business_id = %s", (OTHER,))
        assert cursor.fetchone()[0] == 0


@pytest.mark.asyncio
async def test_call_refuses_non_member(db, signed_in):
    signed_in(str(OUTSIDER))
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", {"business_id": str(BUSINESS)})

    assert result.is_error is True
    assert "not available" in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [{"business_id": "nope"}, {}])
async def test_call_rejects_bad_business_id(db, signed_in, arguments):
    async with Client(_server(db)) as c:
        result = await c.call_tool("reconciliation_status", arguments)

    assert result.is_error is True
    assert "business_id" in result.content[0].text


@pytest.mark.asyncio
async def test_hosted_never_lists_above_medium(db, signed_in):
    await _execute(db, """
        UPDATE amoeba.agents SET risk_ceiling = 'high'
        WHERE business_id = :bid AND agent_key = :agent
    """)
    await _execute(db, """
        INSERT INTO amoeba.agent_tool_grants (business_id, agent_id, tool_id, max_risk_level)
        SELECT a.business_id, a.id, t.id, 'high'
        FROM amoeba.agents a
        JOIN amoeba.tools t ON t.business_id = a.business_id
        WHERE a.business_id = :bid AND a.agent_key = :agent AND t.tool_key = 'invoices.send'
        ON CONFLICT DO NOTHING
    """)
    async with Client(_server(db)) as c:
        tools = (await c.list_tools()).tools

    names = {t.name for t in tools} - {"businesses_list"}
    assert "invoices_send" not in names
    assert all(registry.by_model_name(n).risk in ("low", "medium") for n in names)


THIRD = UUID("15000000-0000-0000-0000-0000000000a3")


async def _join_third_business(database: Database, clean_database) -> None:
    """The owner also belongs to a third business, with its own connector."""
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
            "VALUES (%s,'Third Co LLC','Third Co','third-co')",
            (THIRD,),
        )
        role, membership = uuid4(), uuid4()
        cursor.execute(
            "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
            "VALUES (%s,%s,'owner','Owner','high')",
            (role, THIRD),
        )
        cursor.execute(
            "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
            "VALUES (%s,%s,%s,'active')",
            (membership, THIRD, OWNER),
        )
        cursor.execute(
            "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
            "VALUES (%s,%s,%s)",
            (THIRD, membership, role),
        )
    async with database.session_factory() as session, session.begin():
        await establish_tenant_context(session, THIRD)
        await system_agents.ensure_system_agents(session, business_id=THIRD)


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked_in", [BUSINESS, THIRD])
async def test_hosted_lists_tools_granted_in_any_business(
    db, signed_in, clean_database, revoked_in
):
    """Each business manages its own connector grants. A tool revoked in one of
    the caller's businesses is still offered when another still grants it."""
    await _join_third_business(db, clean_database)
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute("""
            DELETE FROM amoeba.agent_tool_grants g
            USING amoeba.agents a, amoeba.tools t
            WHERE g.agent_id = a.id AND g.tool_id = t.id
              AND a.business_id = %s AND a.agent_key = %s
              AND t.tool_key = 'briefing.get'
        """, (revoked_in, CONNECTOR_AGENT_KEY))
        assert cursor.rowcount == 1

    async with Client(_server(db)) as c:
        names = [t.name for t in (await c.list_tools()).tools]

    assert "briefing_get" in names
    assert len(names) == len(set(names))
