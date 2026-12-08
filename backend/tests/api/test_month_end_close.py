"""The month-end close agent: a checklist computed in code, a lock only on approval.

The model is a scripted fake and never the network. What is under test is the
agent's contract: the checklist counts each category correctly and only posted
entries reach the P&L; the unusual-movement rule flags what it says it flags; a
clear period produces a lock *request* (an approval), never a lock; a period
that is not clear produces none, and cannot be locked on a stale approval; the
period the task names is the one used; and the whole thing runs through the
task queue with the close report stored on the run and as the task result.

Everything runs as `amoeba_app` with the tenant set, and asserts it — a test
that quietly ran as the table owner would pass with RLS switched off.
"""

import json
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import agent_tasks, scheduled_jobs
from amoeba_api.services.agent_runtime import executor, registry, runner, store, system_agents
from amoeba_api.services.agent_runtime.registry import Actor
from amoeba_api.services.agent_runtime.workers import month_end_close as close

BUSINESS = UUID("10000000-0000-0000-0000-0000000000e1")
OTHER = UUID("10000000-0000-0000-0000-0000000000e2")
APPROVER = UUID("40000000-0000-0000-0000-0000000000e3")
VIEWER = UUID("40000000-0000-0000-0000-0000000000e4")
VENDOR = UUID("50000000-0000-0000-0000-0000000000e5")
CUSTOMER = UUID("50000000-0000-0000-0000-0000000000e6")
JOURNAL = UUID("60000000-0000-0000-0000-0000000000e7")
CHECKING_LEDGER = UUID("60000000-0000-0000-0000-0000000000e8")
SAVINGS_LEDGER = UUID("60000000-0000-0000-0000-0000000000e9")
SALES = UUID("60000000-0000-0000-0000-0000000000ea")
RENT = UUID("60000000-0000-0000-0000-0000000000eb")
SUPPLIES = UUID("60000000-0000-0000-0000-0000000000ec")
CHECKING = UUID("70000000-0000-0000-0000-0000000000ed")
SAVINGS = UUID("70000000-0000-0000-0000-0000000000ee")

AUGUST = {"event": "month_ended", "month": "2026-08", "period_start": "2026-08-01", "period_end": "2026-08-31"}


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


# ── Seed: a clean August, then the things that stop a close ─────────────────


def _entry(cursor, *, day: str, debit: UUID, credit: UUID, amount: str, status: str = "posted") -> None:
    entry_id = uuid4()
    cursor.execute(
        "INSERT INTO amoeba.journal_entries (id, business_id, journal_id, entry_number, entry_date, status, currency) "
        "VALUES (%s,%s,%s,%s,%s,%s,'USD')",
        (entry_id, BUSINESS, JOURNAL, f"JE-{entry_id}", day, status),
    )
    cursor.execute(
        "INSERT INTO amoeba.journal_lines (business_id, journal_entry_id, line_number, ledger_account_id, debit, credit) "
        "VALUES (%s,%s,1,%s,%s,0), (%s,%s,2,%s,0,%s)",
        (BUSINESS, entry_id, debit, amount, BUSINESS, entry_id, credit, amount),
    )


