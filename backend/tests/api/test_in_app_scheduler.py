"""Amoeba running its own schedule, in-process.

The feature exists because of a silence: this deployment never had a single
Cloud Scheduler job, so `POST /v1/connectors/gmail/scan-all` had never once
been called, Gmail stopped pulling bills for forty days and 237 messages piled
up — and a self-hoster with no Google Cloud gets the same silence with no way
out of it. So the app can now drive the four scheduled jobs itself.

What these tests are mostly about is the two ways an in-process scheduler can
be worse than no scheduler:

* **Doing a thing twice.** Payment reminders go to real customers, so two
  instances must never run the same sweep. The lock here is a real PostgreSQL
  advisory lock taken against the test database by two separate engines, not a
  stand-in, because an exactly-once claim that is only tested against a fake is
  not tested.
* **Claiming to have run.** A heartbeat written by the loop has to be the same
  row the HTTP path writes, or the Automations screen learns to lie in a second
  dialect. One test compares the two rows field by field.

Nothing here reaches Gmail, Anthropic or the network: the four jobs' service
functions are replaced with fakes, which also means the shared bodies in
`services/scheduled_work.py` — the route's own code — are what runs.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.core.config import Environment, Settings
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database
from amoeba_api.main import create_app
from amoeba_api.services import (
    agent_tasks,
    automations,
    deployment_settings,
    gmail_auth,
    gmail_classifier,
    gmail_sender,
    in_app_scheduler,
    scheduled_jobs,
)
from amoeba_api.services.in_app_scheduler import InAppScheduler
from amoeba_api.services.secrets import encrypt_token_sql_positional

BUSINESS = UUID("12000000-0000-0000-0000-0000000000b1")
ADMIN = UUID("45000000-0000-0000-0000-0000000000b3")
SCHEDULER_TOKEN = "s" * 40
ENCRYPTION_KEY = "k" * 48
SCAN_JOB = scheduled_jobs.job("gmail_scan_all")
TASKS_JOB = scheduled_jobs.job("agent_tasks_run")
REMINDERS_JOB = scheduled_jobs.job("gmail_send_reminders")
WATCHES_JOB = scheduled_jobs.job("gmail_renew_watches")
SCAN_PATH = "/v1/connectors/gmail/scan-all"


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _settings(**overrides: Any) -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        token_encryption_key=ENCRYPTION_KEY,
        **overrides,
    )


def _seed(connection) -> None:
    """One business with one member, and nothing automated yet."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                "VALUES (%s,'Tick Co LLC','Tick Co','tick-co')",
                (BUSINESS,),
            )
            role_id = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high')",
                (role_id, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                "VALUES (%s,%s,'Ada Owner','active')",
                (ADMIN, ADMIN),
            )
            membership_id = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                "VALUES (%s,%s,%s,'active')",
                (membership_id, BUSINESS, ADMIN),
            )
            cursor.execute(
                "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                "VALUES (%s,%s,%s)",
                (BUSINESS, membership_id, role_id),
            )


