"""Switching a scheduled job on and off, and running it now, over HTTP.

The Automations screen could only report on the four scheduled jobs; nobody
could start one by hand or stop one. These routes are the controls. What they
must get right, and what these tests pin:

* Only a member holding `deployment.configure` may use them — and that
  permission is install-wide, so holding it in *any* business counts, whichever
  business's screen the person happens to be looking at.
* Run now goes through the same advisory lock as the in-app scheduler, so it
  cannot overlap a scheduled run, and it is refused for a job that is off.
* Its heartbeat row says a person drove it (`manual:`), not a scheduler.
* Payment reminders email real customers, so Run now on them first answers
  with who would be emailed and changes nothing; only `confirm: true` sends.
"""

from __future__ import annotations

import asyncio
import base64
import email
import json
from collections.abc import AsyncIterator, Iterator
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database, get_session
from amoeba_api.main import create_app
from amoeba_api.services import (
    gmail_classifier,
    gmail_sender,
    in_app_scheduler,
    scheduled_job_settings,
    scheduled_jobs,
)

#: The business whose screen is being looked at. The admin is a member here
#: with a role that grants nothing.
SHOP = UUID("12000000-0000-0000-0000-0000000000b1")
#: The admin's other business, where their role does hold `deployment.configure`.
HQ = UUID("12000000-0000-0000-0000-0000000000b2")
ADMIN = UUID("45000000-0000-0000-0000-0000000000b3")
MEMBER = UUID("45000000-0000-0000-0000-0000000000b4")
SCAN = "gmail_scan_all"
REMINDERS = "gmail_send_reminders"
PAYER = "payer@shop-customer.test"


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
    """Two businesses; the admin may configure the deployment only through HQ."""
    with connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
            "VALUES ('deployment.configure','business','high') "
            "ON CONFLICT (permission_key) DO NOTHING"
        )
        for bid, name in ((SHOP, "Shop Co"), (HQ, "HQ Co")):
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                "VALUES (%s,%s,%s,%s)",
                (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
            )
        for profile_id, name in ((ADMIN, "Ada Admin"), (MEMBER, "Mo Member")):
            cursor.execute(
                "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                "VALUES (%s,%s,%s,'active')",
                (profile_id, profile_id, name),
            )

        def member(business_id: UUID, user_id: UUID, *, configure: bool) -> None:
            role_id, membership_id = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles "
                "(id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,%s,%s,'high')",
                (role_id, business_id, f"r{role_id.hex[:8]}", "Role"),
            )
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                "VALUES (%s,%s,%s,'active')",
                (membership_id, business_id, user_id),
            )
            cursor.execute(
                "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                "VALUES (%s,%s,%s)",
                (business_id, membership_id, role_id),
            )
            if configure:
                cursor.execute(
                    "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                    "SELECT %s, %s, id FROM amoeba.permissions "
                    "WHERE permission_key = 'deployment.configure'",
                    (business_id, role_id),
                )

        member(SHOP, ADMIN, configure=False)
        member(HQ, ADMIN, configure=True)
        member(SHOP, MEMBER, configure=False)


def _seed_due_invoice(connection, business_id: UUID, payer: str) -> UUID:
    """A mailbox, and a customer owing an invoice that fell due yesterday."""
    yesterday = date.today() - timedelta(days=1)
    invoice_id, customer = uuid4(), uuid4()
    with connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.gmail_connections "
            "(business_id, gmail_address, status, connected_by_profile_id) "
            "VALUES (%s,%s,'active',%s)",
            (business_id, f"owner@{business_id.hex[-4:]}.test", ADMIN),
        )
        cursor.execute(
            "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
            "VALUES (%s,%s,'organization','A Customer')",
            (customer, business_id),
        )
        cursor.execute(
            "INSERT INTO amoeba.party_contacts "
            "(business_id, party_id, contact_type, value, is_primary) "
            "VALUES (%s,%s,'email',%s,true)",
            (business_id, customer, payer),
        )
        cursor.execute(
            "INSERT INTO amoeba.invoices (id, business_id, invoice_number, customer_id, status, "
            "issue_date, due_date, currency, total, amount_due) "
            "VALUES (%s,%s,'INV-7',%s,'posted',%s,%s,'USD',%s,%s)",
            (invoice_id, business_id, customer, yesterday, yesterday,
             Decimal("250.00"), Decimal("250.00")),
        )
    return invoice_id


