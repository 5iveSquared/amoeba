"""The Automations screen: what should run, what did, and what failed.

The feature exists because of a specific silence. Gmail stopped pulling bills
forty days before anybody noticed, with 237 messages waiting, because no Cloud
Scheduler job had ever been created — and nothing in Amoeba could tell the
difference between a sweep that ran and found nothing and a sweep that had
never run in the life of the deployment.

So these tests are mostly about absences being reported as absences. A job with
no recorded run must say "never run" rather than anything softer; a heartbeat
must be written when a job fails, not only when it succeeds; and a poke at an
open scheduler endpoint by a stranger must not write anything at all.

The read model asserts it works under `amoeba_app` with the business set, and
that row-level security — not the WHERE clause — is what keeps the other tenant
out. A test that quietly ran as the table owner would pass with RLS switched
off.
"""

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
from amoeba_api.auth.claims import Principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database
from amoeba_api.main import create_app
from amoeba_api.services import agent_tasks, automations, scheduled_jobs

BUSINESS = UUID("11000000-0000-0000-0000-0000000000a1")
OTHER = UUID("11000000-0000-0000-0000-0000000000a2")
ADMIN = UUID("44000000-0000-0000-0000-0000000000a3")
OUTSIDER = UUID("44000000-0000-0000-0000-0000000000a4")
SCHEDULER_TOKEN = "s" * 40
RUN_PATH = "/v1/scheduler/agent-tasks/run"
SCAN_JOB = "gmail_scan_all"
TASKS_JOB = "agent_tasks_run"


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
        **overrides,
    )


def _seed(connection) -> None:
    """Two businesses, one member of the first, and nothing automated yet."""
    with connection:
        with connection.cursor() as cursor:
            for bid, name in ((BUSINESS, "Heartbeat Co"), (OTHER, "Other Co")):
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                    "VALUES (%s,%s,%s,%s)",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
                )
            role_id = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high')",
                (role_id, BUSINESS),
            )
            for profile_id in (ADMIN, OUTSIDER):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                    "VALUES (%s,%s,%s,'active')",
                    (profile_id, profile_id, "Ada Owner" if profile_id == ADMIN else "Nobody"),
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


def _seed_run(
    connection,
    *,
    job_key: str = SCAN_JOB,
    finished_ago: timedelta | None = timedelta(minutes=5),
    duration: timedelta = timedelta(seconds=4),
    ok: bool | None = True,
    summary: dict | None = None,
    error: str | None = None,
    business_id: UUID | None = None,
) -> None:
    """One recorded invocation, `finished_ago` in the past.

    `finished_ago=None` writes a run that started and never finished — the
    process was killed mid-run — which the schema allows and the screen has to
    classify.
    """
    now = datetime.now(UTC)
    finished = None if finished_ago is None else now - finished_ago
    started = (finished - duration) if finished is not None else now - duration
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.scheduled_job_runs "
                "(job_key, business_id, started_at, finished_at, ok, summary, error) "
                "VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s)",
                (
                    job_key,
                    business_id,
                    started,
                    finished,
                    None if finished is None else ok,
                    json.dumps(summary or {}),
                    error,
                ),
            )


def _seed_task(
    connection,
    *,
    business_id: UUID = BUSINESS,
    agent_key: str = "collections",
    dedupe_key: str | None = None,
    status: str = "queued",
    title: str = "A task",
    last_error: str | None = None,
    created_ago: timedelta = timedelta(hours=1),
) -> UUID:
    task_id = uuid4()
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.agent_tasks "
                "(id, business_id, agent_key, title, dedupe_key, status, last_error, created_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    task_id,
                    business_id,
                    agent_key,
                    title,
                    dedupe_key or f"seed:{task_id}",
                    status,
                    last_error,
                    datetime.now(UTC) - created_ago,
                ),
            )
    return task_id