def _store_setting(connection, key: str, value: str) -> None:
    """A row on `deployment_settings`, encrypted the way the app writes one."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.deployment_settings (key, value_encrypted) "
                f"VALUES (%s, {encrypt_token_sql_positional()}) "
                "ON CONFLICT (key) DO UPDATE SET value_encrypted = EXCLUDED.value_encrypted",
                (key, value, ENCRYPTION_KEY),
            )
    deployment_settings.invalidate()


def _seed_run(
    connection,
    *,
    job_key: str,
    finished_ago: timedelta | None = timedelta(minutes=1),
    ok: bool | None = True,
    request_id: str | None = "req_seeded",
    summary: dict | None = None,
) -> None:
    now = datetime.now(UTC)
    finished = None if finished_ago is None else now - finished_ago
    started = (finished or now) - timedelta(seconds=2)
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.scheduled_job_runs "
                "(job_key, started_at, finished_at, ok, summary, request_id) "
                "VALUES (%s,%s,%s,%s,%s::jsonb,%s)",
                (
                    job_key,
                    started,
                    finished,
                    None if finished is None else ok,
                    json.dumps(summary or {}),
                    request_id,
                ),
            )


def _summary(value: Any) -> dict:
    """A jsonb column as a dict. psycopg2 decodes it; asyncpg does not."""
    return json.loads(value) if isinstance(value, (str, bytes)) else (value or {})


def _runs(connection, job_key: str | None = None) -> list[dict]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT job_key, business_id, started_at, finished_at, ok, summary, error, request_id "
            "FROM amoeba.scheduled_job_runs "
            "WHERE (%s::text IS NULL OR job_key = %s) "
            "ORDER BY started_at, job_key",
            (job_key, job_key),
        )
        columns = [column.name for column in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


# ── Fakes for the four jobs ───────────────────────────────────────────────────


class _Jobs:
    """What each job did when it was asked, and what it should answer.

    The fakes stand in for the leaf service functions rather than for
    `scheduled_work`, so the bodies the routes run — worker context, commit,
    the partial-sweep warning — are exercised by the scheduler as well.
    """

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.scan_fails = False
        self.blocked: asyncio.Event | None = None
        self.entered: asyncio.Event | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def scan_all(session, settings):  # noqa: ANN001 - stand-in signature
            self.calls.append("gmail_scan_all")
            if self.entered is not None:
                self.entered.set()
            if self.blocked is not None:
                await self.blocked.wait()
            if self.scan_fails:
                raise RuntimeError("Gmail would not answer")
            return gmail_classifier.ScanAllOutcome(
                scanned=2, found=1, skipped=[], remaining=7
            )

        async def send_all(session, settings):  # noqa: ANN001 - stand-in signature
            self.calls.append("gmail_send_reminders")
            # Nothing is sent, and nothing may be: these go to real customers.
            return (
                gmail_sender.ReminderOutcome(sent=0, errors=[]),
                gmail_sender.ReminderOutcome(sent=0, errors=[]),
            )

        async def renew(session, settings):  # noqa: ANN001 - stand-in signature
            self.calls.append("gmail_renew_watches")
            return (0, [])

        async def sweeps(**_kwargs: Any) -> dict:
            self.calls.append("agent_tasks_run")
            return {"businesses": 1, "overdue_invoices": 0, "month_end": 0, "errors": []}

        async def due_tasks(**_kwargs: Any) -> dict:
            return {"processed": 0, "failed": 0, "errors": [], "counts": {}}

        monkeypatch.setattr(gmail_classifier, "scan_all_connections", scan_all)
        monkeypatch.setattr(gmail_sender, "send_all_reminders", send_all)
        monkeypatch.setattr(gmail_auth, "renew_expiring_watches", renew)
        async def push_configured(session, settings):  # noqa: ANN001 - stand-in signature
            return False

        monkeypatch.setattr(gmail_auth, "push_configured", push_configured)
        monkeypatch.setattr(agent_tasks, "run_sweeps", sweeps)
        monkeypatch.setattr(agent_tasks, "process_due_tasks", due_tasks)


@pytest.fixture()
def jobs(monkeypatch: pytest.MonkeyPatch) -> _Jobs:
    fakes = _Jobs()
    fakes.install(monkeypatch)
    return fakes


def _switch(connection, job_key: str, enabled: bool) -> None:
    with connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.scheduled_job_settings (job_key, enabled) VALUES (%s, %s) "
            "ON CONFLICT (job_key) DO UPDATE SET enabled = EXCLUDED.enabled",
            (job_key, enabled),
        )


@pytest.fixture()
def seeded(clean_database):
    _seed(clean_database)
    # Payment reminders are opt-in; these tests are about the schedule, so the
    # one job that defaults to off is switched on for them.
    _switch(clean_database, "gmail_send_reminders", True)
    deployment_settings.invalidate()
    yield clean_database
    deployment_settings.invalidate()


def _engine(connection):
    return create_async_engine(_async_url(connection), poolclass=NullPool)


def _scheduler(connection, **overrides: Any) -> tuple[InAppScheduler, Any]:
    """A scheduler for one "instance", with its own engine."""
    engine = _engine(connection)
    settings = _settings(**overrides)
    return InAppScheduler(database=Database.from_engine(engine), settings=settings), engine


# ── Off unless asked for ──────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_it_is_off_by_default_and_starts_nothing(seeded, jobs) -> None:
    """The default, and the state production stays in.

    Cloud Scheduler is cheaper where this deployment runs, so an in-process
    loop has to be asked for. Nothing is started, and nothing runs.
    """
    scheduler, engine = _scheduler(seeded)
    try:
        assert await scheduler.enabled() is False
        assert await scheduler.start() is False
        assert scheduler.running is False
        # Not "no rows because nothing was due": nothing was asked to run.
        assert jobs.calls == []
        assert _runs(seeded) == []
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_the_environment_switches_it_on_without_touching_the_database(
    seeded, jobs
) -> None:
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        assert await scheduler.enabled() is True
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_stored_setting_switches_it_on_when_the_environment_is_silent(
    seeded, jobs
) -> None:
    """The self-hoster's path: the switch on the Setup screen, not a redeploy."""
    scheduler, engine = _scheduler(seeded)
    try:
        assert await scheduler.enabled() is False
        _store_setting(seeded, deployment_settings.IN_APP_SCHEDULER, "on")
        assert await scheduler.enabled() is True
        _store_setting(seeded, deployment_settings.IN_APP_SCHEDULER, "off")
        assert await scheduler.enabled() is False
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_the_environment_beats_a_stored_value(seeded, jobs) -> None:
    """An operator who switched this off in the environment stays switched off."""
    _store_setting(seeded, deployment_settings.IN_APP_SCHEDULER, "on")
    scheduler, engine = _scheduler(seeded, in_app_scheduler=False)
    try:
        assert await scheduler.enabled() is False
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_blank_environment_variable_leaves_the_database_in_charge(
    seeded, jobs
) -> None:
    """`.env.example` ships every optional variable as an empty line.

    So a blank `AMOEBA_IN_APP_SCHEDULER=` has to mean "nobody said" rather than
    "off" — otherwise copying the example file would pin the switch shut and
    the Setup screen could never reach it.
    """
    _store_setting(seeded, deployment_settings.IN_APP_SCHEDULER, "on")
    scheduler, engine = _scheduler(seeded, in_app_scheduler="")
    try:
        assert scheduler._settings.in_app_scheduler is None
        assert await scheduler.enabled() is True
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_an_unreachable_database_leaves_the_scheduler_off(jobs) -> None:
    """Unreadable is off, not "probably on".

    The thing this switch turns on emails real customers, so a value nobody can
    read must not be taken as permission to start sending.
    """
    settings = _settings()
    engine = create_async_engine(
        "postgresql+asyncpg://nobody@127.0.0.1:1/none", poolclass=NullPool
    )
    scheduler = InAppScheduler(database=Database.from_engine(engine), settings=settings)
    try:
        assert await scheduler.enabled() is False
        assert await scheduler.start() is False
    finally:
        await engine.dispose()