def _seed(connection) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                "VALUES ('accounting.write','accounting','high') ON CONFLICT (permission_key) DO NOTHING"
            )
            for bid, name in ((BUSINESS, "Close Co"), (OTHER, "Other Co")):
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, created_at) "
                    "VALUES (%s,%s,%s,%s,'2025-01-01T00:00:00Z')",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
                )
            owner_role, viewer_role = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high'), (%s,%s,'viewer','Viewer','low')",
                (owner_role, BUSINESS, viewer_role, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = 'accounting.write'",
                (BUSINESS, owner_role),
            )
            for profile_id, role_id in ((APPROVER, owner_role), (VIEWER, viewer_role)):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, primary_email, status) "
                    "VALUES (%s,%s,'Person',%s,'active')",
                    (profile_id, profile_id, f"{profile_id}@close.test"),
                )
                membership_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                    "VALUES (%s,%s,%s,'active')",
                    (membership_id, BUSINESS, profile_id),
                )
                cursor.execute(
                    "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) VALUES (%s,%s,%s)",
                    (BUSINESS, membership_id, role_id),
                )
            cursor.execute(
                "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                "VALUES (%s,%s,'organization','Paper Supplier'), (%s,%s,'organization','Good Customer')",
                (VENDOR, BUSINESS, CUSTOMER, BUSINESS),
            )
            for account_id, code, name, kind, normal in (
                (CHECKING_LEDGER, "1100", "Checking", "asset_cash", "debit"),
                (SAVINGS_LEDGER, "1200", "Savings", "asset_cash", "debit"),
                (SALES, "4000", "Sales", "income", "credit"),
                (RENT, "6000", "Rent", "expense", "debit"),
                (SUPPLIES, "6100", "Supplies", "expense", "debit"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, name, account_type, normal_balance) "
                    "VALUES (%s,%s,%s,%s,%s,%s)",
                    (account_id, BUSINESS, code, name, kind, normal),
                )
            cursor.execute(
                "INSERT INTO amoeba.accounting_journals (id, business_id, journal_code, name, journal_type) "
                "VALUES (%s,%s,'GEN','General','general')",
                (JOURNAL, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, currency, ledger_account_id) "
                "VALUES (%s,%s,'Checking','USD',%s)",
                (CHECKING, BUSINESS, CHECKING_LEDGER),
            )
            # Rent is steady at 1,000 a month. Supplies were 100 a month and
            # are 2,100 in August. Sales are new in August.
            for month in ("05", "06", "07", "08"):
                _entry(cursor, day=f"2026-{month}-05", debit=RENT, credit=CHECKING_LEDGER, amount="1000.00")
            for month in ("05", "06", "07"):
                _entry(cursor, day=f"2026-{month}-10", debit=SUPPLIES, credit=CHECKING_LEDGER, amount="100.00")
            _entry(cursor, day="2026-08-10", debit=SUPPLIES, credit=CHECKING_LEDGER, amount="2100.00")
            _entry(cursor, day="2026-08-20", debit=CHECKING_LEDGER, credit=SALES, amount="5000.00")
            # Not part of the books: a draft and a cancelled entry in August.
            _entry(cursor, day="2026-08-21", debit=CHECKING_LEDGER, credit=SALES, amount="99999.00", status="draft")
            _entry(cursor, day="2026-08-22", debit=RENT, credit=CHECKING_LEDGER, amount="7777.00", status="cancelled")
            # Checking is reconciled through the end of August.
            cursor.execute(
                "INSERT INTO amoeba.reconciliations (business_id, reconciliation_number, status, bank_account_id, "
                "statement_starts_on, statement_ends_on, statement_opening_balance, statement_closing_balance) "
                "VALUES (%s,'REC-1','reconciled',%s,'2026-08-01','2026-08-31',0,0)",
                (BUSINESS, CHECKING),
            )