def _seed_rule(
    connection,
    *,
    business_id: UUID = BUSINESS,
    pattern_key: str = "no_tax_code:vendor_bill:acme",
    action: str = "apply_tax_code",
    applications: int = 0,
    last_applied_ago: timedelta | None = None,
    active: bool = True,
) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.accounting_rules "
                "(business_id, pattern_key, reason_code, action, approvals_observed, "
                " promoted_by_user_id, applications_count, last_applied_at, active) "
                "VALUES (%s,%s,'no_tax_code',%s,3,%s,%s,%s,%s)",
                (
                    business_id,
                    pattern_key,
                    action,
                    ADMIN,
                    applications,
                    None if last_applied_ago is None else datetime.now(UTC) - last_applied_ago,
                    active,
                ),
            )


def _seed_gmail(
    connection,
    *,
    business_id: UUID = BUSINESS,
    synced_ago: timedelta | None = timedelta(minutes=10),
    watch_in: timedelta | None = timedelta(days=5),
) -> None:
    now = datetime.now(UTC)
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.gmail_connections "
                "(business_id, gmail_address, inbox_synced_through, pubsub_watch_expiry) "
                "VALUES (%s,%s,%s,%s)",
                (
                    business_id,
                    f"books@{'heartbeat' if business_id == BUSINESS else 'other'}.example",
                    None if synced_ago is None else now - synced_ago,
                    None if watch_in is None else now + watch_in,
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


class _Caller:
    profile_id = ADMIN


def _principal() -> Principal:
    return Principal(
        profile_id=_Caller.profile_id,
        auth_user_id=_Caller.profile_id,
        email=None,
        display_name="T",
    )


@pytest.fixture()
def http(clean_database) -> Iterator[tuple[TestClient, Any]]:
    """The app, wired to the throwaway cluster, with a scheduler token set.

    `app.state.database` is replaced *inside* the client context on purpose.
    The heartbeat is written by middleware, which reaches the database through
    `scope["app"].state.database` rather than through the `get_database`
    dependency — that is what makes it independent of the job's own session,
    and it means the lifespan's engine has to be swapped after it is built.
    """
    from amoeba_api.auth.dependencies import get_principal

    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(_settings(google_scheduler_token=SCHEDULER_TOKEN))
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
            app.state.database = Database.from_engine(engine)
            yield client, app
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _overview(client: TestClient, business_id: UUID = BUSINESS) -> dict:
    response = client.get(f"/v1/businesses/{business_id}/automations")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _job(data: dict, key: str) -> dict:
    return next(job for job in data["scheduled_jobs"] if job["key"] == key)


def _trigger(data: dict, key: str) -> dict:
    return next(item for item in data["event_triggers"] if item["key"] == key)


# ── The heartbeat ─────────────────────────────────────────────────────────────


def test_a_scheduled_route_records_a_run_when_it_succeeds(http, clean_database) -> None:
    client, _ = http
    assert _runs(clean_database) == []

    response = client.post(RUN_PATH, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"})
    assert response.status_code == 200, response.text

    runs = _runs(clean_database, TASKS_JOB)
    assert len(runs) == 1
    run = runs[0]
    assert run["ok"] is True
    assert run["error"] is None
    # Deployment-wide: one scheduler call sweeps every tenant, so the row names
    # no business.
    assert run["business_id"] is None
    assert run["finished_at"] >= run["started_at"]
    assert run["request_id"].startswith("req_")
    summary = _summary(run["summary"])
    # Counts out of the route's own payload, nesting followed one level.
    assert summary["sweeps.businesses"] == 2
    assert isinstance(summary["tasks.processed"], int)


def test_a_failing_scheduled_route_still_records_its_run(
    http, clean_database, monkeypatch
) -> None:
    """The row that matters most is the one written when the job broke."""
    client, _ = http

    async def boom(**_kwargs: Any) -> dict:
        raise RuntimeError("the sweep could not reach the database")

    monkeypatch.setattr(agent_tasks, "run_sweeps", boom)

    response = client.post(RUN_PATH, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"})
    assert response.status_code == 500

    runs = _runs(clean_database, TASKS_JOB)
    assert len(runs) == 1
    assert runs[0]["ok"] is False
    assert runs[0]["error"]
    assert _summary(runs[0]["summary"]) == {}


def test_an_unauthenticated_poke_records_nothing(http, clean_database) -> None:
    """These routes are open to the internet and fail closed.

    Anybody can make one answer 401 all day. Recording that would let a
    stranger fill the table and bury the real history, and there was no
    invocation to record in the first place.
    """
    client, _ = http

    assert client.post(RUN_PATH).status_code == 401
    assert client.post(RUN_PATH, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert _runs(clean_database) == []


def test_a_deployment_with_no_scheduler_token_records_nothing(clean_database) -> None:
    """"Not configured" is a refusal, not a run — and the screen says so from
    the setting itself, not from this table."""
    _seed(clean_database)
    app = create_app(_settings())
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(RUN_PATH, headers={"Authorization": "Bearer anything"})
    assert response.status_code == 503
    assert response.json()["type"].endswith("/scheduler-not-configured")
    assert _runs(clean_database) == []


def test_a_heartbeat_that_cannot_be_written_does_not_break_the_job(
    http, clean_database, monkeypatch
) -> None:
    """Monitoring that can break the thing it monitors is worse than none."""
    client, _ = http

    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("no connection for the heartbeat")

    monkeypatch.setattr(scheduled_jobs, "record", refuse)

    response = client.post(RUN_PATH, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"})

    assert response.status_code == 200, response.text
    assert _runs(clean_database) == []


def test_history_is_pruned_but_never_down_to_nothing(http, clean_database, monkeypatch) -> None:
    client, _ = http
    monkeypatch.setattr(scheduled_jobs, "KEEP_PER_JOB", 2)

    for _ in range(4):
        assert (
            client.post(RUN_PATH, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"}).status_code
            == 200
        )

    runs = _runs(clean_database, TASKS_JOB)
    assert len(runs) == 2
    # And a job's last run survives whatever the retention number is, so a
    # quiet deployment never goes back to reporting "never run".
    assert runs[-1]["ok"] is True


def test_pruning_one_job_leaves_another_jobs_history_alone(
    http, clean_database, monkeypatch
) -> None:
    client, _ = http
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=timedelta(minutes=30))
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=timedelta(minutes=15))
    monkeypatch.setattr(scheduled_jobs, "KEEP_PER_JOB", 1)

    assert (
        client.post(RUN_PATH, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"}).status_code
        == 200
    )

    assert len(_runs(clean_database, SCAN_JOB)) == 2
    assert len(_runs(clean_database, TASKS_JOB)) == 1


def test_the_summariser_keeps_counts_and_drops_everything_else() -> None:
    """A row here is readable by every business in the deployment, so a subject
    line that wandered into a response payload must not wander into it."""
    summary = scheduled_jobs.summarise(
        {
            "data": {
                "scanned": 12,
                "found": 3,
                "errors": ["one", "two"],
                "subject": "Invoice from Acme",
                "address": "someone@example.com",
                "partial": True,
                "tasks": {"processed": 4, "note": "ignored"},
            }
        }
    )

    assert summary == {
        "scanned": 12,
        "found": 3,
        "errors": 2,
        "tasks.processed": 4,
    }


# ── Never run ─────────────────────────────────────────────────────────────────


def test_every_job_reports_never_run_when_nothing_has_ever_run(http, clean_database) -> None:
    """The state this deployment is actually in, and the whole point."""
    client, _ = http
    # Reminders are opt-in and would read "paused"; this is about jobs that are on.
    _switch(clean_database, "gmail_send_reminders", True)

    data = _overview(client)

    assert {job["key"] for job in data["scheduled_jobs"]} == {
        job.key for job in scheduled_jobs.SCHEDULED_JOBS
    }
    for job in data["scheduled_jobs"]:
        assert job["state"] == "never_run", job["key"]
        assert job["never_run"] is True
        # Never run is not a kind of overdue: one needs a scheduler job
        # created, the other needs the existing one looked at.
        assert job["overdue"] is False
        assert job["last_run"] is None
        assert job["runs_30d"] == 0
        assert job["failed_30d"] == 0
        # The operator needs to know what to point at it.
        assert job["path"].startswith("/v1/")
        assert job["method"] == "POST"
        assert job["cadence"]


def test_the_screen_says_whether_the_deployment_can_authenticate_a_scheduler(
    http, clean_database
) -> None:
    client, _ = http
    assert _overview(client)["scheduler_configured"] is True
    assert all(job["configured"] for job in _overview(client)["scheduled_jobs"])

    # The same read against a deployment with no token at all.
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(_settings())
    from amoeba_api.auth.dependencies import get_principal

    app.dependency_overrides[get_principal] = _principal
    app.dependency_overrides[get_database] = lambda: Database.from_engine(engine)

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            yield session

    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as client_without:
            data = _overview(client_without)
    finally:
        import asyncio

        asyncio.run(engine.dispose())

    assert data["scheduler_configured"] is False
    assert all(job["configured"] is False for job in data["scheduled_jobs"])


# ── Overdue ───────────────────────────────────────────────────────────────────


def test_a_recent_successful_run_is_healthy(http, clean_database) -> None:
    client, _ = http
    _seed_run(
        clean_database,
        job_key=SCAN_JOB,
        finished_ago=timedelta(minutes=10),
        summary={"scanned": 2, "found": 1},
    )

    job = _job(_overview(client), SCAN_JOB)

    assert job["state"] == "healthy"
    assert job["overdue"] is False
    assert job["never_run"] is False
    assert job["last_run"]["ok"] is True
    assert job["last_run"]["summary"] == {"scanned": 2, "found": 1}
    assert job["last_run"]["duration_seconds"] == pytest.approx(4.0, abs=0.5)
    assert job["runs_30d"] == 1


def _switch(connection, job_key: str, enabled: bool, *, by: UUID | None = None) -> None:
    with connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.scheduled_job_settings (job_key, enabled, updated_by) "
            "VALUES (%s, %s, %s) ON CONFLICT (job_key) DO UPDATE SET enabled = EXCLUDED.enabled, "
            "updated_by = EXCLUDED.updated_by, version = scheduled_job_settings.version + 1",
            (job_key, enabled, by),
        )


def test_overview_reports_paused_and_who(http, clean_database) -> None:
    client, _ = http
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=timedelta(minutes=5))
    _switch(clean_database, SCAN_JOB, False, by=ADMIN)

    data = _overview(client)

    job = _job(data, SCAN_JOB)
    assert job["enabled"] is False
    assert job["state"] == "paused"
    assert job["version"] == 1
    assert job["changed_by"] == str(ADMIN)
    assert job["changed_at"] is not None
    # The run before the pause is still the last real run.
    assert job["last_run"]["ok"] is True
    # Untouched jobs report their defaults: version 0, nobody changed them.
    tasks = _job(data, TASKS_JOB)
    assert (tasks["enabled"], tasks["version"], tasks["changed_at"], tasks["changed_by"]) == (
        True, 0, None, None,
    )
    # Reminders are opt-in, so with no row they read as paused.
    reminders = _job(data, "gmail_send_reminders")
    assert reminders["enabled"] is False
    assert reminders["state"] == "paused"


def test_state_ignores_paused_rows_once_back_on(http, clean_database) -> None:
    client, _ = http
    _seed_run(
        clean_database, job_key=SCAN_JOB, finished_ago=timedelta(hours=2), ok=False, error="boom"
    )
    # The newest row is a "paused" answer; it must not read as a healthy run.
    _seed_run(
        clean_database,
        job_key=SCAN_JOB,
        finished_ago=timedelta(minutes=1),
        summary={scheduled_jobs.PAUSED_SUMMARY_KEY: 1},
    )

    job = _job(_overview(client), SCAN_JOB)

    assert job["enabled"] is True
    assert job["state"] == "failing"
    assert job["last_run"]["error"] == "boom"


def test_a_job_with_only_paused_rows_has_never_run(http, clean_database) -> None:
    client, _ = http
    _seed_run(
        clean_database,
        job_key=SCAN_JOB,
        finished_ago=timedelta(minutes=1),
        summary={scheduled_jobs.PAUSED_SUMMARY_KEY: 1},
    )

    job = _job(_overview(client), SCAN_JOB)

    assert job["state"] == "never_run"
    assert job["last_run"] is None


def test_state_ignores_already_running_rows(http, clean_database) -> None:
    client, _ = http
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=timedelta(hours=3))
    _seed_run(
        clean_database,
        job_key=SCAN_JOB,
        finished_ago=timedelta(minutes=1),
        summary={scheduled_jobs.SKIPPED_SUMMARY_KEY: 1},
    )

    job = _job(_overview(client), SCAN_JOB)

    assert job["state"] == "stale"
    assert job["runs_30d"] == 1


def test_can_control_follows_deployment_configure(http, clean_database) -> None:
    client, _ = http
    # The seeded owner role holds nothing yet, so nobody may control anything.
    assert _overview(client)["can_control"] is False

    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
            "VALUES ('deployment.configure','business','high') ON CONFLICT (permission_key) DO NOTHING"
        )
        cursor.execute(
            "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
            "SELECT %s, r.id, p.id FROM amoeba.business_roles r, amoeba.permissions p "
            "WHERE r.business_id = %s AND p.permission_key = 'deployment.configure'",
            (BUSINESS, BUSINESS),
        )
    assert _overview(client)["can_control"] is True

    # A member with no role at all holds nothing.
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
            "VALUES (%s,%s,%s,'active')",
            (uuid4(), BUSINESS, OUTSIDER),
        )
    _Caller.profile_id = OUTSIDER
    assert _overview(client)["can_control"] is False


