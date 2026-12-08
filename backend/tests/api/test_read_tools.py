"""The read tools Claude is given over the books.

What is under test is what a read tool must never do: run for something that
is not a person when the answer depends on a person, move the home screen's
watermark by being asked, or hand back a float where money should be a string.
Handlers are called directly, as the runtime calls them, under the tenant role.
"""

import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import authorize_business_access, establish_tenant_context
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import registry, runner, store
from amoeba_api.services.agent_runtime.registry import Actor

BUSINESS = UUID("13000000-0000-0000-0000-0000000000a1")
OWNER = UUID("43000000-0000-0000-0000-0000000000b1")
JOURNAL = UUID("63000000-0000-0000-0000-0000000000c1")
CASH = UUID("63000000-0000-0000-0000-0000000000c2")
SALES = UUID("63000000-0000-0000-0000-0000000000c3")
BANK = UUID("63000000-0000-0000-0000-0000000000c5")

PRINCIPAL = Principal(
    profile_id=OWNER, auth_user_id=OWNER, email="owner@read.test", display_name="Ada Owner"
)

READ_KEYS = {
    "briefing.get",
    "tax_prep.get",
    "reconciliation.status",
    "approvals.list",
    "ledger.general_ledger",
    "audit.recent",
}


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
    """One business, an owner, a bank account mapped to cash, one posted entry."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.businesses "
                "(id, legal_name, display_name, slug, status, base_currency) "
                "VALUES (%s,'Read Co LLC','Read Co','read-co','active','USD')",
                (BUSINESS,),
            )
            cursor.execute(
                "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, "
                "primary_email, status) VALUES (%s,%s,'Ada Owner','owner@read.test','active')",
                (OWNER, OWNER),
            )
            role_id, membership_id = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high')",
                (role_id, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                "VALUES (%s,%s,%s,'active')",
                (membership_id, BUSINESS, OWNER),
            )
            cursor.execute(
                "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                "VALUES (%s,%s,%s)",
                (BUSINESS, membership_id, role_id),
            )
            for account_id, code, name, kind, normal in (
                (CASH, "1000", "Cash", "asset_cash", "debit"),
                (SALES, "4000", "Sales", "income", "credit"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, name, "
                    "account_type, normal_balance) VALUES (%s,%s,%s,%s,%s,%s)",
                    (account_id, BUSINESS, code, name, kind, normal),
                )
            cursor.execute(
                "INSERT INTO amoeba.accounting_journals (id, business_id, journal_code, name, "
                "journal_type) VALUES (%s,%s,'GEN','General','general')",
                (JOURNAL, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, bank_name, "
                "currency, ledger_account_id) VALUES (%s,%s,'Operating','Big Bank','USD',%s)",
                (BANK, BUSINESS, CASH),
            )
            entry_id = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.journal_entries (id, business_id, journal_id, entry_number, "
                "entry_date, status, currency) VALUES (%s,%s,%s,'JE-1',current_date,'posted','USD')",
                (entry_id, BUSINESS, JOURNAL),
            )
            cursor.execute(
                "INSERT INTO amoeba.journal_lines (business_id, journal_entry_id, line_number, "
                "ledger_account_id, debit, credit) VALUES (%s,%s,1,%s,1200.50,0), (%s,%s,2,%s,0,1200.50)",
                (BUSINESS, entry_id, CASH, BUSINESS, entry_id, SALES),
            )


@pytest.fixture()
async def session(clean_database):
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            await establish_tenant_context(db, BUSINESS)
            yield db
    finally:
        await engine.dispose()


async def _person(db: AsyncSession) -> Actor:
    # Access is read before the tenant role is assumed in production too; the
    # fixture has already switched, and the membership lookup is tenant-scoped.
    access = await authorize_business_access(db, PRINCIPAL, BUSINESS)
    return Actor(kind="user", user_id=OWNER, access=access, principal=PRINCIPAL)


async def _call(db: AsyncSession, key: str, actor: Actor, **tool_input):
    spec = registry.get(key)
    assert runner.validate_input(spec.input_schema, tool_input) is None
    return await spec.handler(db, business_id=BUSINESS, actor=actor, **tool_input)


def _amount_values(node):
    """Every value stored under an `amount` key, however deep."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "amount":
                yield value
            else:
                yield from _amount_values(value)
    elif isinstance(node, list):
        for item in node:
            yield from _amount_values(item)