def _auto_reminders_off(connection, business_id: UUID) -> None:
    with connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.business_settings (business_id, namespace, settings) "
            "VALUES (%s, 'automation', '{\"auto_reminders\": false}'::jsonb)",
            (business_id,),
        )


def _reminded_at(connection, invoice_id: UUID):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT last_reminder_sent_at FROM amoeba.invoices WHERE id = %s", (invoice_id,)
        )
        value = cursor.fetchone()[0]
    connection.rollback()
    return value


def _runs(connection, job_key: str) -> list[dict]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT ok, summary, error, request_id FROM amoeba.scheduled_job_runs "
            "WHERE job_key = %s ORDER BY started_at",
            (job_key,),
        )
        columns = [column.name for column in cursor.description]
        rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    connection.rollback()
    for row in rows:
        if isinstance(row["summary"], (str, bytes)):
            row["summary"] = json.loads(row["summary"])
    return rows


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
def http(clean_database) -> Iterator[TestClient]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(
        Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused")
    )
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
            yield client
    finally:
        asyncio.run(engine.dispose())


def _overview(client: TestClient, business_id: UUID = SHOP) -> dict:
    response = client.get(f"/v1/businesses/{business_id}/automations")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _job(data: dict, key: str) -> dict:
    return next(job for job in data["scheduled_jobs"] if job["key"] == key)


def _toggle(client: TestClient, key: str, enabled: bool, version: int):
    return client.patch(
        f"/v1/scheduled-jobs/{key}", json={"enabled": enabled, "expected_version": version}
    )


class _Scan:
    """Stands in for the Gmail sweep, so Run now does no real work."""

    def __init__(self) -> None:
        self.calls = 0
        self.entered: asyncio.Event | None = None
        self.release: asyncio.Event | None = None

    async def __call__(self, session, settings):  # noqa: ANN001 - stand-in signature
        self.calls += 1
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            await self.release.wait()
        return gmail_classifier.ScanAllOutcome(scanned=3, found=2, skipped=[], remaining=0)


@pytest.fixture()
def scan(monkeypatch: pytest.MonkeyPatch) -> _Scan:
    fake = _Scan()
    monkeypatch.setattr(gmail_classifier, "scan_all_connections", fake)
    return fake


class _Response:
    def raise_for_status(self) -> None:
        return None


class _FakeGmail:
    """Stands in for `httpx` in `gmail_sender`: records every message posted."""

    def __init__(self) -> None:
        self.sent: list[email.message.Message] = []

    def AsyncClient(self, *_args: Any, **_kwargs: Any) -> "_FakeGmail":  # noqa: N802
        return self

    async def __aenter__(self) -> "_FakeGmail":
        return self

    async def __aexit__(self, *_exc: Any) -> bool:
        return False

    async def post(self, _url: str, headers: dict | None = None, json: dict | None = None):
        self.sent.append(email.message_from_bytes(base64.urlsafe_b64decode(json["raw"] + "==")))
        return _Response()


@pytest.fixture()
def gmail(monkeypatch: pytest.MonkeyPatch) -> _FakeGmail:
    transport = _FakeGmail()

    async def token(_session, _settings, *, connection_id):  # noqa: ANN001
        return "access-token"

    monkeypatch.setattr(gmail_sender, "httpx", transport)
    monkeypatch.setattr(gmail_sender, "get_valid_access_token", token)
    return transport


# ── Who may use the controls ──────────────────────────────────────────────────


def test_toggle_needs_configure_permission(http, scan) -> None:
    _Caller.profile_id = MEMBER

    toggled = _toggle(http, SCAN, False, 0)
    ran = http.post(f"/v1/scheduled-jobs/{SCAN}/run", json={})

    for response in (toggled, ran):
        assert response.status_code == 403, response.text
        assert response.json()["type"].endswith("/permission-denied")
    assert scan.calls == 0
    assert _overview(http)["can_control"] is False
    assert _job(_overview(http), SCAN)["enabled"] is True