def test_a_run_older_than_the_jobs_window_is_overdue(http, clean_database) -> None:
    client, _ = http
    # The inbox sweep is expected every 15 minutes and goes stale after an
    # hour; the reminder send is daily and does not.
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=timedelta(hours=3))
    # Reminders are opt-in; without a setting the job reads as paused.
    _switch(clean_database, "gmail_send_reminders", True)
    _seed_run(clean_database, job_key="gmail_send_reminders", finished_ago=timedelta(hours=3))

    data = _overview(client)

    assert _job(data, SCAN_JOB)["state"] == "stale"
    assert _job(data, SCAN_JOB)["overdue"] is True
    assert _job(data, SCAN_JOB)["overdue_after"] == "1 hour"
    assert _job(data, "gmail_send_reminders")["state"] == "healthy"
    assert _job(data, "gmail_send_reminders")["overdue_after"] == "36 hours"


def test_a_failed_last_run_reads_as_failing_with_its_reason(http, clean_database) -> None:
    client, _ = http
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=timedelta(hours=4), ok=True)
    _seed_run(
        clean_database,
        job_key=SCAN_JOB,
        finished_ago=timedelta(minutes=2),
        ok=False,
        error="Gmail returned 401 for books@heartbeat.example",
    )

    job = _job(_overview(client), SCAN_JOB)

    # Failing beats stale: the last run is recent, it just did not work.
    assert job["state"] == "failing"
    assert job["last_run"]["ok"] is False
    assert job["last_run"]["error"] == "Gmail returned 401 for books@heartbeat.example"
    assert job["runs_30d"] == 2
    assert job["failed_30d"] == 1
    assert [failure["error"] for failure in job["recent_failures"]] == [
        "Gmail returned 401 for books@heartbeat.example"
    ]


