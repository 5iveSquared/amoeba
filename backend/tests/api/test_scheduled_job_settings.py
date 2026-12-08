"""Install-wide on/off switches for the scheduled jobs: defaults, versioning, refusals."""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.config import Environment, Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database, get_session
from amoeba_api.main import create_app
from amoeba_api.services import (
    agent_tasks,
    gmail_auth,
    gmail_classifier,
    gmail_sender,
    in_app_scheduler,
    scheduled_jobs,
)
from amoeba_api.services import scheduled_job_settings as settings_service
from amoeba_api.services.scheduled_jobs import SCHEDULED_JOBS

SCHEDULER_TOKEN = "t" * 40


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _run(connection, work):
    async def go():
        engine = create_async_engine(_async_url(connection), poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                result = await work(session)
                await session.commit()
                return result
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_defaults_without_rows(clean_database):
    found = _run(clean_database, settings_service.all_settings)
    assert set(found) == {job.key for job in SCHEDULED_JOBS}
    assert found["gmail_send_reminders"].enabled is False
    for key in ("gmail_scan_all", "agent_tasks_run", "gmail_renew_watches"):
        assert found[key].enabled is True
    assert all(s.version == 0 and s.changed_at is None and s.changed_by is None
               for s in found.values())

    async def check(session):
        return await settings_service.is_enabled(session, "gmail_send_reminders")

    assert _run(clean_database, check) is False


def test_set_enabled_round_trips_and_bumps_version(clean_database):
    actor = uuid4()

    async def work(session):
        first = await settings_service.set_enabled(
            session, job_key="gmail_send_reminders", enabled=True,
            expected_version=0, actor_id=actor,
        )
        second = await settings_service.set_enabled(
            session, job_key="gmail_send_reminders", enabled=False,
            expected_version=1, actor_id=actor,
        )
        enabled_now = await settings_service.is_enabled(session, "gmail_send_reminders")
        stored = (await settings_service.all_settings(session))["gmail_send_reminders"]
        return first, second, enabled_now, stored

    first, second, enabled_now, stored = _run(clean_database, work)
    assert (first.enabled, first.version, first.changed_by) == (True, 1, actor)
    assert first.changed_at is not None
    assert (second.enabled, second.version) == (False, 2)
    assert enabled_now is False
    assert stored == second


def test_stale_version_is_refused(clean_database):
    async def work(session):
        await settings_service.set_enabled(
            session, job_key="gmail_scan_all", enabled=False,
            expected_version=0, actor_id=uuid4(),
        )
        errors = []
        for stale in (0, 5):
            with pytest.raises(ApplicationError) as caught:
                await settings_service.set_enabled(
                    session, job_key="gmail_scan_all", enabled=True,
                    expected_version=stale, actor_id=uuid4(),
                )
            errors.append(caught.value)
        return errors, await settings_service.is_enabled(session, "gmail_scan_all")

    errors, still_enabled = _run(clean_database, work)
    assert all(e.status_code == 409 and e.problem_type == "version-conflict" for e in errors)
    assert still_enabled is False


def test_unknown_job_key_is_404(clean_database):
    async def work(session):
        with pytest.raises(ApplicationError) as caught:
            await settings_service.set_enabled(
                session, job_key="no_such_job", enabled=True,
                expected_version=0, actor_id=uuid4(),
            )
        return caught.value

    error = _run(clean_database, work)
    assert error.status_code == 404
    assert error.problem_type == "scheduled-job-not-found"


def test_defaults_cover_exactly_the_registry():
    assert set(settings_service.DEFAULT_ENABLED) == {job.key for job in SCHEDULED_JOBS}


# -- A job that is off does no work, and the heartbeat says so ----------------


def _switch(connection, job_key: str, enabled: bool) -> None:
    with connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.scheduled_job_settings (job_key, enabled) VALUES (%s, %s) "
            "ON CONFLICT (job_key) DO UPDATE SET enabled = EXCLUDED.enabled",
            (job_key, enabled),
        )


def _runs(connection, job_key: str) -> list[dict]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT ok, summary, error FROM amoeba.scheduled_job_runs "
            "WHERE job_key = %s ORDER BY started_at",
            (job_key,),
        )
        columns = [column.name for column in cursor.description]
        rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    for row in rows:
        if isinstance(row["summary"], (str, bytes)):
            row["summary"] = json.loads(row["summary"])
    return rows


@pytest.fixture()
def http(clean_database) -> Iterator[TestClient]:
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(
        Settings(
            environment=Environment.TEST,
            database_url="postgresql+asyncpg://unused",
            google_scheduler_token=SCHEDULER_TOKEN,
        )
    )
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
            # The heartbeat middleware reaches the database through app state.
            app.state.database = Database.from_engine(engine)
            yield client
    finally:
        asyncio.run(engine.dispose())