def _add_blockers(connection) -> None:
    """Everything that should stop August closing, plus near misses that should not count."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, currency, ledger_account_id) "
                "VALUES (%s,%s,'Savings','USD',%s)",
                (SAVINGS, BUSINESS, SAVINGS_LEDGER),
            )
            cursor.execute(
                "INSERT INTO amoeba.bank_transactions (business_id, bank_account_id, transaction_date, amount, currency) "
                "VALUES (%s,%s,'2026-07-30',10,'USD'), (%s,%s,'2026-08-03',20,'USD'), "
                "(%s,%s,'2026-08-15',30,'USD'), (%s,%s,'2026-09-02',40,'USD')",
                (BUSINESS, SAVINGS) * 4,
            )
            cursor.execute(
                "INSERT INTO amoeba.vendor_bills (business_id, vendor_id, bill_number, status, bill_date, due_date, "
                "currency, subtotal, total, amount_due) VALUES "
                "(%s,%s,'BILL-AUG','draft','2026-08-12','2026-09-12','USD',120.10,120.10,120.10), "
                "(%s,%s,'BILL-SEP','draft','2026-09-02','2026-10-02','USD',50,50,50), "
                "(%s,%s,'BILL-POSTED','posted','2026-08-14','2026-09-14','USD',80,80,80)",
                (BUSINESS, VENDOR) * 3,
            )
            cursor.execute(
                "INSERT INTO amoeba.invoices (business_id, invoice_number, customer_id, status, issue_date, due_date, "
                "currency, total, amount_due) VALUES "
                "(%s,'INV-AUG',%s,'draft','2026-08-25','2026-09-25','USD',300.50,300.50), "
                "(%s,'INV-JUL',%s,'draft','2026-07-25','2026-08-25','USD',10,10)",
                (BUSINESS, CUSTOMER) * 2,
            )
            cursor.execute(
                "INSERT INTO amoeba.accounting_review_items (business_id, source_type, source_id, reason_code, detail) "
                "VALUES (%s,'vendor_bill',%s,'no_tax_code','No tax code on line 1.')",
                (BUSINESS, uuid4()),
            )
            cursor.execute(
                "INSERT INTO amoeba.accounting_review_items (business_id, source_type, source_id, reason_code, detail, status) "
                "VALUES (%s,'vendor_bill',%s,'no_tax_code','Already fixed.','resolved')",
                (BUSINESS, uuid4()),
            )


@pytest.fixture()
async def factory(clean_database) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture()
async def db(factory) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        yield session
        await session.rollback()


@pytest.fixture()
def blocked(clean_database) -> None:
    _add_blockers(clean_database)


async def _as_tenant(session: AsyncSession, business_id: UUID) -> None:
    await session.execute(
        text("SELECT set_config('app.business_id', :b, true)"), {"b": str(business_id)}
    )
    await session.execute(text("SET LOCAL ROLE amoeba_app"))
    # `SET LOCAL` outside a transaction is a silent no-op; prove it took.
    assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"


# ── A scripted model ──────────────────────────────────────────────────────────


def _usage() -> SimpleNamespace:
    return SimpleNamespace(input_tokens=100, output_tokens=10, cache_creation_input_tokens=0, cache_read_input_tokens=0)


def tool_call(name: str, tool_input: dict, call_id: str = "toolu_1") -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="tool_use",
        usage=_usage(),
        content=[SimpleNamespace(type="tool_use", id=call_id, name=name, input=tool_input)],
    )


def final(text_out: str) -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5", stop_reason="end_turn", usage=_usage(),
        content=[SimpleNamespace(type="text", text=text_out)],
    )


class FakeClient:
    """Plays back scripted responses; a callable response decides from the conversation."""

    def __init__(self, *responses: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self._responses:
            raise AssertionError("the model was called more times than scripted")
        response = self._responses.pop(0)
        return response(kwargs["messages"]) if callable(response) else response


def _last_tool_result(messages: list[dict]) -> dict:
    block = messages[-1]["content"][0]
    assert block["type"] == "tool_result"
    return json.loads(block["content"])


def lock_only_if_clear(messages: list[dict]) -> SimpleNamespace:
    """What the prompt tells the model to do with the checklist it just read."""
    checklist = _last_tool_result(messages)
    if checklist["clear"] and not checklist["already_locked"]:
        return tool_call("close_request_period_lock", {"month": checklist["period"]["month"]}, "toolu_2")
    return final(f"Not ready to close: {', '.join(checklist['blocking'])}.")


async def _run(session: AsyncSession, client: FakeClient, request: dict | None = None) -> dict:
    return await runner.run_agent(
        session,
        business_id=BUSINESS,
        agent_key="month_end_close",
        trigger_type="task",
        input=request if request is not None else dict(AUGUST),
        acting_user_id=None,
        client=client,
    )


async def _approvals(session: AsyncSession) -> list[dict]:
    rows = (await session.execute(text("""
        SELECT id, status, action_key, request_payload FROM amoeba.approval_requests
        WHERE business_id = :bid ORDER BY created_at
    """), {"bid": BUSINESS})).mappings().all()
    return [dict(row) | {"request_payload": store.from_json(row["request_payload"])} for row in rows]


async def _august_status(session: AsyncSession) -> str | None:
    return (await session.execute(text("""
        SELECT status FROM amoeba.tax_periods
        WHERE business_id = :bid AND starts_on = '2026-08-01'
    """), {"bid": BUSINESS})).scalar_one_or_none()


async def _checklist(session: AsyncSession) -> dict:
    return await close.build_checklist(
        session, business_id=BUSINESS, actor=Actor(kind="agent"), period=close.period_for_month("2026-08")
    )


# ── The agent's definition ────────────────────────────────────────────────────


def test_the_agent_is_defined_to_contract() -> None:
    assert close.AGENT.agent_key == "month_end_close"
    assert close.AGENT.model_name == "claude-opus-5"
    assert close.AGENT.risk_ceiling == "high"
    assert close.AGENT.configuration == {"kind": "tool_loop", "max_iterations": 10}
    assert close.AGENT.system_prompt.startswith(system_agents.ACCOUNTING_SYSTEM_PROMPT)
    assert close.AGENT in system_agents.system_agents()

    checklist = registry.get("close.checklist")
    lock = registry.get("close.request_period_lock")
    assert checklist.risk == "low"
    assert lock.risk == "high"
    # The permission the tax-period lock route requires.
    assert lock.permission_key == "accounting.write"
    assert close.AGENT.default_grants["close.request_period_lock"] == "high"
    assert close.AGENT.default_grants["accounting.propose"] == "medium"
    # No tool that posts or adjusts is granted.
    assert not {"invoices.send"} & set(close.AGENT.default_grants)


# ── The checklist ─────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_checklist_counts_each_category(db, blocked) -> None:
    checklist = await _checklist(db)

    assert checklist["period"] == {"month": "2026-08", "start": "2026-08-01", "end": "2026-08-31"}
    assert checklist["clear"] is False
    assert checklist["blocking"] == ["unreconciled_bank_accounts", "held_review_items", "draft_documents"]

    bank = checklist["unreconciled_bank_accounts"]
    # Checking is reconciled through the 31st; Savings has never been.
    assert bank["count"] == 1 and bank["accounts_checked"] == 2
    savings = bank["accounts"][0]
    assert savings["account_name"] == "Savings"
    assert savings["reconciled_through"] is None
    assert savings["unmatched_lines_in_period"] == 2  # 3rd and 15th August
    assert savings["unmatched_lines_through_period_end"] == 3  # plus 30th July; not 2nd September

    held = checklist["held_review_items"]
    assert held["count"] == 1  # the resolved one does not count
    assert held["by_reason"] == {"no_tax_code": 1}

    drafts = checklist["draft_documents"]
    assert drafts["count"] == 2 and drafts["complete"] is True
    assert [b["bill_number"] for b in drafts["bills"]["items"]] == ["BILL-AUG"]
    assert drafts["bills"]["totals_by_currency"] == {"USD": "120.100000"}
    assert [i["invoice_number"] for i in drafts["invoices"]["items"]] == ["INV-AUG"]
    assert drafts["invoices"]["totals_by_currency"] == {"USD": "300.500000"}

    assert checklist["trial_balance"]["balanced"] is True


@pytest.mark.anyio
async def test_only_posted_entries_count_in_the_pnl(db) -> None:
    pnl = (await _checklist(db))["profit_and_loss"]

    # 5,000 of sales; the 99,999 draft is not income. 1,000 rent + 2,100
    # supplies; the 7,777 cancelled rent is not an expense.
    assert pnl["date_from"] == "2026-08-01" and pnl["date_to"] == "2026-08-31"
    assert pnl["currency"] == "USD"
    assert Decimal(pnl["income_total"]) == Decimal("5000")
    assert Decimal(pnl["expense_total"]) == Decimal("3100")
    assert Decimal(pnl["net_profit"]) == Decimal("1900")
    assert isinstance(pnl["net_profit"], str)  # money as a Decimal string


def test_the_unusual_movement_rule() -> None:
    d = Decimal
    # Steady: no difference from the average.
    assert close.unusual_movement(d("1000"), [d("1000")] * 3) == (False, d("1000.00"))
    # Up more than 50% and by more than the 500 floor.
    assert close.unusual_movement(d("2100"), [d("100")] * 3)[0] is True
    # Up 60%, but only by 60: under the floor.
    assert close.unusual_movement(d("160"), [d("100")] * 3)[0] is False
    # Down to nothing from a steady 2,000: missing activity is unusual too.
    assert close.unusual_movement(d("0"), [d("2000")] * 3)[0] is True
    # Exactly 50% of the average is not *more than* 50%.
    assert close.unusual_movement(d("3000"), [d("2000")] * 3)[0] is False
    assert close.unusual_movement(d("3000.01"), [d("2000")] * 3)[0] is True
    # New activity at the floor is flagged; below it is not.
    assert close.unusual_movement(d("500"), [d("0")] * 3)[0] is True
    assert close.unusual_movement(d("499.99"), [d("0")] * 3)[0] is False
    # The average is exact to the cent for display.
    assert close.unusual_movement(d("0"), [d("100"), d("100"), d("101")])[1] == d("100.33")


@pytest.mark.anyio
async def test_unusual_movements_are_flagged_with_their_numbers(db) -> None:
    unusual = (await _checklist(db))["unusual_movements"]

    flagged = {row["account_code"]: row for row in unusual["accounts"]}
    assert "6000" not in flagged  # rent is steady
    supplies = flagged["6100"]
    assert Decimal(supplies["movement"]) == Decimal("2100")
    assert [Decimal(v) for v in supplies["prior_movements"]] == [Decimal("100")] * 3
    assert supplies["prior_average"] == "100.00"
    assert Decimal(supplies["difference_from_average"]) == Decimal("2000")
    assert supplies["new_activity"] is False
    assert flagged["4000"]["new_activity"] is True
    assert unusual["compared_months"] == ["2026-07", "2026-06", "2026-05"]
    assert unusual["count"] == len(unusual["accounts"])
    assert "prior 3 months" in unusual["rule"]


@pytest.mark.anyio
async def test_unusual_movements_do_not_block_a_clear_period(db) -> None:
    checklist = await _checklist(db)
    assert checklist["unusual_movements"]["count"] > 0
    assert checklist["clear"] is True and checklist["blocking"] == []


# ── Intake health: an empty month is not a clean one ─────────────────────────


@pytest.fixture()
def intake_ran(clean_database) -> None:
    """Every scheduled job finished well a minute ago, deployment-wide."""
    with clean_database:
        with clean_database.cursor() as cursor:
            for job in scheduled_jobs.SCHEDULED_JOBS:
                cursor.execute(
                    "INSERT INTO amoeba.scheduled_job_runs (job_key, business_id, started_at, finished_at, ok) "
                    "VALUES (%s, NULL, now() - interval '2 minutes', now() - interval '1 minute', true)",
                    (job.key,),
                )


@pytest.fixture()
def stale_mailbox(clean_database) -> None:
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.gmail_connections (business_id, gmail_address, status, inbox_synced_through) "
                "VALUES (%s,'books@close.test','active', now() - interval '30 hours')",
                (BUSINESS,),
            )


async def _checklist_for(session: AsyncSession, month: str) -> dict:
    return await close.build_checklist(
        session, business_id=BUSINESS, actor=Actor(kind="agent"), period=close.period_for_month(month)
    )


@pytest.mark.anyio
async def test_an_empty_month_with_intake_that_never_ran_is_not_clear(db) -> None:
    # April is before anything was recorded, and no scheduled job has ever run:
    # the UAT run's September. Nothing is unreconciled, held or drafted, the
    # trial balance balances at zero — and none of that means the month is done.
    checklist = await _checklist_for(db, "2026-04")

    intake = checklist["intake_health"]
    assert intake["posted_entries_in_period"] == 0
    assert intake["bank_accounts_without_data"] == 1
    assert intake["period_looks_empty"] is True
    assert {p["key"] for p in intake["problems"]} == {"job_never_run"}
    assert intake["holds_close"] is True
    assert "intake" in intake["warning"].lower()

    assert checklist["clear"] is False
    assert checklist["blocking"] == ["intake_not_running"]


@pytest.mark.anyio
async def test_a_skipped_bank_account_is_reported_not_dropped(db) -> None:
    bank = (await _checklist_for(db, "2026-04"))["unreconciled_bank_accounts"]

    # Checking had no statement lines and no posted activity by 30 April, so
    # there was nothing to reconcile — said in so many words, not by omission.
    assert bank["count"] == 0 and bank["accounts_checked"] == 0
    assert bank["accounts_without_data_count"] == 1
    [checking] = bank["accounts_without_data"]
    assert checking["account_name"] == "Checking"
    assert checking["ledger_account_code"] == "1100"


@pytest.mark.anyio
async def test_a_stale_mailbox_holds_an_empty_month(db, intake_ran, stale_mailbox) -> None:
    checklist = await _checklist_for(db, "2026-04")

    intake = checklist["intake_health"]
    assert [p["key"] for p in intake["problems"]] == ["gmail_stale"]
    assert "30 hours" in intake["problems"][0]["title"]
    assert checklist["blocking"] == ["intake_not_running"]


@pytest.mark.anyio
async def test_an_empty_month_with_healthy_intake_is_clear(db, intake_ran) -> None:
    # Intake is running and still found nothing: a quiet month, honestly empty.
    checklist = await _checklist_for(db, "2026-04")

    intake = checklist["intake_health"]
    assert intake["period_looks_empty"] is True
    assert intake["problems"] == []
    assert intake["holds_close"] is False and intake["warning"] is None
    assert checklist["clear"] is True
    # The account with nothing in it is still named.
    assert checklist["unreconciled_bank_accounts"]["accounts_without_data_count"] == 1


def _switch_off(connection, job_key: str) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.scheduled_job_settings (job_key, enabled) VALUES (%s, false)",
                (job_key,),
            )


@pytest.mark.anyio
async def test_an_intake_job_switched_off_holds_an_empty_month(db, clean_database, intake_ran) -> None:
    # The sweep is off: nothing is bringing mail in, however recently a paused
    # call was recorded. Off is its own problem, named as a decision.
    _switch_off(clean_database, "gmail_scan_all")

    checklist = await _checklist_for(db, "2026-04")

    intake = checklist["intake_health"]
    assert [p["key"] for p in intake["problems"]] == ["job_paused"]
    assert intake["problems"][0]["title"] == "Gmail inbox sweep is switched off"
    assert intake["holds_close"] is True
    assert checklist["blocking"] == ["intake_not_running"]


@pytest.mark.anyio
async def test_reminders_switched_off_do_not_hold_the_close(db, clean_database, intake_ran) -> None:
    # Reminders are not intake: off (their default) is not a reason to wait.
    _switch_off(clean_database, "gmail_send_reminders")

    checklist = await _checklist_for(db, "2026-04")

    assert checklist["intake_health"]["problems"] == []
    assert checklist["clear"] is True


@pytest.mark.anyio
async def test_intake_problems_do_not_hold_a_month_with_posted_entries(db) -> None:
    # August has its books in it; a dead scheduler today is reported, but it
    # does not make August's posted entries any less there.
    checklist = await _checklist(db)

    intake = checklist["intake_health"]
    assert intake["period_looks_empty"] is False
    assert intake["posted_entries_in_period"] == 3
    assert {p["key"] for p in intake["problems"]} == {"job_never_run"}
    assert intake["holds_close"] is False
    assert checklist["clear"] is True


# ── The lock ──────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_clear_period_becomes_a_lock_request_not_a_lock(db) -> None:
    client = FakeClient(
        tool_call("close_checklist", {}),
        lock_only_if_clear,
        final("August is clear. The lock is waiting for your approval."),
    )

    result = await _run(db, client)

    assert result["status"] == "awaiting_approval"
    [request] = await _approvals(db)
    assert request["status"] == "pending"
    assert request["action_key"] == "close.request_period_lock"
    assert request["request_payload"]["input"] == {"month": "2026-08"}
    assert request["request_payload"]["permission_key"] == "accounting.write"
    # Nothing was locked by the agent.
    assert await _august_status(db) in (None, "open")

    # A person approves; it runs as them, and only then is August locked.
    await db.execute(text("UPDATE amoeba.approval_requests SET status = 'approved' WHERE id = :id"), {"id": request["id"]})
    outcome = await executor.execute_approved(
        db, business_id=BUSINESS, approval_request_id=request["id"], decided_by_user_id=APPROVER
    )
    assert outcome["status"] == "locked"
    assert await _august_status(db) == "locked"
    locked_by = (await db.execute(text(
        "SELECT locked_by_user_id FROM amoeba.tax_periods WHERE business_id = :bid AND starts_on = '2026-08-01'"
    ), {"bid": BUSINESS})).scalar_one()
    assert locked_by == APPROVER


@pytest.mark.anyio
async def test_the_approver_needs_the_lock_permission(db) -> None:
    await _run(db, FakeClient(tool_call("close_checklist", {}), lock_only_if_clear, final("Waiting.")))
    [request] = await _approvals(db)
    await db.execute(text("UPDATE amoeba.approval_requests SET status = 'approved' WHERE id = :id"), {"id": request["id"]})

    with pytest.raises(ApplicationError) as refused:
        await executor.execute_approved(
            db, business_id=BUSINESS, approval_request_id=request["id"], decided_by_user_id=VIEWER
        )
    assert refused.value.status_code == 403
    assert await _august_status(db) in (None, "open")


@pytest.mark.anyio
async def test_a_period_that_is_not_clear_gets_no_lock_request(db, blocked) -> None:
    client = FakeClient(tool_call("close_checklist", {}), lock_only_if_clear)

    result = await _run(db, client)

    assert result["status"] == "completed"
    assert await _approvals(db) == []
    assert "Not ready to close" in result["output"]["text"]
    assert await _august_status(db) in (None, "open")


@pytest.mark.anyio
async def test_a_lock_approved_on_a_period_no_longer_clear_does_not_lock(db, clean_database) -> None:
    await _run(db, FakeClient(tool_call("close_checklist", {}), lock_only_if_clear, final("Waiting.")))
    [request] = await _approvals(db)
    # A draft bill lands in August while the request waits.
    await db.execute(text("""
        INSERT INTO amoeba.vendor_bills (business_id, vendor_id, bill_number, status, bill_date,
            currency, subtotal, total, amount_due)
        VALUES (:bid, :vendor, 'BILL-LATE', 'draft', '2026-08-30', 'USD', 5, 5, 5)
    """), {"bid": BUSINESS, "vendor": VENDOR})
    await db.execute(text("UPDATE amoeba.approval_requests SET status = 'approved' WHERE id = :id"), {"id": request["id"]})

    with pytest.raises(ApplicationError) as refused:
        await executor.execute_approved(
            db, business_id=BUSINESS, approval_request_id=request["id"], decided_by_user_id=APPROVER
        )
    assert refused.value.problem_type == "close-checklist-not-clear"
    assert await _august_status(db) in (None, "open")


# ── The period ────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_period_in_the_task_input_is_the_one_used(db) -> None:
    client = FakeClient(
        # The model asks for the wrong month: refused, nothing checked.
        tool_call("close_checklist", {"month": "2026-07"}),
        # With no month it gets the task's period.
        tool_call("close_checklist", {}, "toolu_2"),
        # And a lock for another month is refused when a person approves it.
        tool_call("close_request_period_lock", {"month": "2026-07"}, "toolu_3"),
        final("Done."),
    )

    await _run(db, client)

    refused = client.calls[1]["messages"][-1]["content"][0]
    assert refused.get("is_error") is True
    assert "close for 2026-08" in refused["content"]
    checklist = _last_tool_result(client.calls[2]["messages"])
    assert checklist["period"]["month"] == "2026-08"
    assert checklist["profit_and_loss"]["date_from"] == "2026-08-01"

    [request] = await _approvals(db)
    await db.execute(text("UPDATE amoeba.approval_requests SET status = 'approved' WHERE id = :id"), {"id": request["id"]})
    with pytest.raises(ApplicationError) as wrong_month:
        await executor.execute_approved(
            db, business_id=BUSINESS, approval_request_id=request["id"], decided_by_user_id=APPROVER
        )
    assert wrong_month.value.problem_type == "close-period-mismatch"
    july = (await db.execute(text(
        "SELECT status FROM amoeba.tax_periods WHERE business_id = :bid AND starts_on = '2026-07-01'"
    ), {"bid": BUSINESS})).scalar_one_or_none()
    assert july in (None, "open")


# ── Through the queue ─────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_end_to_end_through_the_task_queue(factory, monkeypatch) -> None:
    seen: list[tuple] = []
    original = close.build_checklist

    async def watched(session, **kwargs: Any) -> dict:
        seen.append(tuple((await session.execute(text(
            "SELECT current_user, current_setting('app.business_id', true)"
        ))).one()))
        return await original(session, **kwargs)

    monkeypatch.setattr(close, "build_checklist", watched)

    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        task_id = await agent_tasks.enqueue_task(
            session, business_id=BUSINESS, agent_key="month_end_close",
            title="Close the books for August 2026", input=dict(AUGUST),
            dedupe_key=agent_tasks.month_end_dedupe_key(date(2026, 8, 1)),
        )
        await session.commit()
    client = FakeClient(
        tool_call("close_checklist", {}),
        lock_only_if_clear,
        final("August is ready to close; the lock is waiting for your approval."),
    )

    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=5, client=client)

    assert outcome["completed"] == 1
    # The checklist ran as the app role, scoped to this business, never as the owner.
    assert seen and all(row == ("amoeba_app", str(BUSINESS)) for row in seen)
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        task = (await session.execute(text(
            "SELECT status, result, agent_run_id, approval_request_id FROM amoeba.agent_tasks WHERE id = :id"
        ), {"id": task_id})).mappings().one()
        run_output = store.from_json((await session.execute(text(
            "SELECT output FROM amoeba.agent_runs WHERE id = :id"
        ), {"id": task["agent_run_id"]})).scalar_one())
        [approval] = await _approvals(session)
        assert await _august_status(session) in (None, "open")

    assert task["status"] == "completed"
    assert task["approval_request_id"] == approval["id"]
    result = store.from_json(task["result"])
    report = result["output"]["close_report"]
    # The same report on the run, for the trace, and as the task result.
    assert run_output["close_report"] == report
    assert report["kind"] == "month_end_close"
    assert report["period"]["month"] == "2026-08"
    assert report["clear"] is True
    assert report["checklist_source"] == "agent"
    assert report["summary"].startswith("August is ready to close")
    assert report["lock_requested"] is True
    assert report["lock_approval_request_ids"] == [str(approval["id"])]
    assert Decimal(report["checklist"]["profit_and_loss"]["net_profit"]) == Decimal("1900")
    # The request reached the model as data, with the task's period.
    assert '"period_start": "2026-08-01"' in client.calls[0]["messages"][0]["content"]


@pytest.mark.anyio
async def test_the_report_is_built_even_if_the_model_never_reads_the_checklist(factory, clean_database) -> None:
    _add_blockers(clean_database)
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        task_id = await agent_tasks.enqueue_task(
            session, business_id=BUSINESS, agent_key="month_end_close",
            title="Close August", input=dict(AUGUST), dedupe_key="month-end:2026-08",
        )
        await session.commit()

    await agent_tasks.process_due_tasks(
        session_factory=factory, limit=5, client=FakeClient(final("I could not look."))
    )

    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        result = store.from_json((await session.execute(text(
            "SELECT result FROM amoeba.agent_tasks WHERE id = :id"
        ), {"id": task_id})).scalar_one())
        assert await _approvals(session) == []
    report = result["output"]["close_report"]
    assert report["checklist_source"] == "computed_after_run"
    assert report["clear"] is False
    assert report["lock_requested"] is False
    assert report["checklist"]["draft_documents"]["count"] == 2


@pytest.mark.anyio
async def test_another_business_sees_none_of_it(factory) -> None:
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        await _run(session, FakeClient(tool_call("close_checklist", {}), lock_only_if_clear, final("Waiting.")))
        await session.commit()
    async with factory() as session:
        await _as_tenant(session, OTHER)
        runs = (await session.execute(text("SELECT count(*) FROM amoeba.agent_runs"))).scalar_one()
        approvals = (await session.execute(text("SELECT count(*) FROM amoeba.approval_requests"))).scalar_one()
        # And the other business's own checklist is empty, not ours.
        checklist = await close.build_checklist(
            session, business_id=OTHER, actor=Actor(kind="agent"), period=close.period_for_month("2026-08")
        )
    assert runs == 0 and approvals == 0
    assert Decimal(checklist["profit_and_loss"]["income_total"]) == Decimal("0")
    assert checklist["unreconciled_bank_accounts"]["count"] == 0