def test_a_run_that_never_finished_is_not_counted_as_a_success(http, clean_database) -> None:
    client, _ = http
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=None, duration=timedelta(minutes=1))

    fresh = _job(_overview(client), SCAN_JOB)
    assert fresh["state"] == "running"
    assert fresh["last_run"]["ok"] is None
    assert fresh["last_run"]["finished_at"] is None
    assert fresh["last_run"]["duration_seconds"] is None

    # Past the job's own window it is a run that died, not a run in progress.
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute("DELETE FROM amoeba.scheduled_job_runs")
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=None, duration=timedelta(hours=5))
    assert _job(_overview(client), SCAN_JOB)["state"] == "stale"


# ── Event triggers ────────────────────────────────────────────────────────────


def test_each_event_trigger_reports_what_it_queued(http, clean_database) -> None:
    client, _ = http
    _seed_task(
        clean_database,
        agent_key="collections",
        dedupe_key=f"invoice-overdue:{uuid4()}:2026-09-30",
        created_ago=timedelta(days=2),
    )
    _seed_task(
        clean_database,
        agent_key="collections",
        dedupe_key=f"invoice-overdue:{uuid4()}:2026-10-01",
        created_ago=timedelta(hours=3),
    )
    _seed_task(
        clean_database,
        agent_key="ap_clerk",
        dedupe_key=f"inbox-item:{uuid4()}",
        created_ago=timedelta(days=40),
    )

    data = _overview(client)
    overdue = _trigger(data, "invoice_overdue")
    bill = _trigger(data, "bill_email_approved")
    month_end = _trigger(data, "month_end")

    assert overdue["queued_30d"] == 2
    assert overdue["never_fired"] is False
    assert overdue["last_queued_at"] is not None
    assert overdue["agent_key"] == "collections"
    # Fired, but not within the window — both numbers are reported so neither
    # reads as the other.
    assert bill["queued_30d"] == 0
    assert bill["queued_total"] == 1
    assert bill["never_fired"] is False
    # A trigger that has never fired is not broken; the thing it waits for has
    # not happened.
    assert month_end["never_fired"] is True
    assert month_end["queued_total"] == 0
    assert month_end["last_queued_at"] is None
    assert {item["key"] for item in data["event_triggers"]} == {
        trigger.key for trigger in automations.EVENT_TRIGGERS
    }


