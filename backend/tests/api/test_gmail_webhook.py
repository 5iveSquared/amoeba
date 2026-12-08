"""The Gmail push webhook's background task and the transaction it owns.

The bug: the handler passed the request-scoped `AsyncSession` straight into
`background_tasks.add_task`. Since FastAPI 0.106 a `yield` dependency is torn
down *before* background tasks run, and this project is on 0.141.1 — so by the
time `process_new_messages` executed, the session was closed and its connection
was back in the pool. The failure was invisible twice over: a background task's
exception never reaches the client, and the handler wrapped everything in
`except Exception` at WARNING. Push-driven classification has therefore never
worked; only the manual "Sync Gmail" button, which runs inline, did anything.

`TestClient` runs background tasks synchronously after the response, which is
enough to catch exactly that regression.
"""

import base64
import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.v1.endpoints import connectors
from amoeba_api.core.config import Environment, Settings
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_session
from amoeba_api.main import create_app
from amoeba_api.services import deployment_settings, gmail_classifier


SCHEDULER_TOKEN = "w" * 40
WEBHOOK = "/v1/connectors/gmail/webhook"
AUTH = {"Authorization": f"Bearer {SCHEDULER_TOKEN}"}
GMAIL_ADDRESS = "owner@example.com"
TEST_TOKEN_KEY = "webhook-test-token-encryption-key-0123456789"
CONNECTION_ID = UUID("33333333-3333-3333-3333-333333333333")
BUSINESS_ID = UUID("44444444-4444-4444-4444-444444444444")
HISTORY_ID = "987654"


@pytest.fixture(autouse=True)
def _forget_cached_settings() -> Iterator[None]:
    """No test inherits another's view of the deployment settings.

    The Pub/Sub audience is read through a cache that outlives a test by thirty
    seconds, so without this whether the webhook even queries the table would
    depend on which file ran first.
    """
    deployment_settings.invalidate()
    yield
    deployment_settings.invalidate()


def _push_body(history_id: str = HISTORY_ID) -> dict:
    payload = json.dumps(
        {"emailAddress": GMAIL_ADDRESS, "historyId": history_id}
    ).encode()
    return {"message": {"data": base64.b64encode(payload).decode()}}


# ── Session stand-ins ─────────────────────────────────────────────────────────


class _FakeResult:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def mappings(self) -> "_FakeResult":
        return self

    def scalars(self) -> "_FakeResult":
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar_one(self) -> Any:
        return next(iter(self._rows[0].values()))

    def scalar_one_or_none(self) -> Any:
        """None for no row, which is how an unset deployment setting reads.

        The webhook's auth now asks `deployment_settings` for the Pub/Sub
        audience before it decides which check to apply, so this fake has to be
        able to answer "there is no such row" as well as hand back a value.
        """
        if not self._rows:
            return None
        row = self._rows[0]
        return next(iter(row.values())) if isinstance(row, dict) else row