def test_read_tools_registered_low():
    specs = {s.key: s for s in registry.all_specs()}
    assert READ_KEYS <= specs.keys()
    assert {specs[k].risk for k in READ_KEYS} == {"low"}
    assert {specs[k].model_name for k in READ_KEYS} == {
        "briefing_get",
        "tax_prep_get",
        "reconciliation_status",
        "approvals_list",
        "ledger_general_ledger",
        "audit_recent",
    }


@pytest.mark.anyio
async def test_briefing_refuses_agent_actor(session):
    for key in ("briefing.get", "tax_prep.get"):
        with pytest.raises(ApplicationError) as refused:
            await _call(session, key, Actor(kind="agent", agent_id=uuid4()))
        assert refused.value.problem_type == "person-required"
        assert refused.value.status_code == 403


@pytest.mark.anyio
async def test_briefing_does_not_move_watermark(session):
    async def marks():
        row = (await session.execute(
            text("SELECT last_seen_at, briefing_read_at FROM amoeba.user_profiles WHERE id = :id"),
            {"id": OWNER},
        )).one()
        return tuple(row)

    before = await marks()
    result = await _call(session, "briefing.get", await _person(session), since_days=3)
    assert await marks() == before == (None, None)
    assert set(result) == {"needs_you", "approvals", "since", "money", "window"}
    assert set(result["window"]) == {"from", "to"}


@pytest.mark.anyio
async def test_briefing_amounts_are_strings(session):
    result = await _call(session, "briefing.get", await _person(session))
    json.dumps(store.jsonable(result))
    amounts = list(_amount_values(result["money"]))
    assert amounts, "the seeded cash balance should appear as an amount"
    assert all(isinstance(value, str) for value in amounts)
    assert "1200.5" in amounts[0]


@pytest.mark.anyio
async def test_tax_prep_with_no_periods(session):
    result = await _call(session, "tax_prep.get", await _person(session))
    assert result["period"] is None
    assert "message" in result


@pytest.mark.anyio
async def test_reconciliation_status_lists_accounts(session):
    result = await _call(session, "reconciliation.status", await _person(session))
    assert len(result["accounts"]) == 1
    json.dumps(result)


@pytest.mark.anyio
async def test_approvals_list_is_empty_but_shaped(session):
    result = await _call(session, "approvals.list", await _person(session), status="all")
    assert result == {"items": [], "has_more": False, "next_cursor": None}


@pytest.mark.anyio
async def test_general_ledger_returns_the_posted_entry(session):
    result = await _call(
        session, "ledger.general_ledger", await _person(session), account_id=str(CASH)
    )
    assert json.dumps(result)
    assert "1200.5" in json.dumps(result)


@pytest.mark.anyio
async def test_general_ledger_rejects_bad_id(session):
    with pytest.raises(ApplicationError) as refused:
        await _call(
            session, "ledger.general_ledger", await _person(session), account_id="not-a-uuid"
        )
    assert refused.value.problem_type == "invalid-tool-input"


@pytest.mark.anyio
async def test_audit_recent_runs_for_an_agent_too(session):
    result = await _call(
        session, "audit.recent", Actor(kind="agent", agent_id=uuid4()), limit=5, action="invoice."
    )
    assert result["events"] == []
    json.dumps(result)


def test_audit_recent_caps_limit():
    spec = registry.get("audit.recent")
    assert runner.validate_input(spec.input_schema, {"limit": 51}) == "limit must be at most 50."