# ── Task health ───────────────────────────────────────────────────────────────


def test_task_health_counts_every_status_and_names_the_failures(http, clean_database) -> None:
    client, _ = http
    _seed_task(clean_database, status="queued")
    _seed_task(clean_database, status="queued")
    _seed_task(clean_database, status="waiting")
    _seed_task(clean_database, status="completed")
    _seed_task(
        clean_database,
        status="failed",
        title="Follow up overdue invoice INV-7",
        last_error="The model refused: budget exceeded",
    )
    _seed_task(
        clean_database,
        status="skipped",
        agent_key="month_end_close",
        title="Close the books for August 2026",
        last_error="No agent is registered for month_end_close",
    )

    health = _overview(client)["task_health"]

    assert health["counts"]["queued"] == 2
    assert health["counts"]["waiting"] == 1
    assert health["counts"]["failed"] == 1
    assert health["counts"]["skipped"] == 1
    # Every status present, so the screen never has to guess whether a missing
    # key means zero or means "not loaded".
    assert health["counts"]["cancelled"] == 0
    assert health["counts"]["running"] == 0

    reasons = {failure["status"]: failure["reason"] for failure in health["recent_failures"]}
    assert reasons["failed"] == "The model refused: budget exceeded"
    # A skipped task's reason is a fact about the roster, and it reads as a
    # reason rather than as an error.
    assert reasons["skipped"] == "No agent is registered for month_end_close"
    assert {failure["title"] for failure in health["recent_failures"]} == {
        "Follow up overdue invoice INV-7",
        "Close the books for August 2026",
    }