# ── What a tick does ──────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_tick_runs_every_job_that_is_due_and_records_each_one(seeded, jobs) -> None:
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        await scheduler._tick()

        assert sorted(jobs.calls) == sorted(job.key for job in scheduled_jobs.SCHEDULED_JOBS)
        rows = {row["job_key"]: row for row in _runs(seeded)}
        assert set(rows) == {job.key for job in scheduled_jobs.SCHEDULED_JOBS}
        for key, row in rows.items():
            assert row["ok"] is True, key
            assert row["error"] is None
            # Deployment-wide, exactly as the HTTP path writes it: one tick
            # sweeps every tenant, so the row names no business.
            assert row["business_id"] is None
            assert row["finished_at"] >= row["started_at"]
        assert _summary(rows["gmail_scan_all"]["summary"]) == {
            "scanned": 2,
            "found": 1,
            "skipped": 0,
            "remaining": 7,
        }
        assert _summary(rows["agent_tasks_run"]["summary"])["sweeps.businesses"] == 1
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_job_does_not_run_again_until_its_cadence_has_passed(seeded, jobs) -> None:
    """Due is read from the heartbeat, which is what makes restarts safe.

    An in-memory timer would re-send a day of payment reminders on every
    deploy; this one asks the table when the job last finished.
    """
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        await scheduler._tick()
        assert len(jobs.calls) == 4

        await scheduler._tick()
        assert len(jobs.calls) == 4, "nothing was due a moment later"

        # Move the fifteen-minute jobs' last run back past their cadence; the
        # daily pair stays where it is.
        with seeded:
            with seeded.cursor() as cursor:
                cursor.execute(
                    "UPDATE amoeba.scheduled_job_runs "
                    "SET started_at = started_at - interval '20 minutes', "
                    "    finished_at = finished_at - interval '20 minutes' "
                    "WHERE job_key IN ('gmail_scan_all','agent_tasks_run')"
                )
        await scheduler._tick()

        assert sorted(jobs.calls[4:]) == ["agent_tasks_run", "gmail_scan_all"]
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_run_recorded_by_an_external_call_also_counts_as_the_last_run(
    seeded, jobs
) -> None:
    """A deployment with both mechanisms does not do everything twice.

    Cloud Scheduler's call writes the same heartbeat, so the in-app loop sees
    the job as not due.
    """
    for job in scheduled_jobs.SCHEDULED_JOBS:
        _seed_run(seeded, job_key=job.key, finished_ago=timedelta(seconds=30))
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        await scheduler._tick()
        assert jobs.calls == []
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_job_whose_last_run_never_finished_waits_out_its_own_window(
    seeded, jobs
) -> None:
    """A run in flight is not restarted, and a dead one is not waited on forever.

    The threshold is the job's own `overdue_after`, which is the same rule the
    read model uses to stop calling a stuck run `running` — so the two cannot
    disagree about whether to start it again.
    """
    _seed_run(seeded, job_key=SCAN_JOB.key, finished_ago=None, ok=None)
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        await scheduler._tick()
        assert "gmail_scan_all" not in jobs.calls

        with seeded:
            with seeded.cursor() as cursor:
                cursor.execute(
                    "UPDATE amoeba.scheduled_job_runs "
                    "SET started_at = started_at - interval '2 hours' "
                    "WHERE job_key = %s AND finished_at IS NULL",
                    (SCAN_JOB.key,),
                )
        await scheduler._tick()
        assert "gmail_scan_all" in jobs.calls
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_the_declared_cadence_and_the_displayed_one_agree(seeded) -> None:
    """`cadence` is prose for a person and `interval` is what the loop measures.

    They are two statements about one fact, so a reworded string must not be
    able to drift away from the timer underneath it.
    """
    expected = {
        "Every 15 minutes": timedelta(minutes=15),
        "Once a day": timedelta(days=1),
    }
    for job in scheduled_jobs.SCHEDULED_JOBS:
        assert job.interval == expected[job.cadence], job.key