class _Session:
    """Records SQL, commits, rollbacks, and whether it has been closed."""

    def __init__(self, *, name: str, connection_rows: list[dict] | None = None) -> None:
        self.name = name
        self.statements: list[tuple[str, dict]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self._connection_rows = connection_rows or []

    @property
    def sql(self) -> list[str]:
        return [statement for statement, _ in self.statements]

    def ran(self, fragment: str) -> bool:
        return any(fragment in statement for statement in self.sql)

    def index_of(self, fragment: str) -> int:
        for position, statement in enumerate(self.sql):
            if fragment in statement:
                return position
        raise AssertionError(f"{fragment!r} never ran; saw {self.sql}")

    async def execute(self, statement: Any, parameters: dict | None = None) -> _FakeResult:
        assert not self.closed, f"{self.name} session used after close"
        sql = str(statement)
        self.statements.append((sql, dict(parameters or {})))

        if "amoeba.rate_limit_buckets" in sql:
            return _FakeResult([{"request_count": 1}])
        if "FROM amoeba.gmail_connections" in sql:
            return _FakeResult(list(self._connection_rows))
        if "count(*) FROM amoeba.email_inbox_items" in sql:
            return _FakeResult([{"count": 0}])
        return _FakeResult([])

    async def commit(self) -> None:
        assert not self.closed, f"{self.name} session committed after close"
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class _SessionFactory:
    """Stands in for `Database.session_factory`."""

    def __init__(self, session: _Session) -> None:
        self.session = session
        self.opened = 0

    def __call__(self) -> "_SessionContext":
        self.opened += 1
        return _SessionContext(self.session)


class _SessionContext:
    def __init__(self, session: _Session) -> None:
        self._session = session

    async def __aenter__(self) -> _Session:
        return self._session

    async def __aexit__(self, *_exc: Any) -> bool:
        self._session.closed = True
        return False


class _FakeDatabase:
    def __init__(self, factory: _SessionFactory) -> None:
        self.session_factory = factory


@pytest.fixture()
def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict]:
    """A webhook wired to two distinguishable sessions and a recording classifier."""
    connection_row = {
        "id": CONNECTION_ID,
        "business_id": BUSINESS_ID,
        "gmail_address": GMAIL_ADDRESS,
        "is_active": True,
        "last_history_id": "1000",
        "pubsub_watch_expiry": None,
        "token_expires_at": None,
        "created_at": None,
    }
    request_session = _Session(name="request", connection_rows=[connection_row])
    task_session = _Session(name="task")
    factory = _SessionFactory(task_session)

    calls: list[dict] = []
    failure: dict[str, Exception | None] = {"error": None}

    async def fake_process_new_messages(session, settings, **kwargs):
        calls.append(
            {
                "session": session,
                "closed": session.closed,
                "sql_before": list(session.sql),
                **kwargs,
            }
        )
        # Prove the session is genuinely usable, not merely a live object.
        await session.execute("INSERT INTO amoeba.email_inbox_items -- stand-in")
        if failure["error"] is not None:
            raise failure["error"]

    monkeypatch.setattr(
        gmail_classifier, "process_new_messages", fake_process_new_messages
    )

    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        google_scheduler_token=SCHEDULER_TOKEN,
        token_encryption_key=TEST_TOKEN_KEY,
        openapi_enabled=True,
    )
    app = create_app(settings)

    async def provide_session():
        yield request_session

    app.dependency_overrides[get_session] = provide_session
    with TestClient(app, raise_server_exceptions=False) as client:
        # The lifespan installs the real `Database`; replace it now that it exists.
        client.app.state.database = _FakeDatabase(factory)
        yield {
            "client": client,
            "request_session": request_session,
            "task_session": task_session,
            "factory": factory,
            "calls": calls,
            "failure": failure,
        }


# ── The closed-session regression ─────────────────────────────────────────────


def test_webhook_background_task_receives_a_live_session(harness):
    response = harness["client"].post(WEBHOOK, json=_push_body(), headers=AUTH)

    assert response.status_code == 200
    assert harness["factory"].opened == 1, "the task must open its own session"
    call = harness["calls"][0]
    assert call["closed"] is False
    assert call["session"] is harness["task_session"]


def test_webhook_does_not_hand_the_request_session_to_the_background_task(harness):
    """The exact defect: a `yield`-dependency session is gone before the task runs."""
    harness["client"].post(WEBHOOK, json=_push_body(), headers=AUTH)

    assert harness["calls"][0]["session"] is not harness["request_session"]


def test_webhook_background_task_receives_plain_data_not_orm_state(harness):
    harness["client"].post(WEBHOOK, json=_push_body(), headers=AUTH)

    call = harness["calls"][0]
    assert call["connection_id"] == CONNECTION_ID
    assert call["business_id"] == BUSINESS_ID
    assert call["history_id"] == HISTORY_ID
    assert call["last_history_id"] == "1000"


def test_webhook_background_task_commits_inbox_items(harness):
    harness["client"].post(WEBHOOK, json=_push_body(), headers=AUTH)

    task_session = harness["task_session"]
    assert task_session.ran("INSERT INTO amoeba.email_inbox_items")
    assert task_session.commits == 1
    assert task_session.rollbacks == 0
    # And the session it opened was closed again rather than leaked.
    assert task_session.closed is True


def test_webhook_background_task_establishes_tenant_context(harness):
    """The push path used to run as the login role with RLS effectively bypassed."""
    harness["client"].post(WEBHOOK, json=_push_body(), headers=AUTH)

    task_session = harness["task_session"]
    set_business = task_session.index_of("set_config('app.business_id'")
    assume_role = task_session.index_of("SET LOCAL ROLE amoeba_app")
    classify = task_session.index_of("INSERT INTO amoeba.email_inbox_items")

    assert set_business < classify
    assert assume_role < classify
    assert task_session.statements[set_business][1] == {
        "business_id": str(BUSINESS_ID)
    }


def test_webhook_background_task_logs_and_rolls_back_on_failure(harness, caplog):
    harness["failure"]["error"] = RuntimeError("Gmail history fetch exploded")

    with caplog.at_level("ERROR", logger="amoeba_api.api.v1.endpoints.connectors"):
        response = harness["client"].post(WEBHOOK, json=_push_body(), headers=AUTH)

    assert response.status_code == 200
    assert harness["task_session"].rollbacks == 1
    assert harness["task_session"].commits == 0

    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert errors, "a failed push must not be swallowed"
    assert errors[0].exc_info is not None
    assert errors[0].connection_id == str(CONNECTION_ID)