# ── Promoted rules ────────────────────────────────────────────────────────────


def test_promoted_rules_say_who_authorised_them_and_when_they_last_applied(
    http, clean_database
) -> None:
    client, _ = http
    _seed_rule(
        clean_database,
        pattern_key="no_tax_code:vendor_bill:acme",
        applications=7,
        last_applied_ago=timedelta(days=1),
    )
    _seed_rule(clean_database, pattern_key="no_tax_code:vendor_bill:unused", applications=0)

    rules = {rule["pattern_key"]: rule for rule in _overview(client)["promoted_rules"]}

    assert rules["no_tax_code:vendor_bill:acme"]["promoted_by"] == "Ada Owner"
    assert rules["no_tax_code:vendor_bill:acme"]["applications_count"] == 7
    assert rules["no_tax_code:vendor_bill:acme"]["last_applied_at"] is not None
    assert rules["no_tax_code:vendor_bill:acme"]["active"] is True
    # Standing permission nobody has used yet, reported as exactly that.
    assert rules["no_tax_code:vendor_bill:unused"]["applications_count"] == 0
    assert rules["no_tax_code:vendor_bill:unused"]["last_applied_at"] is None


def test_no_promoted_rules_is_an_empty_list_not_an_invented_one(http) -> None:
    client, _ = http
    assert _overview(client)["promoted_rules"] == []


# ── Connection health ─────────────────────────────────────────────────────────