# ── The same heartbeat as the HTTP path ───────────────────────────────────────


@pytest.fixture()
def http(seeded) -> Iterator[tuple[TestClient, Any]]:
    """The app wired to the throwaway cluster, with a scheduler token set.

    `app.state.database` is replaced inside the client context because the
    heartbeat is written by middleware, which reaches the database through
    `scope["app"].state.database` rather than through the dependency.
    """
    engine = _engine(seeded)
    app = create_app(_settings(google_scheduler_token=SCHEDULER_TOKEN))
    app.dependency_overrides[get_database] = lambda: Database.from_engine(engine)

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            app.state.database = Database.from_engine(engine)
            yield client, app
    finally:
        asyncio.run(engine.dispose())


def test_an_in_app_run_is_recorded_exactly_as_an_http_one(seeded, jobs, http) -> None:
    """The row the loop writes and the row the route writes, compared.

    If these drift, the Automations screen learns to describe the same job two
    ways depending on who started it — and the screen exists because nobody
    could tell what had run.
    """
    client, _ = http

    assert (
        client.post(SCAN_PATH, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"}).status_code
        == 200
    )
    http_row = _runs(seeded, SCAN_JOB.key)[0]

    # The same job, in-process, on a scheduler of its own.
    async def tick() -> None:
        scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
        try:
            # The HTTP run just finished, so ask for the job directly rather
            # than waiting fifteen minutes for it to be due again.
            await scheduler._run(SCAN_JOB)
        finally:
            await engine.dispose()

    asyncio.run(tick())
    rows = _runs(seeded, SCAN_JOB.key)
    assert len(rows) == 2
    in_app_row = rows[1]

    for field in ("job_key", "business_id", "ok", "error"):
        assert in_app_row[field] == http_row[field], field
    assert _summary(in_app_row["summary"]) == _summary(http_row["summary"])
    # One field differs, and only so the screen can say which mechanism is
    # driving a job rather than implying one.
    assert http_row["request_id"].startswith("req_")
    assert in_app_row["request_id"].startswith(scheduled_jobs.IN_APP_REQUEST_PREFIX)
    assert scheduled_jobs.mechanism_of(http_row["request_id"]) == "external"
    assert scheduled_jobs.mechanism_of(in_app_row["request_id"]) == "in_app"


@pytest.mark.anyio
async def test_a_heartbeat_that_cannot_be_written_does_not_break_the_job(
    seeded, jobs, monkeypatch
) -> None:
    """Monitoring that can break the thing it monitors is worse than none."""
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)

    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("no connection for the heartbeat")

    monkeypatch.setattr(scheduled_jobs, "record", refuse)
    try:
        await scheduler._tick()
        assert len(jobs.calls) == 4
        assert _runs(seeded) == []
    finally:
        await engine.dispose()