def _refuse_all_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every leaf the four routes can reach raises: a paused route must not get there."""

    def tripwire(name: str):
        async def refuse(*_args: Any, **_kwargs: Any):
            raise AssertionError(f"{name} ran although its job is switched off")

        return refuse

    monkeypatch.setattr(gmail_classifier, "scan_all_connections", tripwire("scan_all"))
    monkeypatch.setattr(gmail_sender, "send_all_reminders", tripwire("send_all"))
    monkeypatch.setattr(gmail_auth, "renew_expiring_watches", tripwire("renew"))
    monkeypatch.setattr(agent_tasks, "run_sweeps", tripwire("sweeps"))
    monkeypatch.setattr(agent_tasks, "process_due_tasks", tripwire("due_tasks"))


ROUTES = [
    ("gmail_scan_all", "/v1/connectors/gmail/scan-all"),
    ("agent_tasks_run", "/v1/scheduler/agent-tasks/run"),
    ("gmail_renew_watches", "/v1/connectors/gmail/renew-watches"),
    ("gmail_send_reminders", "/v1/connectors/gmail/send-reminders"),
]


@pytest.mark.parametrize(("job_key", "path"), ROUTES)
def test_paused_route_does_no_work_and_records_paused(
    http, clean_database, monkeypatch, job_key, path
):
    # Reminders are off by default; the other three are switched off explicitly.
    if job_key != "gmail_send_reminders":
        _switch(clean_database, job_key, False)
    _refuse_all_work(monkeypatch)

    response = http.post(path, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"})

    assert response.status_code == 200, response.text
    assert response.json() == {"data": {"paused": True, "job_key": job_key}}
    # Recorded once, by the middleware, as a successful run that says "paused".
    runs = _runs(clean_database, job_key)
    assert len(runs) == 1
    assert runs[0]["ok"] is True
    assert runs[0]["error"] is None
    assert runs[0]["summary"] == {"paused": 1}


def test_a_route_runs_normally_once_switched_back_on(http, clean_database, monkeypatch):
    _switch(clean_database, "gmail_send_reminders", True)
    calls: list[str] = []

    async def send_all(session, settings):  # noqa: ANN001 - stand-in signature
        calls.append("send_all")
        return (
            gmail_sender.ReminderOutcome(sent=0, errors=[]),
            gmail_sender.ReminderOutcome(sent=0, errors=[]),
        )

    monkeypatch.setattr(gmail_sender, "send_all_reminders", send_all)

    response = http.post(
        "/v1/connectors/gmail/send-reminders",
        headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"ar_sent": 0, "ap_sent": 0, "errors": []}
    assert calls == ["send_all"]
    assert _runs(clean_database, "gmail_send_reminders")[0]["summary"].get("paused") is None


def test_summarise_turns_a_paused_body_into_a_paused_count():
    from amoeba_api.services import scheduled_jobs

    assert scheduled_jobs.PAUSED_SUMMARY_KEY == "paused"
    body = {"data": {"paused": True, "job_key": "gmail_scan_all"}}
    assert scheduled_jobs.summarise(body) == {"paused": 1}
    # Only a top-level true means paused; a nested or false flag is dropped as before.
    assert scheduled_jobs.summarise({"data": {"paused": False}}) == {}
    assert scheduled_jobs.summarise({"data": {"inner": {"paused": True}}}) == {}


@pytest.mark.parametrize(("job_key", "path"), ROUTES)
def test_a_route_whose_job_is_already_running_skips_and_records_it(
    http, clean_database, monkeypatch, job_key, path
):
    """A scheduled call that lands while Run now (or another instance) holds the
    job's lock does nothing: two sweeps side by side are two sets of reminders."""
    if job_key == "gmail_send_reminders":
        _switch(clean_database, job_key, True)
    _refuse_all_work(monkeypatch)
    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (in_app_scheduler.ADVISORY_NAMESPACE, in_app_scheduler.lock_key(job_key)),
        )
    try:
        response = http.post(path, headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"})
    finally:
        clean_database.rollback()

    assert response.status_code == 200, response.text
    assert response.json() == {"data": {"skipped": "already_running", "job_key": job_key}}
    runs = _runs(clean_database, job_key)
    assert len(runs) == 1
    assert runs[0]["ok"] is True
    assert runs[0]["summary"] == {scheduled_jobs.SKIPPED_SUMMARY_KEY: 1}


def test_summarise_turns_an_already_running_body_into_a_count():
    body = {"data": {"skipped": "already_running", "job_key": "gmail_scan_all"}}
    assert scheduled_jobs.summarise(body) == {scheduled_jobs.SKIPPED_SUMMARY_KEY: 1}
    # The sweep's own `skipped` list is a count of messages, not a skipped run.
    assert scheduled_jobs.summarise({"data": {"scanned": 1, "skipped": []}}) == {
        "scanned": 1,
        "skipped": 0,
    }