def test_connection_health_reports_the_watermark_and_its_age(http, clean_database) -> None:
    client, _ = http
    _seed_gmail(clean_database, synced_ago=timedelta(minutes=10))

    connection = _overview(client)["connection"]

    assert connection["gmail_address"] == "books@heartbeat.example"
    assert connection["state"] == "synced"
    assert connection["inbox_synced_through"] is not None
    assert connection["stale_seconds"] == pytest.approx(600, abs=60)
    assert connection["watch_registered"] is True
    assert connection["watch_expired"] is False


def test_the_screen_says_whether_push_is_configured_at_all(http, clean_database) -> None:
    """A mailbox nobody armed and a deployment with no topic are not the same.

    This deployment has no Pub/Sub topic — which is the state the incident
    happened in — so no watch could ever be registered and the sweep was the
    only thing that ever read the inbox. Reporting that as a missing watch
    would send somebody looking at a renewal job that was never going to help.
    """
    client, _ = http
    _seed_gmail(clean_database, synced_ago=timedelta(minutes=10))

    assert _overview(client)["connection"]["push_configured"] is False


def test_a_watermark_that_has_stopped_moving_is_stale(http, clean_database) -> None:
    client, _ = http
    _seed_gmail(clean_database, synced_ago=timedelta(days=40), watch_in=-timedelta(days=30))

    connection = _overview(client)["connection"]

    # The shape of the original incident: forty days of mail nobody looked at.
    assert connection["state"] == "stale"
    assert connection["stale_seconds"] > 30 * 24 * 3600
    assert connection["watch_expired"] is True


def test_a_mailbox_that_has_never_synced_says_so(http, clean_database) -> None:
    client, _ = http
    _seed_gmail(clean_database, synced_ago=None, watch_in=None)

    connection = _overview(client)["connection"]

    assert connection["state"] == "never_synced"
    assert connection["inbox_synced_through"] is None
    assert connection["stale_seconds"] is None
    assert connection["watch_registered"] is False


def test_no_gmail_connection_is_null_rather_than_an_empty_shell(http) -> None:
    client, _ = http
    assert _overview(client)["connection"] is None


# ── Tenancy ───────────────────────────────────────────────────────────────────


def test_another_businesss_automation_is_not_in_this_ones_screen(http, clean_database) -> None:
    client, _ = http
    _seed_task(
        clean_database,
        business_id=OTHER,
        dedupe_key=f"invoice-overdue:{uuid4()}:2026-10-01",
        status="failed",
        title="Their task",
        last_error="their error",
    )
    _seed_rule(clean_database, business_id=OTHER, pattern_key="no_tax_code:vendor_bill:theirs")
    _seed_gmail(clean_database, business_id=OTHER)

    data = _overview(client)

    assert data["task_health"]["counts"]["failed"] == 0
    assert data["task_health"]["recent_failures"] == []
    assert _trigger(data, "invoice_overdue")["never_fired"] is True
    assert data["promoted_rules"] == []
    assert data["connection"] is None


def test_a_non_member_cannot_see_a_businesss_automation(http) -> None:
    client, _ = http
    _Caller.profile_id = OUTSIDER
    # Invisible, not forbidden — the same answer every business-scoped route
    # gives someone who is not a member.
    assert client.get(f"/v1/businesses/{BUSINESS}/automations").status_code == 404
    assert client.get(f"/v1/businesses/{OTHER}/automations").status_code == 404


def test_a_deployment_wide_run_is_visible_to_every_business(http, clean_database) -> None:
    """The nullable `business_id` decision, asserted.

    A scheduler call is one invocation for the whole deployment. If the tenant
    policy hid NULL-business rows, every tenant's screen would report "never
    run" about jobs running every fifteen minutes — the exact lie the screen
    exists to stop telling.
    """
    client, _ = http
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=timedelta(minutes=5))

    assert _job(_overview(client, BUSINESS), SCAN_JOB)["state"] == "healthy"

    # And for the other business, whose own screen must see the same run.
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                "VALUES (%s,%s,%s,'active')",
                (uuid4(), OTHER, ADMIN),
            )
    assert _job(_overview(client, OTHER), SCAN_JOB)["state"] == "healthy"


# ── Under the role a real request runs as ─────────────────────────────────────