# ── Two instances ─────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_two_instances_never_run_the_same_sweep(seeded, jobs) -> None:
    """The real advisory lock, two engines, one sweep.

    A missed tick is cheaper than a double send: the instance that does not get
    the lock skips the job rather than waiting for it, and asks again next
    tick.
    """
    jobs.entered = asyncio.Event()
    jobs.blocked = asyncio.Event()
    first, first_engine = _scheduler(seeded, in_app_scheduler=True)
    second, second_engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        running = asyncio.create_task(first._run_if_due(SCAN_JOB))
        await asyncio.wait_for(jobs.entered.wait(), timeout=10)

        # The other instance, while the first holds the claim and is mid-sweep.
        await second._run_if_due(SCAN_JOB)
        assert jobs.calls == ["gmail_scan_all"], "the second instance ran it too"
        assert _runs(seeded, SCAN_JOB.key) == [], "nothing finished yet"

        jobs.blocked.set()
        await asyncio.wait_for(running, timeout=10)

        assert jobs.calls == ["gmail_scan_all"]
        rows = _runs(seeded, SCAN_JOB.key)
        assert len(rows) == 1 and rows[0]["ok"] is True
    finally:
        await first_engine.dispose()
        await second_engine.dispose()


@pytest.mark.anyio
async def test_the_claim_is_per_job_so_one_lock_does_not_block_the_others(
    seeded, jobs
) -> None:
    """Keyed per job, so a long sweep on one instance does not stall the rest."""
    assert len({in_app_scheduler.lock_key(job.key) for job in scheduled_jobs.SCHEDULED_JOBS}) == 4

    jobs.entered = asyncio.Event()
    jobs.blocked = asyncio.Event()
    first, first_engine = _scheduler(seeded, in_app_scheduler=True)
    second, second_engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        running = asyncio.create_task(first._run_if_due(SCAN_JOB))
        await asyncio.wait_for(jobs.entered.wait(), timeout=10)

        await second._run_if_due(WATCHES_JOB)
        assert "gmail_renew_watches" in jobs.calls
        assert [row["job_key"] for row in _runs(seeded)] == ["gmail_renew_watches"]

        jobs.blocked.set()
        await asyncio.wait_for(running, timeout=10)
    finally:
        await first_engine.dispose()
        await second_engine.dispose()


@pytest.mark.anyio
async def test_the_claim_runs_as_the_worker_role(seeded, jobs) -> None:
    """The role the heartbeat is written as, so RLS is what admits the read.

    `0057` gives `amoeba_worker` the write policy and `amoeba_app` no INSERT at
    all. The claim session reads `scheduled_job_runs` to decide what is due, so
    it assumes the same role rather than relying on whatever the pool happens
    to connect as.
    """
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        async with scheduler._claim(SCAN_JOB) as session:
            assert session is not None
            # `SET LOCAL ROLE` outside a transaction is a silent no-op; prove
            # it took, the way the other suites do.
            assert (await session.execute(text("SELECT current_user"))).scalar_one() == (
                "amoeba_worker"
            )
            assert (
                await session.execute(
                    text("SELECT current_setting('app.business_id', true)")
                )
            ).scalar_one() in (None, "")
    finally:
        await engine.dispose()