def test_webhook_returns_200_before_processing_completes(harness):
    """Pub/Sub must never be told to retry because classification is slow or broken."""
    harness["failure"]["error"] = RuntimeError("boom")

    response = harness["client"].post(WEBHOOK, json=_push_body(), headers=AUTH)

    assert response.status_code == 200
    # The task ran only after the response was produced.
    assert harness["calls"], "the task still has to run"


def test_webhook_logs_a_greppable_success_line(harness, caplog):
    with caplog.at_level("INFO", logger="amoeba_api.api.v1.endpoints.connectors"):
        harness["client"].post(WEBHOOK, json=_push_body(), headers=AUTH)

    processed = [
        record for record in caplog.records if record.getMessage() == "gmail.push.processed"
    ]
    assert processed, "a silently-dead integration is the failure mode this prevents"
    assert processed[0].connection_id == str(CONNECTION_ID)


# ── Transaction ownership ─────────────────────────────────────────────────────


def test_scan_endpoint_owns_its_transaction(monkeypatch: pytest.MonkeyPatch):
    """`scan_inbox`'s caller commits, matching every other route in the codebase."""
    import inspect

    source = inspect.getsource(connectors.scan_gmail_inbox)
    scan_call = source.index("gmail_classifier.scan_inbox")
    commit_call = source.index("await session.commit()")

    assert scan_call < commit_call


@pytest.mark.xfail(
    reason=(
        "`process_new_messages` and `scan_inbox` still commit sessions they do "
        "not own. `services/gmail_classifier.py` is owned by another change in "
        "this wave; the caller side (this router) already owns the transaction."
    ),
    strict=False,
)
@pytest.mark.parametrize("name", ["process_new_messages", "scan_inbox"])
def test_classifier_does_not_commit_a_session_it_does_not_own(name):
    import inspect

    source = inspect.getsource(getattr(gmail_classifier, name))

    assert "session.commit()" not in source


# ── Database-backed proof ─────────────────────────────────────────────────────


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@pytest.fixture()
def webhook_database(request):
    """The shared `clean_database` harness, skipped instead of errored."""
    try:
        return request.getfixturevalue("clean_database")
    except Exception as error:  # noqa: BLE001 - any harness failure is a skip
        pytest.skip(f"Postgres harness unavailable: {type(error).__name__}: {error}")


@pytest.fixture()
def live_webhook_client(webhook_database, monkeypatch: pytest.MonkeyPatch):
    connection = webhook_database
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status, base_currency
                ) VALUES (%s, 'Push Co', 'Push Co', 'push-co', 'active', 'USD')
                """,
                (BUSINESS_ID,),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.gmail_connections (
                    id, business_id, gmail_address,
                    refresh_token_encrypted, access_token_encrypted, status
                ) VALUES (
                    %s, %s, %s,
                    extensions.pgp_sym_encrypt('refresh', %s),
                    extensions.pgp_sym_encrypt('access', %s), 'active'
                )
                """,
                (CONNECTION_ID, BUSINESS_ID, GMAIL_ADDRESS, TEST_TOKEN_KEY, TEST_TOKEN_KEY),
            )

    async def inserting_process_new_messages(session, settings, **kwargs):
        await session.execute(
            connectors.text(
                """
                INSERT INTO amoeba.email_inbox_items
                    (business_id, gmail_message_id, sender_email, subject, status)
                VALUES (:business_id, :message_id, 'vendor@example.com', 'Invoice', 'pending_review')
                """
            ),
            {"business_id": kwargs["business_id"], "message_id": str(uuid4())},
        )

    monkeypatch.setattr(
        gmail_classifier, "process_new_messages", inserting_process_new_messages
    )

    engine = create_async_engine(_async_database_url(connection), poolclass=NullPool)
    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        google_scheduler_token=SCHEDULER_TOKEN,
        token_encryption_key=TEST_TOKEN_KEY,
    )
    app = create_app(settings)
    app.state.test_database = connection

    async def provide_session():
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            client.app.state.database = Database.from_engine(engine)
            yield client
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def test_webhook_background_task_commits_inbox_items_to_the_database(
    live_webhook_client,
):
    """End to end: rows land after the webhook returns, on a session it opened."""
    response = live_webhook_client.post(WEBHOOK, json=_push_body(), headers=AUTH)

    assert response.status_code == 200

    with live_webhook_client.app.state.test_database:
        with live_webhook_client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM amoeba.email_inbox_items WHERE business_id = %s",
                (BUSINESS_ID,),
            )
            assert cursor.fetchone()[0] == 1