@pytest.mark.anyio
async def test_the_read_model_works_under_amoeba_app_and_rls_scopes_it(clean_database) -> None:
    """Every other test here goes through the route or connects as the owner.

    This one asserts the whole overview reads under `amoeba_app` with the
    business set — joins to `user_profiles` and `agents` included — and that
    row-level security, not the WHERE clause, is what keeps the other tenant
    out.
    """
    _seed(clean_database)
    _seed_run(clean_database, job_key=SCAN_JOB, finished_ago=timedelta(minutes=5))
    _seed_task(
        clean_database,
        dedupe_key=f"invoice-overdue:{uuid4()}:2026-10-01",
        status="failed",
        last_error="ours",
    )
    _seed_rule(clean_database)
    _seed_gmail(clean_database)
    _seed_task(
        clean_database,
        business_id=OTHER,
        dedupe_key=f"invoice-overdue:{uuid4()}:2026-10-02",
        status="failed",
        last_error="theirs",
    )
    _seed_rule(clean_database, business_id=OTHER, pattern_key="no_tax_code:vendor_bill:theirs")
    _seed_gmail(clean_database, business_id=OTHER)

    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    settings = _settings(google_scheduler_token=SCHEDULER_TOKEN)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("SELECT set_config('app.business_id', :b, true)"), {"b": str(BUSINESS)}
            )
            await session.execute(text("SET LOCAL ROLE amoeba_app"))
            # `SET LOCAL` outside a transaction is a silent no-op; prove it took.
            assert (
                await session.execute(text("SELECT current_user"))
            ).scalar_one() == "amoeba_app"

            ours = await automations.overview(
                session, business_id=BUSINESS, settings=settings
            )
            assert _job(ours, SCAN_JOB)["state"] == "healthy"
            assert [f["reason"] for f in ours["task_health"]["recent_failures"]] == ["ours"]
            assert [r["promoted_by"] for r in ours["promoted_rules"]] == ["Ada Owner"]
            assert ours["connection"]["gmail_address"] == "books@heartbeat.example"

            # Asking for the other business under this tenant context returns
            # nothing: RLS hides its rows even though the query names it.
            theirs = await automations.overview(
                session, business_id=OTHER, settings=settings
            )
            assert theirs["task_health"]["recent_failures"] == []
            assert theirs["promoted_rules"] == []
            assert theirs["connection"] is None
            # The deployment-wide heartbeat is deliberately still there.
            assert _job(theirs, SCAN_JOB)["state"] == "healthy"
    finally:
        await engine.dispose()


def test_the_request_role_may_read_the_heartbeat_but_never_write_it(clean_database) -> None:
    """RLS is on, and the grants are the ones `0057` says they are.

    amoeba_app deliberately has no INSERT, UPDATE or DELETE: nothing a person
    does should be able to write or erase the record of what the automation
    did, and the scheduler routes write as amoeba_worker. This is the assertion
    that keeps 0019's `ALTER DEFAULT PRIVILEGES` — which grants INSERT and
    UPDATE on every new table in the schema to amoeba_app — from quietly
    handing them back the next time this table is touched.
    """
    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT relrowsecurity FROM pg_class "
            "WHERE oid = 'amoeba.scheduled_job_runs'::regclass"
        )
        assert cursor.fetchone()[0] is True

        cursor.execute(
            "SELECT polname FROM pg_policy "
            "WHERE polrelid = 'amoeba.scheduled_job_runs'::regclass ORDER BY polname"
        )
        assert [row[0] for row in cursor.fetchall()] == [
            "scheduled_job_runs_migrator_policy",
            "scheduled_job_runs_read_policy",
            "scheduled_job_runs_worker_policy",
        ]

        for role, privilege, expected in (
            ("amoeba_app", "SELECT", True),
            ("amoeba_app", "INSERT", False),
            ("amoeba_app", "UPDATE", False),
            ("amoeba_app", "DELETE", False),
            ("amoeba_worker", "SELECT", True),
            ("amoeba_worker", "INSERT", True),
            ("amoeba_worker", "UPDATE", True),
            ("amoeba_worker", "DELETE", True),
        ):
            cursor.execute(
                "SELECT has_table_privilege(%s, 'amoeba.scheduled_job_runs', %s)",
                (role, privilege),
            )
            assert cursor.fetchone()[0] is expected, f"{role} {privilege}"
