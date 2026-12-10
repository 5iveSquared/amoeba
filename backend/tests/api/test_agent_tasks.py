"""The agent task queue: events enqueue work, the scheduler runs it.

The model is never called: runs either go through the real runner with a
scripted client, or `runner.run_agent` is replaced outright. What is under test
is the queue — that the same event is one task, that two workers never run one
task, that "not now" (paused, out of budget) is not "failed", that one task's
failure is its own, and that every business's work runs under that business's
tenant context and no other.

Per-business work asserts it ran as `amoeba_app` with the business set, and the
cross-tenant discovery asserts it ran as `amoeba_worker` — a test that quietly
ran as the table owner would pass with RLS switched off.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database
from amoeba_api.main import create_app
from amoeba_api.services import agent_tasks, gmail_classifier, reconciliation
from amoeba_api.services.agent_runtime import runner, system_agents
from amoeba_api.services.agent_runtime.store import AgentPaused, from_json

BUSINESS = UUID("10000000-0000-0000-0000-0000000000c1")
OTHER = UUID("10000000-0000-0000-0000-0000000000c2")
NEWCO = UUID("10000000-0000-0000-0000-0000000000c3")
ADMIN = UUID("40000000-0000-0000-0000-0000000000c4")
MEMBER = UUID("40000000-0000-0000-0000-0000000000c5")
CUSTOMER = UUID("50000000-0000-0000-0000-0000000000c6")
BANK_LEDGER = UUID("60000000-0000-0000-0000-0000000000c7")
CHECKING = UUID("60000000-0000-0000-0000-0000000000c8")
SCHEDULER_TOKEN = "t" * 40
RUN_PATH = "/v1/scheduler/agent-tasks/run"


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
                "VALUES ('agents.configure','agents','high') ON CONFLICT (permission_key) DO NOTHING"
            )
            for bid, name, created in (
                (BUSINESS, "Queue Co", "2025-01-01T00:00:00Z"),
                (OTHER, "Other Co", "2025-01-01T00:00:00Z"),
                (NEWCO, "New Co", None),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, created_at) "
                    "VALUES (%s,%s,%s,%s, COALESCE(%s::timestamptz, now()))",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-"), created),
                )
            admin_role, member_role = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high'), (%s,%s,'viewer','Viewer','low')",
                (admin_role, BUSINESS, member_role, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = 'agents.configure'",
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
            cursor.execute(
                "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                "VALUES (%s,%s,'organization','Late Payer')",
                (CUSTOMER, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, name, account_type, normal_balance) "
                "VALUES (%s,%s,'1100','Checking','asset_cash','debit')",
                (BANK_LEDGER, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, currency, ledger_account_id) "
                "VALUES (%s,%s,'Checking','USD',%s)",
                (CHECKING, BUSINESS, BANK_LEDGER),
            )


@pytest.fixture()
async def factory(clean_database) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


async def _as_tenant(session: AsyncSession, business_id: UUID) -> None:
    await session.execute(
        text("SELECT set_config('app.business_id', :b, true)"), {"b": str(business_id)}
    )
    await session.execute(text("SET LOCAL ROLE amoeba_app"))
    # `SET LOCAL` outside a transaction is a silent no-op; prove it took.
    assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"


async def _enqueue(factory, business_id: UUID = BUSINESS, **overrides: Any) -> UUID | None:
    fields = {
        "agent_key": "accounting",
        "title": "Look at the books",
        "input": {"why": "test"},
        "dedupe_key": f"test:{uuid4()}",
    } | overrides
    async with factory() as session:
        await _as_tenant(session, business_id)
        task_id = await agent_tasks.enqueue_task(session, business_id=business_id, **fields)
        await session.commit()
    return task_id


def _decoded(row: Any) -> dict:
    # asyncpg hands jsonb back as text.
    return {
        key: from_json(value) if key in ("input", "result") else value
        for key, value in dict(row).items()
    }


async def _task(factory, task_id: UUID, business_id: UUID = BUSINESS) -> dict:
    async with factory() as session:
        await _as_tenant(session, business_id)
        row = (await session.execute(text(
            "SELECT * FROM amoeba.agent_tasks WHERE id = :id"
        ), {"id": task_id})).mappings().one()
        return _decoded(row)


async def _tasks(factory, business_id: UUID = BUSINESS) -> list[dict]:
    async with factory() as session:
        await _as_tenant(session, business_id)
        rows = (await session.execute(text(
            "SELECT * FROM amoeba.agent_tasks ORDER BY created_at, id"
        ))).mappings().all()
        return [_decoded(row) for row in rows]


async def _make_due(factory, task_id: UUID, business_id: UUID = BUSINESS) -> None:
    async with factory() as session:
        await _as_tenant(session, business_id)
        await session.execute(text(
            "UPDATE amoeba.agent_tasks SET next_attempt_at = now() - interval '1 second' WHERE id = :id"
        ), {"id": task_id})
        await session.commit()


async def _ensure_agents(factory, business_id: UUID = BUSINESS) -> None:
    async with factory() as session:
        await _as_tenant(session, business_id)
        await system_agents.ensure_system_agents(session, business_id=business_id)
        await session.commit()


def _completed_run(**extra: Any) -> dict:
    return {"run_id": None, "status": "completed", "output": {"text": "ok"}, "cost_amount": Decimal("0")} | extra


class FakeClient:
    def __init__(self, *responses: Any) -> None:
        self.calls: list[dict] = []
        self._responses = list(responses)
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("the model was called more times than scripted")
        return self._responses.pop(0)


def _final(text_out: str = "Done.") -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="end_turn",
        usage=SimpleNamespace(
            input_tokens=100, output_tokens=10, cache_creation_input_tokens=0, cache_read_input_tokens=0
        ),
        content=[SimpleNamespace(type="text", text=text_out)],
    )


# ── Enqueueing ────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_same_event_is_one_task(factory) -> None:
    first = await _enqueue(factory, dedupe_key="evt:1")
    second = await _enqueue(factory, dedupe_key="evt:1", title="Again")

    assert first is not None
    assert second is None
    tasks = await _tasks(factory)
    assert len(tasks) == 1
    assert tasks[0]["status"] == "queued"
    assert tasks[0]["title"] == "Look at the books"
    assert tasks[0]["agent_id"] is None  # filled in when it runs
    # Different agent, same key: a different piece of work.
    assert await _enqueue(factory, dedupe_key="evt:1", agent_key="collections") is not None


@pytest.mark.anyio
async def test_an_event_hook_can_never_break_the_caller(factory) -> None:
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        # A write for another business is refused by RLS inside the savepoint…
        refused = await agent_tasks.enqueue_from_event(
            session, business_id=OTHER, agent_key="collections", title="x",
            input={}, dedupe_key="evt:cross",
        )
        # …and the caller's transaction carries on as if nothing happened.
        assert refused is None
        assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
        accepted = await agent_tasks.enqueue_from_event(
            session, business_id=BUSINESS, agent_key="collections", title="x",
            input={}, dedupe_key="evt:ok",
        )
        assert accepted is not None
        await session.commit()
    assert [t["dedupe_key"] for t in await _tasks(factory, OTHER)] == []


# ── Claiming ──────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_two_workers_never_claim_the_same_task(factory) -> None:
    first_id = await _enqueue(factory, dedupe_key="evt:a")
    second_id = await _enqueue(factory, dedupe_key="evt:b")

    async with factory() as one, factory() as two:
        await _as_tenant(one, BUSINESS)
        await _as_tenant(two, BUSINESS)
        claimed_one = await agent_tasks.claim_next(one, business_id=BUSINESS)
        # `one` still holds its row lock: `two` skips it rather than waiting.
        claimed_two = await agent_tasks.claim_next(two, business_id=BUSINESS)
        assert claimed_one is not None and claimed_two is not None
        assert {claimed_one["id"], claimed_two["id"]} == {first_id, second_id}
        # Nothing is left for a third claim in either session.
        assert await agent_tasks.claim_next(two, business_id=BUSINESS) is None
        await one.commit()
        await two.commit()

    async with factory() as three:
        await _as_tenant(three, BUSINESS)
        # Committed as running: still not claimable.
        assert await agent_tasks.claim_next(three, business_id=BUSINESS) is None
    for task_id in (first_id, second_id):
        task = await _task(factory, task_id)
        assert task["status"] == "running"
        assert task["attempts"] == 1


@pytest.mark.anyio
async def test_a_stale_running_task_is_reclaimed(factory) -> None:
    task_id = await _enqueue(factory)
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        await agent_tasks.claim_next(session, business_id=BUSINESS)
        await session.commit()
    async with factory() as session:
        # As the owner, with the trigger that stamps `updated_at` held off, so
        # the row can be made to look abandoned.
        await session.execute(text("ALTER TABLE amoeba.agent_tasks DISABLE TRIGGER agent_tasks_set_updated_at"))
        await session.execute(text(
            "UPDATE amoeba.agent_tasks SET updated_at = now() - interval '2 hours' WHERE id = :id"
        ), {"id": task_id})
        await session.execute(text("ALTER TABLE amoeba.agent_tasks ENABLE TRIGGER agent_tasks_set_updated_at"))
        await session.commit()
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        again = await agent_tasks.claim_next(session, business_id=BUSINESS)
        await session.commit()
    assert again is not None and again["id"] == task_id
    assert again["attempts"] == 2


# ── Running ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_task_runs_through_the_runtime_and_records_the_run(factory) -> None:
    task_id = await _enqueue(factory, title="Check the review queue", input={"focus": "review"})
    client = FakeClient(_final("All clear."))

    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10, client=client)

    assert outcome["completed"] == 1 and outcome["processed"] == 1
    task = await _task(factory, task_id)
    assert task["status"] == "completed"
    assert task["agent_run_id"] is not None
    assert task["agent_id"] is not None
    assert task["completed_at"] is not None
    assert task["result"]["status"] == "completed"
    assert task["result"]["output"]["text"] == "All clear."
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        run = (await session.execute(text(
            "SELECT trigger_type, input, agent_id FROM amoeba.agent_runs WHERE id = :id"
        ), {"id": task["agent_run_id"]})).mappings().one()
    assert run["trigger_type"] == "task"
    assert run["agent_id"] == task["agent_id"]
    run_input = from_json(run["input"])
    assert run_input["acting_user_id"] is None
    assert run_input["request"]["focus"] == "review"
    assert run_input["request"]["agent_task_id"] == str(task_id)
    # The request reached the model as data, inside the request block.
    assert "Check the review queue" in client.calls[0]["messages"][0]["content"]


@pytest.mark.anyio
async def test_a_paused_agent_leaves_the_task_waiting_not_failed(factory) -> None:
    await _ensure_agents(factory)
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        await session.execute(text(
            "UPDATE amoeba.agents SET status = 'paused' WHERE business_id = :bid AND agent_key = 'accounting'"
        ), {"bid": BUSINESS})
        await session.commit()
    task_id = await _enqueue(factory)
    client = FakeClient()

    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10, client=client)

    assert outcome["waiting"] == 1
    task = await _task(factory, task_id)
    assert task["status"] == "waiting"
    assert task["attempts"] == 0  # "not now" spends no attempt
    assert "paused" in task["last_error"]
    assert task["next_attempt_at"] > datetime.now(UTC) + timedelta(minutes=30)
    assert client.calls == []
    # Not due yet: a second pass leaves it alone.
    again = await agent_tasks.process_due_tasks(session_factory=factory, limit=10, client=client)
    assert again["processed"] == 0

    # Resumed and due again, it runs.
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        await session.execute(text(
            "UPDATE amoeba.agents SET status = 'active' WHERE business_id = :bid AND agent_key = 'accounting'"
        ), {"bid": BUSINESS})
        await session.commit()
    await _make_due(factory, task_id)
    resumed = await agent_tasks.process_due_tasks(
        session_factory=factory, limit=10, client=FakeClient(_final())
    )
    assert resumed["completed"] == 1
    assert (await _task(factory, task_id))["status"] == "completed"


@pytest.mark.anyio
async def test_paused_mid_flight_is_waiting_too(factory, monkeypatch) -> None:
    task_id = await _enqueue(factory)

    async def paused(*args: Any, **kwargs: Any) -> dict:
        raise AgentPaused("accounting")

    monkeypatch.setattr(runner, "run_agent", paused)
    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10)

    assert outcome["waiting"] == 1
    task = await _task(factory, task_id)
    assert task["status"] == "waiting" and task["attempts"] == 0


@pytest.mark.anyio
async def test_a_spent_budget_leaves_the_task_waiting(factory) -> None:
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        await session.execute(text(
            "INSERT INTO amoeba.ai_budgets (business_id, monthly_cap) VALUES (:bid, 0)"
        ), {"bid": BUSINESS})
        await session.commit()
    task_id = await _enqueue(factory)
    client = FakeClient()

    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10, client=client)

    assert outcome["waiting"] == 1
    task = await _task(factory, task_id)
    assert task["status"] == "waiting"
    assert task["attempts"] == 0
    assert "budget" in task["last_error"]
    assert client.calls == []


@pytest.mark.anyio
async def test_an_unregistered_agent_is_skipped_then_revived_once_it_exists(factory, monkeypatch) -> None:
    task_id = await _enqueue(factory, agent_key="not_built_yet", dedupe_key="future-event:x")

    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10, client=FakeClient())

    assert outcome["skipped"] == 1
    task = await _task(factory, task_id)
    assert task["status"] == "skipped"
    assert "not_built_yet" in task["last_error"]
    assert task["completed_at"] is not None
    # While the agent does not exist, the same event stays skipped.
    assert await _enqueue(factory, agent_key="not_built_yet", dedupe_key="future-event:x") is None

    # Wave 3 registers the agent: the same event is queued again, same row.
    registered = agent_tasks._registered_agent_keys()
    monkeypatch.setattr(agent_tasks, "_registered_agent_keys", lambda: registered | {"not_built_yet"})
    revived = await _enqueue(factory, agent_key="not_built_yet", dedupe_key="future-event:x")
    assert revived == task_id
    task = await _task(factory, task_id)
    assert task["status"] == "queued" and task["attempts"] == 0 and task["last_error"] is None


@pytest.mark.anyio
async def test_errors_retry_with_backoff_then_fail(factory, monkeypatch) -> None:
    task_id = await _enqueue(factory)

    async def broken(*args: Any, **kwargs: Any) -> dict:
        raise RuntimeError("model provider fell over")

    monkeypatch.setattr(runner, "run_agent", broken)
    delays: list[timedelta] = []
    for attempt in range(1, agent_tasks.MAX_ATTEMPTS + 1):
        before = datetime.now(UTC)
        outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10)
        task = await _task(factory, task_id)
        assert task["attempts"] == attempt
        assert "model provider fell over" in task["last_error"]
        if attempt < agent_tasks.MAX_ATTEMPTS:
            assert outcome["retrying"] == 1
            assert task["status"] == "queued"
            delays.append(task["next_attempt_at"] - before)
            await _make_due(factory, task_id)
        else:
            assert outcome["failed"] == 1
            assert task["status"] == "failed"
            assert task["next_attempt_at"] is None
            assert task["completed_at"] is not None

    # Exponential: each wait roughly doubles the last.
    for expected, actual in zip(
        (agent_tasks.retry_delay(n) for n in range(1, agent_tasks.MAX_ATTEMPTS)), delays, strict=True
    ):
        assert expected - timedelta(seconds=5) <= actual <= expected + timedelta(seconds=5)
    assert delays[1] > delays[0] * 1.9
    # A failed task is finished: nothing more runs.
    assert (await agent_tasks.process_due_tasks(session_factory=factory, limit=10))["processed"] == 0


@pytest.mark.anyio
async def test_a_run_that_ends_failed_is_retried_and_its_trace_kept(factory) -> None:
    task_id = await _enqueue(factory)

    class Unreachable(FakeClient):
        async def create(self, **kwargs: Any) -> Any:
            raise ConnectionError("provider unreachable")

    outcome = await agent_tasks.process_due_tasks(
        session_factory=factory, limit=10, client=Unreachable()
    )

    assert outcome["retrying"] == 1
    task = await _task(factory, task_id)
    assert task["status"] == "queued"
    assert task["attempts"] == 1
    assert "failed" in task["last_error"]
    # The failed run is still on record and linked, so the trace can be opened.
    assert task["agent_run_id"] is not None
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        status = (await session.execute(text(
            "SELECT status FROM amoeba.agent_runs WHERE id = :id"
        ), {"id": task["agent_run_id"]})).scalar_one()
    assert status == "failed"


@pytest.mark.anyio
async def test_one_failure_never_blocks_the_others(factory, monkeypatch) -> None:
    boom = await _enqueue(factory, title="boom")
    fine = await _enqueue(factory, title="fine")
    elsewhere = await _enqueue(factory, OTHER, title="elsewhere")
    seen: list[tuple[UUID, str, str]] = []

    async def selective(session, *, business_id, agent_key, trigger_type, input, acting_user_id, client=None):
        context = (await session.execute(text(
            "SELECT current_setting('app.business_id', true), current_user"
        ))).one()
        seen.append((business_id, context[0], context[1]))
        assert trigger_type == "task" and acting_user_id is None
        if input["title"] == "boom":
            raise RuntimeError("this one only")
        return _completed_run()

    monkeypatch.setattr(runner, "run_agent", selective)
    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10)

    assert outcome["processed"] == 3
    assert outcome["completed"] == 2 and outcome["retrying"] == 1
    assert (await _task(factory, boom))["status"] == "queued"
    assert (await _task(factory, fine))["status"] == "completed"
    assert (await _task(factory, elsewhere, OTHER))["status"] == "completed"
    # Every run happened under its own business, as amoeba_app.
    for business_id, setting, role in seen:
        assert setting == str(business_id)
        assert role == "amoeba_app"
    assert {business_id for business_id, _, _ in seen} == {BUSINESS, OTHER}


@pytest.mark.anyio
async def test_the_count_budget_is_respected(factory, monkeypatch) -> None:
    for n in range(3):
        await _enqueue(factory, title=f"t{n}")

    async def ok(*args: Any, **kwargs: Any) -> dict:
        return _completed_run()

    monkeypatch.setattr(runner, "run_agent", ok)
    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=2)

    assert outcome["processed"] == 2 and outcome["stopped"] == "limit"
    assert sorted(t["status"] for t in await _tasks(factory)) == ["completed", "completed", "queued"]


# ── Tenancy ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_tasks_are_tenant_rows(factory) -> None:
    await _enqueue(factory, BUSINESS, title="mine")
    await _enqueue(factory, OTHER, title="theirs")

    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        page = await agent_tasks.list_tasks(
            session, business_id=BUSINESS, status=None, agent_key=None, before=None, limit=None
        )
        visible = (await session.execute(text("SELECT title FROM amoeba.agent_tasks"))).scalars().all()
    assert [item["title"] for item in page["items"]] == ["mine"]
    assert visible == ["mine"]


@pytest.mark.anyio
async def test_discovery_sees_only_business_ids_and_only_as_the_worker(factory) -> None:
    await _enqueue(factory, BUSINESS)
    await _enqueue(factory, OTHER)

    async with factory() as session:
        await session.execute(text("RESET app.business_id"))
        await session.execute(text("SET LOCAL ROLE amoeba_worker"))
        assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_worker"
        # The table itself stays closed to a worker with no business set…
        assert (await session.execute(text("SELECT count(*) FROM amoeba.agent_tasks"))).scalar_one() == 0
        # …while the discovery function answers "who has work", and only that.
        due = set((await session.execute(text(
            "SELECT business_id FROM amoeba.agent_task_due_businesses(now() - interval '1 hour', 10)"
        ))).scalars().all())
        swept = set((await session.execute(text(
            "SELECT business_id FROM amoeba.agent_task_sweep_businesses()"
        ))).scalars().all())
    assert due == {BUSINESS, OTHER}
    assert swept == {BUSINESS, OTHER, NEWCO}

    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        with pytest.raises(Exception, match="permission denied"):
            await session.execute(text("SELECT * FROM amoeba.agent_task_sweep_businesses()"))


# ── Event sources ─────────────────────────────────────────────────────────────


async def _insert_invoice(
    factory, *, number: str, due: date, status: str = "posted", amount_due: str = "120.00"
) -> UUID:
    invoice_id = uuid4()
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        await session.execute(text("""
            INSERT INTO amoeba.invoices (
                id, business_id, invoice_number, customer_id, status, issue_date, due_date,
                currency, total, amount_due
            ) VALUES (:id, :bid, :number, :customer, :status, :due, :due, 'USD', :amount, :amount)
        """), {
            "id": invoice_id, "bid": BUSINESS, "number": number, "customer": CUSTOMER,
            "status": status, "due": due, "amount": Decimal(amount_due),
        })
        await session.commit()
    return invoice_id


def _local_today() -> date:
    return datetime.now(ZoneInfo("America/New_York")).date()


@pytest.mark.anyio
async def test_overdue_invoices_enqueue_collections_once(factory) -> None:
    today = _local_today()
    overdue = await _insert_invoice(factory, number="INV-1", due=today - timedelta(days=3))
    await _insert_invoice(factory, number="INV-2", due=today + timedelta(days=3))
    await _insert_invoice(factory, number="INV-3", due=today - timedelta(days=3), status="paid", amount_due="0")
    await _insert_invoice(factory, number="INV-4", due=today - timedelta(days=3), status="draft")

    for _ in range(2):
        async with factory() as session:
            await _as_tenant(session, BUSINESS)
            await agent_tasks.sweep_overdue_invoices(session, business_id=BUSINESS)
            await session.commit()

    tasks = [t for t in await _tasks(factory) if t["agent_key"] == "collections"]
    assert len(tasks) == 1
    assert tasks[0]["dedupe_key"] == f"invoice-overdue:{overdue}:{(today - timedelta(days=3)).isoformat()}"
    assert tasks[0]["input"]["invoice_number"] == "INV-1"
    assert tasks[0]["input"]["amount_due"] == "120.000000"  # money as a string, never a float


@pytest.mark.anyio
async def test_month_end_enqueues_the_close_once_for_the_month_just_ended(factory) -> None:
    for _ in range(2):
        for business_id in (BUSINESS, NEWCO):
            async with factory() as session:
                await _as_tenant(session, business_id)
                await agent_tasks.sweep_month_end(session, business_id=business_id)
                await session.commit()

    first_of_month = _local_today().replace(day=1)
    last_month = (first_of_month - timedelta(days=1)).replace(day=1)
    tasks = [t for t in await _tasks(factory) if t["agent_key"] == "month_end_close"]
    assert len(tasks) == 1
    assert tasks[0]["dedupe_key"] == f"month-end:{last_month:%Y-%m}"
    assert tasks[0]["input"]["period_start"] == last_month.isoformat()
    assert tasks[0]["input"]["period_end"] == (first_of_month - timedelta(days=1)).isoformat()
    # A business set up this month has no previous month to close.
    assert [t for t in await _tasks(factory, NEWCO) if t["agent_key"] == "month_end_close"] == []


@pytest.mark.anyio
async def test_run_sweeps_covers_every_business(factory) -> None:
    await _insert_invoice(factory, number="INV-9", due=_local_today() - timedelta(days=1))

    first = await agent_tasks.run_sweeps(session_factory=factory)
    second = await agent_tasks.run_sweeps(session_factory=factory)

    assert first["businesses"] == 3 and first["errors"] == []
    assert first["overdue_invoices"] == 1
    assert first["month_end"] == 2  # BUSINESS and OTHER; NEWCO is too new
    assert second["overdue_invoices"] == 0 and second["month_end"] == 0


async def _insert_inbox_item(factory, *, classification: str) -> UUID:
    item_id = uuid4()
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        await session.execute(text("""
            INSERT INTO amoeba.email_inbox_items (
                id, business_id, gmail_message_id, sender_email, subject, classification,
                extracted_vendor, extracted_amount, extracted_currency, extracted_due_date
            ) VALUES (
                :id, :bid, :mid, 'billing@vendor.test', 'Your bill', :classification,
                'Vendor Ltd', 42.50, 'USD', '2026-10-01'
            )
        """), {"id": item_id, "bid": BUSINESS, "mid": f"m-{item_id}", "classification": classification})
        await session.commit()
    return item_id


@pytest.mark.anyio
async def test_approving_a_bill_from_the_inbox_enqueues_the_ap_clerk_once(factory) -> None:
    bill = await _insert_inbox_item(factory, classification="bill")
    invoice_email = await _insert_inbox_item(factory, classification="invoice")

    for item_id in (bill, invoice_email):
        async with factory() as session:
            await _as_tenant(session, BUSINESS)
            item = await gmail_classifier.approve_item(
                session, business_id=BUSINESS, item_id=item_id, profile_id=ADMIN, overrides={}
            )
            # A replayed event (a retried hook) is still one task.
            await agent_tasks.enqueue_bill_approved(session, business_id=BUSINESS, item=item)
            await session.commit()

    tasks = [t for t in await _tasks(factory) if t["agent_key"] == "ap_clerk"]
    assert len(tasks) == 1
    assert tasks[0]["dedupe_key"] == f"inbox-item:{bill}"
    assert tasks[0]["input"]["amount"] == "42.500000"
    assert tasks[0]["input"]["vendor"] == "Vendor Ltd"


@pytest.mark.anyio
async def test_importing_bank_transactions_enqueues_one_task_per_batch(factory) -> None:
    rows = [
        {"transaction_date": "2026-09-01", "amount": "-12.00", "description": "Coffee"},
        {"transaction_date": "2026-09-02", "amount": "250.00", "description": "Deposit"},
    ]
    results = []
    for _ in range(2):
        async with factory() as session:
            await _as_tenant(session, BUSINESS)
            results.append(await reconciliation.import_statement_rows(
                session, business_id=BUSINESS, bank_account_id=CHECKING, rows=rows
            ))
            await session.commit()

    assert [r["imported"] for r in results] == [2, 0]
    tasks = [t for t in await _tasks(factory) if t["agent_key"] == "ap_clerk"]
    assert len(tasks) == 1
    assert tasks[0]["dedupe_key"].startswith(f"bank-import:{CHECKING}:")
    assert tasks[0]["input"]["imported"] == 2
    assert tasks[0]["input"]["from_date"] == "2026-09-01"
    assert tasks[0]["input"]["to_date"] == "2026-09-02"


# ── HTTP ──────────────────────────────────────────────────────────────────────


class _Caller:
    profile_id = ADMIN


def _principal() -> Principal:
    return Principal(profile_id=_Caller.profile_id, auth_user_id=_Caller.profile_id, email=None, display_name="T")


@pytest.fixture()
def http(clean_database) -> Iterator[TestClient]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        google_scheduler_token=SCHEDULER_TOKEN,
    ))
    app.dependency_overrides[get_principal] = _principal
    app.dependency_overrides[get_database] = lambda: Database.from_engine(engine)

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
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _seed_task(clean_database, *, business_id: UUID = BUSINESS, status: str = "queued", title: str = "t") -> UUID:
    task_id = uuid4()
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.agent_tasks (id, business_id, agent_key, title, dedupe_key, status) "
                "VALUES (%s,%s,'collections',%s,%s,%s)",
                (task_id, business_id, title, f"seed:{task_id}", status),
            )
    return task_id


def test_members_list_tasks_and_filter_them(http, clean_database) -> None:
    _seed_task(clean_database, title="queued one")
    _seed_task(clean_database, status="failed", title="failed one")
    _seed_task(clean_database, business_id=OTHER, title="not ours")
    _Caller.profile_id = MEMBER

    response = http.get(f"/v1/businesses/{BUSINESS}/agent-tasks")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert {item["title"] for item in data["items"]} == {"queued one", "failed one"}
    assert data["can_cancel"] is False

    failed = http.get(f"/v1/businesses/{BUSINESS}/agent-tasks?status=failed").json()["data"]
    assert [item["title"] for item in failed["items"]] == ["failed one"]
    assert http.get(f"/v1/businesses/{BUSINESS}/agent-tasks?status=bogus").status_code == 422
    # Not a member of OTHER.
    assert http.get(f"/v1/businesses/{OTHER}/agent-tasks").status_code == 404


def test_cancel_needs_agents_configure_and_is_audited(http, clean_database) -> None:
    task_id = _seed_task(clean_database)
    url = f"/v1/businesses/{BUSINESS}/agent-tasks/{task_id}/cancel"

    _Caller.profile_id = MEMBER
    assert http.post(url).status_code == 403

    _Caller.profile_id = ADMIN
    response = http.post(url)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "cancelled"
    assert http.post(url).status_code == 409  # already cancelled

    running = _seed_task(clean_database, status="running")
    assert http.post(f"/v1/businesses/{BUSINESS}/agent-tasks/{running}/cancel").status_code == 409
    assert http.post(f"/v1/businesses/{BUSINESS}/agent-tasks/{uuid4()}/cancel").status_code == 404
    # Another business's task is invisible, not forbidden.
    theirs = _seed_task(clean_database, business_id=OTHER)
    assert http.post(f"/v1/businesses/{BUSINESS}/agent-tasks/{theirs}/cancel").status_code == 404

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT action_key, actor_user_id, before_state->>'status', after_state->>'status' "
            "FROM amoeba.audit_events WHERE resource_id = %s",
            (task_id,),
        )
        assert cursor.fetchall() == [("agent_task.cancelled", ADMIN, "queued", "cancelled")]


def test_the_scheduler_route_refuses_without_the_token(http) -> None:
    assert http.post(RUN_PATH).status_code == 401
    assert http.post(RUN_PATH, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert http.post(RUN_PATH, headers={"Authorization": f"Basic {SCHEDULER_TOKEN}"}).status_code == 401


def test_the_scheduler_route_fails_closed_when_unconfigured() -> None:
    app = create_app(Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused"))
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(RUN_PATH, headers={"Authorization": "Bearer "})
    assert response.status_code == 503
    assert response.json()["type"].endswith("/scheduler-not-configured")


def test_the_scheduler_route_sweeps_then_runs(http, clean_database) -> None:
    response = http.post(RUN_PATH, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["sweeps"]["businesses"] == 3
    assert data["sweeps"]["month_end"] == 2
    # month_end_close exists, but this deployment has no model key: both wait
    # (no attempt spent) rather than fail.
    assert data["tasks"]["waiting"] == 2, data["tasks"]
    with clean_database.cursor() as cursor:
        cursor.execute("SELECT agent_key, status, attempts FROM amoeba.agent_tasks ORDER BY business_id")
        assert cursor.fetchall() == [("month_end_close", "waiting", 0), ("month_end_close", "waiting", 0)]


# ── Per-business switch ───────────────────────────────────────────────────────


def _agents_off(connection, business_id: UUID) -> None:
    with connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.business_settings (business_id, namespace, settings) "
            "VALUES (%s, 'automation', '{\"inhouse_agents\": false}'::jsonb)",
            (business_id,),
        )


@pytest.mark.anyio
async def test_a_business_with_inhouse_agents_off_is_not_swept(factory, clean_database) -> None:
    """Where Claude drafts through the connector, Amoeba's own agents must not
    queue work alongside it: no overdue-invoice or month-end tasks are made."""
    await _insert_invoice(factory, number="INV-9", due=_local_today() - timedelta(days=1))
    _agents_off(clean_database, BUSINESS)

    outcome = await agent_tasks.run_sweeps(session_factory=factory)

    assert outcome["errors"] == []
    assert outcome["overdue_invoices"] == 0
    assert outcome["month_end"] == 1  # OTHER only; NEWCO is too new
    assert await _tasks(factory, BUSINESS) == []


@pytest.mark.anyio
async def test_a_business_with_inhouse_agents_off_runs_no_tasks(
    factory, clean_database, monkeypatch
) -> None:
    """A task already queued (from an approval or an import) waits rather than
    runs; the other businesses' tasks still run."""
    held = await _enqueue(factory, title="held")
    elsewhere = await _enqueue(factory, OTHER, title="elsewhere")
    _agents_off(clean_database, BUSINESS)
    ran: list[UUID] = []

    async def ok(session, *, business_id, **kwargs: Any) -> dict:
        ran.append(business_id)
        return _completed_run()

    monkeypatch.setattr(runner, "run_agent", ok)
    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10)

    assert ran == [OTHER]
    assert outcome["processed"] == 1
    assert (await _task(factory, held))["status"] == "queued"
    assert (await _task(factory, held))["attempts"] == 0
    assert (await _task(factory, elsewhere, OTHER))["status"] == "completed"