# ── Failure ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_failing_job_is_recorded_retried_and_does_not_stop_the_others(
    seeded, jobs
) -> None:
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    jobs.scan_fails = True
    try:
        await scheduler._tick()

        rows = {row["job_key"]: row for row in _runs(seeded)}
        # Recorded as a failure, with the words the HTTP path would record.
        assert rows["gmail_scan_all"]["ok"] is False
        assert rows["gmail_scan_all"]["error"] == "RuntimeError: Gmail would not answer"
        assert _summary(rows["gmail_scan_all"]["summary"]) == {}
        # And the other three ran anyway.
        assert len(rows) == 4
        assert all(rows[key]["ok"] is True for key in rows if key != "gmail_scan_all")

        # A failure is not a run, so the next tick tries again rather than
        # waiting out the cadence — and only that job is due.
        jobs.scan_fails = False
        await scheduler._tick()

        assert jobs.calls.count("gmail_scan_all") == 2
        assert jobs.calls.count("gmail_send_reminders") == 1
        scans = _runs(seeded, SCAN_JOB.key)
        assert [row["ok"] for row in scans] == [False, True]
    finally:
        await engine.dispose()


# ── The loop itself, and shutdown ─────────────────────────────────────────────


@pytest.mark.anyio
async def test_starting_it_ticks_on_its_own(seeded, jobs) -> None:
    """The loop, not just `_tick`: started with the app, running by itself."""
    scheduler, engine = _scheduler(
        seeded,
        in_app_scheduler=True,
        # Every job on a one-second cadence, which also makes the tick itself
        # one second — the override exists for exactly this kind of impatience.
        in_app_scheduler_intervals=",".join(
            f"{job.key}=1" for job in scheduled_jobs.SCHEDULED_JOBS
        ),
    )
    try:
        assert await scheduler.start() is True
        assert scheduler.running is True

        deadline = asyncio.get_running_loop().time() + 15
        while asyncio.get_running_loop().time() < deadline:
            if len(_runs(seeded)) >= 4:
                break
            await asyncio.sleep(0.1)
        await scheduler.stop()

        assert {row["job_key"] for row in _runs(seeded)} == {
            job.key for job in scheduled_jobs.SCHEDULED_JOBS
        }
        assert scheduler.running is False
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_shutdown_mid_run_leaves_no_run_stuck_in_progress(seeded, jobs) -> None:
    """A half-written sweep must not look like one that is still going.

    Nothing here ever writes an unfinished row, so there is no `running`
    heartbeat to strand; the interrupted run records itself as the failure it
    was, and the next tick finds the job due again.
    """
    jobs.entered = asyncio.Event()
    jobs.blocked = asyncio.Event()
    scheduler, engine = _scheduler(
        seeded,
        in_app_scheduler=True,
        in_app_scheduler_intervals=f"{SCAN_JOB.key}=1",
    )
    try:
        assert await scheduler.start() is True
        await asyncio.wait_for(jobs.entered.wait(), timeout=15)

        await scheduler.stop()

        assert scheduler.running is False
        scans = _runs(seeded, SCAN_JOB.key)
        assert len(scans) == 1
        assert scans[0]["ok"] is False
        assert "shutting down" in scans[0]["error"]
        # The state the read model cannot classify, and the one `0057`'s
        # constraint allows: started with no verdict. Nothing wrote one.
        assert [row for row in _runs(seeded) if row["ok"] is None] == []
        assert scheduled_jobs.state_of(
            scheduled_jobs.run_view(scans[0]), SCAN_JOB, now=datetime.now(UTC)
        ) == "failing"
    finally:
        jobs.blocked.set()
        await engine.dispose()