def test_configure_held_in_another_business_counts_everywhere(http, clean_database) -> None:
    """Ruling 5: the permission is install-wide.

    The admin holds `deployment.configure` only in HQ and is looking at Shop's
    screen. The tenant context is Shop's by then, which hid HQ's role grants
    from the permission check and offered no switch to the one person who
    could use it.
    """
    assert _overview(http, SHOP)["can_control"] is True
    assert _overview(http, HQ)["can_control"] is True

    response = _toggle(http, SCAN, False, 0)
    assert response.status_code == 200, response.text


# ── On and off ────────────────────────────────────────────────────────────────


def test_toggle_then_overview_shows_it(http) -> None:
    response = _toggle(http, SCAN, False, 0)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["job_key"] == SCAN
    assert data["enabled"] is False
    assert data["version"] == 1
    assert data["changed_by"] == str(ADMIN)
    assert data["changed_at"] is not None

    job = _job(_overview(http), SCAN)
    assert (job["enabled"], job["state"], job["version"]) == (False, "paused", 1)
    assert job["changed_by"] == str(ADMIN)
    assert job["changed_by_name"] == "Ada Admin"
    assert _job(_overview(http), "agent_tasks_run")["changed_by_name"] is None

    # A second change has to quote the version it read.
    stale = _toggle(http, SCAN, True, 0)
    assert stale.status_code == 409
    assert stale.json()["type"].endswith("/version-conflict")
    back_on = _toggle(http, SCAN, True, 1)
    assert back_on.status_code == 200, back_on.text
    assert back_on.json()["data"]["version"] == 2
    assert _job(_overview(http), SCAN)["enabled"] is True


def test_an_unknown_job_is_404(http) -> None:
    assert _toggle(http, "no_such_job", True, 0).status_code == 404
    response = http.post("/v1/scheduled-jobs/no_such_job/run", json={})
    assert response.status_code == 404
    assert response.json()["type"].endswith("/scheduled-job-not-found")


def test_the_body_is_checked(http) -> None:
    assert http.patch(f"/v1/scheduled-jobs/{SCAN}", json={"enabled": True}).status_code == 422
    assert (
        http.patch(
            f"/v1/scheduled-jobs/{SCAN}",
            json={"enabled": True, "expected_version": -1},
        ).status_code
        == 422
    )


# ── Run now ───────────────────────────────────────────────────────────────────


def test_run_now_runs_and_records_manual(http, clean_database, scan) -> None:
    response = http.post(f"/v1/scheduled-jobs/{SCAN}/run", json={})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["ran"] is True
    assert data["result"] == {"scanned": 3, "found": 2, "skipped": [], "remaining": 0}
    assert data["summary"] == {"scanned": 3, "found": 2, "skipped": 0, "remaining": 0}
    assert scan.calls == 1

    runs = _runs(clean_database, SCAN)
    assert len(runs) == 1
    assert runs[0]["ok"] is True
    assert runs[0]["request_id"].startswith(f"manual:{ADMIN}:")
    job = _job(_overview(http), SCAN)
    assert job["mechanism"] == "manual"
    assert job["state"] == "healthy"


def test_mechanism_of_knows_a_manual_run() -> None:
    assert scheduled_jobs.mechanism_of(f"manual:{ADMIN}:abc") == "manual"
    assert scheduled_jobs.manual_request_id(ADMIN, "abc") == f"manual:{ADMIN}:abc"
    assert scheduled_jobs.mechanism_of("in-app-scheduler:abc") == "in_app"
    assert scheduled_jobs.mechanism_of("req_123") == "external"


def test_run_now_refused_while_off(http, clean_database, scan) -> None:
    assert _toggle(http, SCAN, False, 0).status_code == 200

    response = http.post(f"/v1/scheduled-jobs/{SCAN}/run", json={})

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["type"].endswith("/scheduled-job-off")
    assert body["detail"] == "Switch this job on before running it."
    assert scan.calls == 0
    assert _runs(clean_database, SCAN) == []
    # Payment reminders are off by default, so sending them is refused too
    # (the preview, which sends nothing, is not: see below).
    reminders = http.post(
        f"/v1/scheduled-jobs/{REMINDERS}/run", json={"confirm": True, "preview_token": "x"}
    )
    assert reminders.status_code == 409
    assert reminders.json()["type"].endswith("/scheduled-job-off")