@pytest.mark.anyio
async def test_general_ledger_returns_latest_lines_and_says_more_exist(session, monkeypatch):
    """A busy account must not be cut off mid-JSON by the runner's size bound.

    The tool keeps the most recent lines, keeps the service's whole-window
    totals and closing balance, and says how many lines it left out.
    """
    from amoeba_api.services import journals

    lines = [{"entry_number": f"JE-{n:04d}", "running_balance": str(n)} for n in range(1, 121)]

    async def busy_ledger(session, **_kwargs):
        return {"closing_balance": "120", "total_debit": "120", "lines": lines}

    monkeypatch.setattr(journals, "general_ledger", busy_ledger)
    result = await _call(
        session, "ledger.general_ledger", await _person(session), account_id=str(CASH), limit=50
    )
    assert [line["entry_number"] for line in result["lines"]] == [
        f"JE-{n:04d}" for n in range(71, 121)
    ]
    assert result["line_count"] == 120
    assert result["returned"] == 50
    assert result["complete"] is False
    assert result["closing_balance"] == "120"


def test_general_ledger_limit_is_bounded():
    spec = registry.get("ledger.general_ledger")
    assert runner.validate_input(spec.input_schema, {"account_id": "x", "limit": 51}) == (
        "limit must be at most 50."
    )


async def _seed_approvals(db: AsyncSession, count: int) -> None:
    for n in range(count):
        await db.execute(text("""
            INSERT INTO amoeba.approval_requests (
                business_id, resource_type, action_key, risk_level, status,
                requested_by_user_id, created_at
            ) VALUES (:bid, 'invoice', 'invoices.send', 'high', 'pending', :owner,
                      now() - make_interval(mins => :n))
        """), {"bid": BUSINESS, "owner": OWNER, "n": n})


@pytest.mark.anyio
async def test_approvals_list_pages_with_a_cursor(session):
    """`has_more` is only useful if the next page can be asked for."""
    await _seed_approvals(session, 3)
    person = await _person(session)
    first = await _call(session, "approvals.list", person, limit=2)
    assert len(first["items"]) == 2 and first["has_more"] is True
    assert first["next_cursor"]
    second = await _call(session, "approvals.list", person, limit=2, before=first["next_cursor"])
    assert len(second["items"]) == 1 and second["has_more"] is False
    assert second["next_cursor"] is None
    seen = {item["id"] for item in first["items"]} | {item["id"] for item in second["items"]}
    assert len(seen) == 3


@pytest.mark.anyio
async def test_approvals_list_rejects_a_bad_cursor(session):
    with pytest.raises(ApplicationError) as refused:
        await _call(session, "approvals.list", await _person(session), before="not-a-cursor")
    assert refused.value.problem_type == "invalid-cursor"


@pytest.mark.anyio
async def test_audit_recent_pages_with_a_cursor(session):
    from amoeba_api.services.audit import append_audit_event

    for n in range(3):
        await append_audit_event(
            session, business_id=BUSINESS, principal=PRINCIPAL, action_key="invoice.sent",
            resource_type="invoice", resource_id=uuid4(), before_state=None,
            after_state={"n": n}, request_id=f"test-{n}",
        )
    person = await _person(session)
    first = await _call(session, "audit.recent", person, limit=2, action="invoice.")
    assert len(first["events"]) == 2 and first["next_cursor"]
    second = await _call(
        session, "audit.recent", person, limit=2, action="invoice.", before=first["next_cursor"]
    )
    assert len(second["events"]) == 1 and second["next_cursor"] is None


@pytest.mark.anyio
async def test_audit_recent_rejects_a_bad_cursor(session):
    with pytest.raises(ApplicationError) as refused:
        await _call(session, "audit.recent", await _person(session), before="abc")
    assert refused.value.problem_type == "invalid-cursor"