@pytest.mark.anyio
async def test_turning_it_off_stops_the_work_without_a_restart(seeded, jobs) -> None:
    """The safe direction is the fast one.

    Turning the switch on needs a restart, which the Setup screen says. Turning
    it off has to take effect now: it is what somebody does when the loop is
    sending things they did not want sent.
    """
    _store_setting(seeded, deployment_settings.IN_APP_SCHEDULER, "on")
    scheduler, engine = _scheduler(seeded)
    try:
        assert await scheduler.enabled() is True
        _store_setting(seeded, deployment_settings.IN_APP_SCHEDULER, "off")

        await scheduler._tick()

        assert jobs.calls == []
        assert _runs(seeded) == []
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_in_app_scheduler_skips_a_job_that_is_off(seeded, jobs) -> None:
    _switch(seeded, "gmail_scan_all", False)
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        await scheduler._tick()

        assert "gmail_scan_all" not in jobs.calls
        # No row at all: a skipped job is not a run, and not a paused answer.
        assert _runs(seeded, "gmail_scan_all") == []
        assert sorted(jobs.calls) == sorted(
            job.key for job in scheduled_jobs.SCHEDULED_JOBS if job.key != "gmail_scan_all"
        )
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_paused_row_does_not_make_a_job_wait_out_its_interval(seeded, jobs) -> None:
    """Switching a job back on must not wait up to a whole interval to take effect."""
    _seed_run(
        seeded,
        job_key=REMINDERS_JOB.key,
        finished_ago=timedelta(minutes=1),
        summary={scheduled_jobs.PAUSED_SUMMARY_KEY: 1},
    )
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        await scheduler._tick()

        assert "gmail_send_reminders" in jobs.calls
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_an_already_running_row_does_not_make_a_job_wait_out_its_interval(
    seeded, jobs
) -> None:
    _seed_run(
        seeded,
        job_key=SCAN_JOB.key,
        finished_ago=timedelta(minutes=1),
        summary={scheduled_jobs.SKIPPED_SUMMARY_KEY: 1},
    )
    scheduler, engine = _scheduler(seeded, in_app_scheduler=True)
    try:
        await scheduler._tick()

        assert "gmail_scan_all" in jobs.calls
    finally:
        await engine.dispose()


# ── What the screen is told ───────────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_read_model_names_the_mechanism_each_job_last_ran_under(
    seeded, jobs
) -> None:
    """Which mechanism drove each job, read off the row — under `amoeba_app`.

    Asserted through the role a real request runs as, so row-level security is
    what admits the deployment-wide heartbeat rather than an owner's bypass.
    """
    _seed_run(
        seeded,
        job_key=SCAN_JOB.key,
        request_id=scheduled_jobs.in_app_request_id("abc123"),
    )
    _seed_run(seeded, job_key=TASKS_JOB.key, request_id="req_abc123")
    _seed_run(seeded, job_key=REMINDERS_JOB.key, request_id=None)
    _store_setting(seeded, deployment_settings.IN_APP_SCHEDULER, "on")

    engine = _engine(seeded)
    settings = _settings(google_scheduler_token=SCHEDULER_TOKEN)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("SELECT set_config('app.business_id', :b, true)"), {"b": str(BUSINESS)}
            )
            await session.execute(text("SET LOCAL ROLE amoeba_app"))
            assert (
                await session.execute(text("SELECT current_user"))
            ).scalar_one() == "amoeba_app"

            data = await automations.overview(
                session, business_id=BUSINESS, settings=settings
            )
    finally:
        await engine.dispose()

    assert data["in_app_scheduler"] is True
    jobs_by_key = {job["key"]: job for job in data["scheduled_jobs"]}
    assert jobs_by_key[SCAN_JOB.key]["mechanism"] == "in_app"
    assert jobs_by_key[TASKS_JOB.key]["mechanism"] == "external"
    # Recorded without a request id: unknown is an answer, not a guess at the
    # mechanism that happens to be switched on.
    assert jobs_by_key[REMINDERS_JOB.key]["mechanism"] == "unknown"
    # And the one that has never run says so, rather than borrowing the
    # switch's state: an enabled scheduler is not a run.
    assert jobs_by_key[WATCHES_JOB.key]["mechanism"] == "none"
    assert jobs_by_key[WATCHES_JOB.key]["state"] == "never_run"
    assert jobs_by_key[WATCHES_JOB.key]["in_app_scheduler"] is True