def test_run_now_refused_while_locked(http, clean_database, scan) -> None:
    """Another instance's run holds the job's advisory lock: no second run."""
    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (in_app_scheduler.ADVISORY_NAMESPACE, in_app_scheduler.lock_key(SCAN)),
        )
    try:
        response = http.post(f"/v1/scheduled-jobs/{SCAN}/run", json={})
    finally:
        clean_database.rollback()

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["type"].endswith("/scheduled-job-running")
    assert body["detail"] == "This job is already running."
    assert scan.calls == 0

    # Released, it runs.
    assert http.post(f"/v1/scheduled-jobs/{SCAN}/run", json={}).status_code == 200


@pytest.mark.anyio
async def test_turning_off_does_not_cancel_a_running_job(http, clean_database, scan) -> None:
    """Off stops the next run, never the one in progress."""
    scan.entered = asyncio.Event()
    scan.release = asyncio.Event()
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    settings = Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused")
    try:
        running = asyncio.create_task(
            scheduled_job_settings.run_now(
                job_key=SCAN, actor_id=ADMIN, session_factory=factory,
                settings=settings, confirm=False,
            )
        )
        await asyncio.wait_for(scan.entered.wait(), timeout=10)

        # Switched off over HTTP while the sweep is mid-flight.
        response = _toggle(http, SCAN, False, 0)
        assert response.status_code == 200, response.text
        assert response.json()["data"]["enabled"] is False

        scan.release.set()
        outcome = await asyncio.wait_for(running, timeout=10)
    finally:
        await engine.dispose()

    assert outcome["ran"] is True
    assert outcome["result"]["scanned"] == 3
    runs = _runs(clean_database, SCAN)
    assert len(runs) == 1
    assert runs[0]["ok"] is True
    assert runs[0]["summary"].get("paused") is None
    # And it is off for the next one.
    refused = http.post(f"/v1/scheduled-jobs/{SCAN}/run", json={})
    assert refused.status_code == 409


@pytest.mark.anyio
async def test_run_now_service_refuses_an_unknown_job(clean_database) -> None:
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        with pytest.raises(ApplicationError) as caught:
            await scheduled_job_settings.run_now(
                job_key="nope", actor_id=ADMIN, session_factory=factory,
                settings=Settings(
                    environment=Environment.TEST, database_url="postgresql+asyncpg://unused"
                ),
                confirm=True,
            )
    finally:
        await engine.dispose()
    assert caught.value.status_code == 404


# ── Payment reminders: preview, then send ─────────────────────────────────────


def _reminders_on(client: TestClient) -> None:
    response = _toggle(client, REMINDERS, True, 0)
    assert response.status_code == 200, response.text


def _shop_item(invoice: UUID) -> dict:
    return {
        "item_id": f"ar:{invoice}",
        "business_id": str(SHOP),
        "business_name": "Shop Co",
        "kind": "ar",
        "document_number": "INV-7",
        "recipient": PAYER,
        # The connected mailbox the reminder goes out from.
        "sender": f"owner@{SHOP.hex[-4:]}.test",
        "to_own_mailbox": False,
        "amount_due": "250.000000",  # the column's exact scale, as the email says it
        "currency": "USD",
        "due_date": (date.today() - timedelta(days=1)).isoformat(),
    }


def _preview(client: TestClient) -> dict:
    response = client.post(f"/v1/scheduled-jobs/{REMINDERS}/run", json={})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["preview"] is True
    return data


def _confirm(client: TestClient, token: str | None):
    body: dict[str, Any] = {"confirm": True}
    if token is not None:
        body["preview_token"] = token
    return client.post(f"/v1/scheduled-jobs/{REMINDERS}/run", json=body)


def test_reminders_run_now_previews_without_confirm(http, clean_database, gmail) -> None:
    invoice = _seed_due_invoice(clean_database, SHOP, PAYER)
    # A business that has switched automatic reminders off is not in the list.
    quiet = _seed_due_invoice(clean_database, HQ, "payer@hq-customer.test")
    _auto_reminders_off(clean_database, HQ)
    _reminders_on(http)

    data = _preview(http)

    assert data["would_send"] == [_shop_item(invoice)]
    assert data["preview_token"] == gmail_sender.preview_token([f"ar:{invoice}"])
    # Nothing sent, nothing marked, nothing recorded as a run.
    assert gmail.sent == []
    assert _reminded_at(clean_database, invoice) is None
    assert _reminded_at(clean_database, quiet) is None
    assert _runs(clean_database, REMINDERS) == []