@pytest.mark.anyio
async def test_the_read_model_says_the_scheduler_is_off_when_it_is(seeded, jobs) -> None:
    engine = _engine(seeded)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("SELECT set_config('app.business_id', :b, true)"), {"b": str(BUSINESS)}
            )
            await session.execute(text("SET LOCAL ROLE amoeba_app"))
            data = await automations.overview(
                session, business_id=BUSINESS, settings=_settings()
            )
    finally:
        await engine.dispose()

    assert data["in_app_scheduler"] is False
    assert all(job["in_app_scheduler"] is False for job in data["scheduled_jobs"])
    assert all(job["mechanism"] == "none" for job in data["scheduled_jobs"])


# ── The setting on the Setup screen ───────────────────────────────────────────


@pytest.mark.anyio
async def test_the_switch_is_offered_as_a_switch_and_stores_only_on_or_off(
    seeded,
) -> None:
    """A deployment choice, listed where a self-hoster will find it.

    It is editable in the app — unlike the scheduler token, which is checked
    before any database read — so it goes through the same write, and therefore
    the same `deployment.configure` permission, as every credential on that
    screen.
    """
    target = deployment_settings.setting(deployment_settings.IN_APP_SCHEDULER)
    assert target.kind == "boolean"
    assert target.editable is True
    assert target.secret is False
    assert target.fallback == "off"
    assert target.env_var == "AMOEBA_IN_APP_SCHEDULER"

    engine = _engine(seeded)
    settings = _settings()
    try:
        async with AsyncSession(engine) as session:
            rows = {
                row["key"]: row
                for row in await deployment_settings.status(session, settings=settings)
            }
    finally:
        await engine.dispose()

    row = rows[deployment_settings.IN_APP_SCHEDULER]
    assert row["kind"] == "boolean"
    # Off is an answer: the hint says which way the switch is set, and no value
    # is ever echoed for anything else on that screen.
    assert row["hint"] == "off"
    assert row["source"] == "unset"


@pytest.mark.parametrize(
    ("sent", "stored"),
    [("on", "on"), ("ON", "on"), ("true", "on"), ("1", "on"), ("off", "off"), ("no", "off")],
)
def test_the_switch_normalises_what_it_is_given(sent: str, stored: str) -> None:
    target = deployment_settings.setting(deployment_settings.IN_APP_SCHEDULER)
    assert deployment_settings._validated(target, sent) == stored


def test_the_switch_refuses_a_value_that_is_neither(seeded) -> None:
    """Rejected rather than read as off: somebody who typed `maybe` meant something."""
    target = deployment_settings.setting(deployment_settings.IN_APP_SCHEDULER)
    with pytest.raises(Exception) as caught:
        deployment_settings._validated(target, "sometimes")
    assert "on or off" in str(caught.value.detail)


# ── Cadence overrides ─────────────────────────────────────────────────────────


def test_interval_overrides_are_read_and_bad_ones_ignored() -> None:
    """A development convenience that must not be able to stop the app booting."""
    scheduler = InAppScheduler(
        database=None,
        settings=_settings(
            in_app_scheduler_intervals=(
                "gmail_scan_all=60, agent_tasks_run=0, nonsense=30, gmail_renew_watches=abc,"
            )
        ),
    )
    assert scheduler._interval(SCAN_JOB) == timedelta(seconds=60)
    # Dropped, so each of these keeps the cadence it declares.
    assert scheduler._interval(TASKS_JOB) == TASKS_JOB.interval
    assert scheduler._interval(WATCHES_JOB) == WATCHES_JOB.interval
    # The tick is unchanged by an override longer than it already is.
    assert scheduler._tick_seconds == in_app_scheduler.TICK_SECONDS

    # And shortened by one that is shorter, so a cadence of seconds is actually
    # a cadence of seconds rather than of ticks.
    impatient = InAppScheduler(
        database=None, settings=_settings(in_app_scheduler_intervals="gmail_scan_all=5")
    )
    assert impatient._tick_seconds == 5