def test_reminders_preview_works_while_off(http, clean_database, gmail) -> None:
    """Off by default, and the person deciding whether to switch them on needs
    to see who would be emailed first. The preview sends nothing, so off does
    not refuse it; sending stays refused."""
    invoice = _seed_due_invoice(clean_database, SHOP, PAYER)

    data = _preview(http)

    assert data["would_send"] == [_shop_item(invoice)]
    refused = _confirm(http, data["preview_token"])
    assert refused.status_code == 409
    assert refused.json()["type"].endswith("/scheduled-job-off")
    assert gmail.sent == []
    assert _reminded_at(clean_database, invoice) is None


def test_reminders_confirm_needs_the_preview_token(http, clean_database, gmail) -> None:
    _seed_due_invoice(clean_database, SHOP, PAYER)
    _reminders_on(http)

    response = _confirm(http, None)

    assert response.status_code == 422, response.text
    assert gmail.sent == []


def test_reminders_confirm_refuses_when_the_list_changed(http, clean_database, gmail) -> None:
    """What is sent is what was shown: a reminder that fell due after the
    preview is a different list, and the person has not seen it."""
    first = _seed_due_invoice(clean_database, SHOP, PAYER)
    _reminders_on(http)
    token = _preview(http)["preview_token"]
    _seed_due_invoice(clean_database, HQ, "payer@hq-customer.test")

    response = _confirm(http, token)

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["type"].endswith("/reminders-changed")
    assert body["detail"] == (
        "The list of reminders changed since you previewed it. Preview again."
    )
    assert gmail.sent == []
    assert _reminded_at(clean_database, first) is None
    assert _runs(clean_database, REMINDERS) == []


def test_reminders_run_now_with_confirm_sends_and_lists(http, clean_database, gmail) -> None:
    invoice = _seed_due_invoice(clean_database, SHOP, PAYER)
    _reminders_on(http)
    token = _preview(http)["preview_token"]

    response = _confirm(http, token)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["ran"] is True
    assert data["result"] == {"ar_sent": 1, "ap_sent": 0, "errors": []}
    assert data["sent"] == [_shop_item(invoice)]
    assert [message["To"] for message in gmail.sent] == [PAYER]
    assert _reminded_at(clean_database, invoice) is not None
    runs = _runs(clean_database, REMINDERS)
    assert len(runs) == 1 and runs[0]["ok"] is True
    assert runs[0]["request_id"].startswith(f"manual:{ADMIN}:")

    # A second preview the same day finds nothing left to send.
    again = http.post(f"/v1/scheduled-jobs/{REMINDERS}/run", json={})
    assert again.json()["data"]["would_send"] == []


@pytest.mark.anyio
async def test_preview_all_reminders_reads_only(clean_database, gmail) -> None:
    """The service itself: a list, and no write anywhere."""
    _seed(clean_database)
    invoice = _seed_due_invoice(clean_database, SHOP, PAYER)
    # And an incoming bill, which is flagged to the business's own mailbox.
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.email_inbox_items (business_id, gmail_message_id, sender_email, "
            "classification, extracted_vendor, extracted_amount, extracted_currency, "
            "extracted_due_date, status) "
            "VALUES (%s,'m-1','bills@supplier.test','bill','Paper Co',80,NULL,%s,'approved')",
            (SHOP, date.today() + timedelta(days=3)),
        )
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            found = await gmail_sender.preview_all_reminders(
                session,
                Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused"),
            )
            await session.rollback()
    finally:
        await engine.dispose()
    assert [(item["kind"], item["recipient"]) for item in found] == [
        ("ar", PAYER),
        ("ap", f"owner@{SHOP.hex[-4:]}.test"),
    ]
    bill = found[1]
    # Sent by, and to, the business's own mailbox, and labelled as such.
    assert bill["sender"] == bill["recipient"] == f"owner@{SHOP.hex[-4:]}.test"
    assert bill["to_own_mailbox"] is True
    assert bill["business_name"] == "Shop Co"
    assert bill["item_id"].startswith("ap:")
    # No bill drafted yet, so no number is invented; the currency is the one
    # the email will name.
    assert bill["document_number"] is None
    assert bill["currency"] == "USD"
    assert bill["due_date"] == (date.today() + timedelta(days=3)).isoformat()
    assert gmail.sent == []
    assert _reminded_at(clean_database, invoice) is None
