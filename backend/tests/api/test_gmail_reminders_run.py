"""The automatic payment reminders, against a real database.

`test_gmail_sender.py` proves what a reminder says, against a fake session.
What it could not prove is the thing that was broken: the scheduler route ran
the reminder query as `amoeba_worker` with no business set, RLS answered "no
invoices", and no automatic reminder was ever sent. (The query also named
`invoices.customer_email`, a column that does not exist.)

These tests run the scheduler's path end to end — discovery as the worker,
each business under its own context as `amoeba_app` — and assert the role and
business on every per-business read, because a test that quietly ran as the
table owner would pass with RLS switched off. Gmail itself is a fake transport.
"""

from __future__ import annotations

import base64
import email
import email.header
from collections.abc import AsyncIterator, Iterator
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.config import Environment, Settings
from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database, get_session
from amoeba_api.main import create_app
from amoeba_api.services import gmail_sender

ALPHA = UUID("10000000-0000-0000-0000-0000000000d1")
BETA = UUID("10000000-0000-0000-0000-0000000000d2")
UNCONNECTED = UUID("10000000-0000-0000-0000-0000000000d3")
OWNER_ALPHA = UUID("40000000-0000-0000-0000-0000000000d4")
OWNER_BETA = UUID("40000000-0000-0000-0000-0000000000d5")
SCHEDULER_TOKEN = "r" * 40

BUSINESSES = {
    ALPHA: ("Alpha Co", OWNER_ALPHA, "owner@alpha.test", "payer@alpha-customer.test"),
    BETA: ("Beta Co", OWNER_BETA, "owner@beta.test", "payer@beta-customer.test"),
    UNCONNECTED: ("Quiet Co", None, None, "payer@quiet-customer.test"),
}


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> dict[UUID, UUID]:
    """Three businesses, each with a customer owing an invoice due yesterday.

    Two have a live Gmail connection; the third has none and must be skipped.
    Returns business -> invoice id.
    """
    invoices: dict[UUID, UUID] = {}
    yesterday = date.today() - timedelta(days=1)
    with connection:
        with connection.cursor() as cursor:
            for bid, (name, owner, mailbox, payer) in BUSINESSES.items():
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) VALUES (%s,%s,%s,%s)",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
                )
                if owner is not None:
                    cursor.execute(
                        "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                        "VALUES (%s,%s,'Owner','active')",
                        (owner, owner),
                    )
                    cursor.execute(
                        "INSERT INTO amoeba.gmail_connections "
                        "(business_id, gmail_address, status, connected_by_profile_id) "
                        "VALUES (%s,%s,'active',%s)",
                        (bid, mailbox, owner),
                    )
                customer = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                    "VALUES (%s,%s,'organization',%s)",
                    (customer, bid, f"{name} Customer"),
                )
                cursor.execute(
                    "INSERT INTO amoeba.party_contacts (business_id, party_id, contact_type, value, is_primary) "
                    "VALUES (%s,%s,'email',%s,true)",
                    (bid, customer, payer),
                )
                invoice_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.invoices (id, business_id, invoice_number, customer_id, status, "
                    "issue_date, due_date, currency, total, amount_due) "
                    "VALUES (%s,%s,%s,%s,'posted',%s,%s,'USD',%s,%s)",
                    (invoice_id, bid, "INV-100", customer, yesterday, yesterday,
                     Decimal("250.00"), Decimal("250.00")),
                )
                invoices[bid] = invoice_id
    return invoices


@pytest.fixture()
async def seeded(clean_database) -> AsyncIterator[tuple[async_sessionmaker[AsyncSession], dict[UUID, UUID]]]:
    invoices = _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False), invoices
    await engine.dispose()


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

    async def post(self, _url: str, headers: dict | None = None, json: dict | None = None) -> _Response:
        self.sent.append(email.message_from_bytes(base64.urlsafe_b64decode(json["raw"] + "==")))
        return _Response()

    def recipients(self) -> list[str]:
        return sorted(message["To"] for message in self.sent)


@pytest.fixture()
def gmail(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeGmail, list[tuple[str, str]]]:
    """A fake Gmail, and a token lookup that records the role and business it ran under."""
    transport = _FakeGmail()
    contexts: list[tuple[str, str]] = []

    async def token(session, _settings, *, connection_id):
        row = (await session.execute(text(
            "SELECT current_user, current_setting('app.business_id', true)"
        ))).one()
        contexts.append((row[0], row[1]))
        return "access-token"

    monkeypatch.setattr(gmail_sender, "httpx", transport)
    monkeypatch.setattr(gmail_sender, "get_valid_access_token", token)
    return transport, contexts


async def _invoice_state(factory, business_id: UUID, invoice_id: UUID) -> dict:
    async with factory() as session:
        await session.execute(text("SELECT set_config('app.business_id', :b, true)"), {"b": str(business_id)})
        await session.execute(text("SET LOCAL ROLE amoeba_app"))
        row = (await session.execute(text(
            "SELECT last_reminder_sent_at FROM amoeba.invoices WHERE id = :id"
        ), {"id": invoice_id})).mappings().one()
        audits = (await session.execute(text(
            "SELECT action_key, actor_user_id, after_state->>'recipient' AS recipient "
            "FROM amoeba.audit_events WHERE resource_id = :id"
        ), {"id": invoice_id})).mappings().all()
    return {"last_reminder_sent_at": row["last_reminder_sent_at"], "audits": [dict(a) for a in audits]}


# ── The root cause, pinned ────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_as_the_worker_alone_no_invoice_is_visible(seeded, gmail, test_settings) -> None:
    """Why no reminder was ever sent: the old path, run as the old route ran it."""
    factory, _ = seeded
    transport, _ = gmail
    async with factory() as session:
        await session.execute(text("RESET app.business_id"))
        await session.execute(text("SET LOCAL ROLE amoeba_worker"))
        assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_worker"
        assert (await session.execute(text("SELECT count(*) FROM amoeba.invoices"))).scalar_one() == 0
        outcome = await gmail_sender.send_ar_reminders(session, test_settings)
    assert outcome.sent == 0
    assert transport.sent == []


# ── The fix ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_reminders_are_found_and_sent_business_by_business(seeded, gmail, test_settings) -> None:
    factory, invoices = seeded
    transport, contexts = gmail

    async with factory() as session:
        ar, ap = await gmail_sender.send_all_reminders(session, test_settings)

    assert (ar.sent, ar.errors) == (2, [])
    assert (ap.sent, ap.errors) == (0, [])
    # Each business's customer, from that business's own mailbox; the business
    # with no mailbox is not touched.
    assert transport.recipients() == ["payer@alpha-customer.test", "payer@beta-customer.test"]
    senders = {message["To"]: message["From"] for message in transport.sent}
    assert senders["payer@alpha-customer.test"] == "owner@alpha.test"
    assert senders["payer@beta-customer.test"] == "owner@beta.test"
    subject = str(email.header.make_header(email.header.decode_header(transport.sent[0]["Subject"])))
    assert subject.startswith("OVERDUE: Invoice INV-100")
    # Every per-business read ran as amoeba_app with exactly that business set.
    assert sorted(contexts) == sorted([("amoeba_app", str(ALPHA)), ("amoeba_app", str(BETA))])

    for business_id in (ALPHA, BETA):
        state = await _invoice_state(factory, business_id, invoices[business_id])
        assert state["last_reminder_sent_at"] is not None
        owner = BUSINESSES[business_id][1]
        assert state["audits"] == [{
            "action_key": "invoice.reminder_sent",
            "actor_user_id": owner,
            "recipient": BUSINESSES[business_id][3],
        }]
    quiet = await _invoice_state(factory, UNCONNECTED, invoices[UNCONNECTED])
    assert quiet["last_reminder_sent_at"] is None

    # The 24-hour guard: a second run the same day sends nothing more.
    async with factory() as session:
        again, _ = await gmail_sender.send_all_reminders(session, test_settings)
    assert again.sent == 0
    assert len(transport.sent) == 2


@pytest.mark.anyio
async def test_one_business_failing_does_not_stop_the_others(seeded, gmail, test_settings, monkeypatch) -> None:
    factory, invoices = seeded
    transport, _ = gmail
    real = gmail_sender.send_ar_reminders

    async def failing_for_alpha(session, settings, *, business_id=None, limit=None, **kwargs):
        if business_id == ALPHA:
            raise RuntimeError("alpha's books are unreadable today")
        return await real(session, settings, business_id=business_id, limit=limit, **kwargs)

    monkeypatch.setattr(gmail_sender, "send_ar_reminders", failing_for_alpha)
    async with factory() as session:
        ar, _ = await gmail_sender.send_all_reminders(session, test_settings)

    assert ar.sent == 1
    assert ar.errors == [f"business {ALPHA}: RuntimeError"]
    assert transport.recipients() == ["payer@beta-customer.test"]
    assert (await _invoice_state(factory, BETA, invoices[BETA]))["last_reminder_sent_at"] is not None
    assert (await _invoice_state(factory, ALPHA, invoices[ALPHA]))["last_reminder_sent_at"] is None


@pytest.mark.anyio
async def test_a_later_failure_does_not_unmark_a_reminder_already_sent(seeded, gmail, test_settings, monkeypatch) -> None:
    # The AR reminder goes out, then the same business fails at the AP stage.
    # Rolling the business back as a whole would erase the "sent" mark for mail
    # already delivered, and the next run would send it again.
    factory, invoices = seeded
    transport, _ = gmail

    async def ap_fails(session, settings, **kwargs):
        raise RuntimeError("AP stage fell over")

    monkeypatch.setattr(gmail_sender, "send_ap_reminders", ap_fails)
    async with factory() as session:
        await gmail_sender.send_all_reminders(session, test_settings)

    assert "payer@beta-customer.test" in transport.recipients()
    assert (await _invoice_state(factory, BETA, invoices[BETA]))["last_reminder_sent_at"] is not None
    assert (await _invoice_state(factory, ALPHA, invoices[ALPHA]))["last_reminder_sent_at"] is not None


@pytest.mark.anyio
async def test_the_per_run_cap_is_shared_across_businesses(seeded, gmail) -> None:
    factory, _ = seeded
    transport, _ = gmail

    class _Capped:
        reminder_max_per_run = 1

    async with factory() as session:
        ar, _ = await gmail_sender.send_all_reminders(session, _Capped())

    assert ar.sent == 1
    assert len(transport.sent) == 1


@pytest.mark.anyio
async def test_ap_reminders_are_sent_per_business_and_skip_settled_bills(seeded, gmail, test_settings, clean_database) -> None:
    factory, _ = seeded
    transport, contexts = gmail
    yesterday = date.today() - timedelta(days=1)
    with clean_database:
        with clean_database.cursor() as cursor:
            vendor = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                "VALUES (%s,%s,'organization','Paper Supplier')",
                (vendor, ALPHA),
            )
            paid_bill = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.vendor_bills (id, business_id, vendor_id, bill_number, status, "
                "currency, total, amount_due) VALUES (%s,%s,%s,'B-1','paid','USD',80,0)",
                (paid_bill, ALPHA, vendor),
            )
            for message_id, bill in (("m-unpaid", None), ("m-paid", paid_bill)):
                cursor.execute(
                    "INSERT INTO amoeba.email_inbox_items (business_id, gmail_message_id, sender_email, "
                    "classification, extracted_vendor, extracted_amount, extracted_currency, "
                    "extracted_due_date, status, draft_invoice_id) "
                    "VALUES (%s,%s,'bills@supplier.test','bill','Paper Supplier',80,'USD',%s,'approved',%s)",
                    (ALPHA, message_id, yesterday, bill),
                )

    async with factory() as session:
        _, ap = await gmail_sender.send_all_reminders(session, test_settings)

    assert (ap.sent, ap.errors) == (1, [])
    ap_mail = [m for m in transport.sent if m["To"] == "owner@alpha.test"]
    assert len(ap_mail) == 1
    assert all(role == "amoeba_app" for role, _ in contexts)


# ── Discovery: ids only, and only for the worker ──────────────────────────────


@pytest.mark.anyio
async def test_discovery_is_ids_only_and_only_for_the_worker(seeded) -> None:
    factory, _ = seeded
    async with factory() as session:
        await session.execute(text("RESET app.business_id"))
        await session.execute(text("SET LOCAL ROLE amoeba_worker"))
        assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_worker"
        found = await gmail_sender.reminder_businesses(session)
        columns = (await session.execute(text(
            "SELECT * FROM amoeba.gmail_reminder_businesses()"
        ))).keys()
    assert set(found) == {ALPHA, BETA}
    assert list(columns) == ["business_id"]

    async with factory() as session:
        await session.execute(text("SELECT set_config('app.business_id', :b, true)"), {"b": str(ALPHA)})
        await session.execute(text("SET LOCAL ROLE amoeba_app"))
        with pytest.raises(Exception, match="permission denied"):
            await session.execute(text("SELECT * FROM amoeba.gmail_reminder_businesses()"))

    async with factory() as session:
        privileges = (await session.execute(text("""
            SELECT has_function_privilege('amoeba_worker', 'amoeba.gmail_reminder_businesses()', 'EXECUTE'),
                   has_function_privilege('amoeba_app', 'amoeba.gmail_reminder_businesses()', 'EXECUTE'),
                   p.prosecdef, p.proconfig
            FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'amoeba' AND p.proname = 'gmail_reminder_businesses'
        """))).one()
    worker, app, definer, config = privileges
    assert worker is True and app is False and definer is True
    assert "search_path=pg_catalog" in config and "row_security=off" in config


# ── The scheduler route ───────────────────────────────────────────────────────


@pytest.fixture()
def http(clean_database) -> Iterator[tuple[TestClient, dict[UUID, UUID]]]:
    invoices = _seed(clean_database)
    # Reminders are opt-in: with no setting the route answers "paused". These
    # tests are about what it does when it runs, so switch the job on.
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.scheduled_job_settings (job_key, enabled) "
            "VALUES ('gmail_send_reminders', true)"
        )
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        google_scheduler_token=SCHEDULER_TOKEN,
    ))
    app.dependency_overrides[get_database] = lambda: Database.from_engine(engine)

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            yield session

    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, invoices
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def test_the_scheduler_route_now_sends(http, gmail, clean_database) -> None:
    client, invoices = http
    transport, contexts = gmail

    response = client.post(
        "/v1/connectors/gmail/send-reminders", headers={"Authorization": f"Bearer {SCHEDULER_TOKEN}"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"ar_sent": 2, "ap_sent": 0, "errors": []}
    assert transport.recipients() == ["payer@alpha-customer.test", "payer@beta-customer.test"]
    assert {role for role, _ in contexts} == {"amoeba_app"}
    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT business_id FROM amoeba.invoices WHERE last_reminder_sent_at IS NOT NULL ORDER BY business_id"
        )
        assert [row[0] for row in cursor.fetchall()] == [ALPHA, BETA]


def _switch_off(connection, business_id: UUID, key: str) -> None:
    with connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.business_settings (business_id, namespace, settings) "
            "VALUES (%s, 'automation', jsonb_build_object(%s::text, false))",
            (business_id, key),
        )


@pytest.mark.anyio
async def test_a_business_with_auto_reminders_off_is_not_mailed(
    seeded, gmail, test_settings, clean_database
) -> None:
    """A business can turn automatic reminders off; the others still get theirs.

    a live business does, so nothing emails its customers while Claude drafts the
    reminders for a person to send.
    """
    factory, invoices = seeded
    transport, _ = gmail
    _switch_off(clean_database, ALPHA, "auto_reminders")

    async with factory() as session:
        ar, ap = await gmail_sender.send_all_reminders(session, test_settings)

    assert (ar.sent, ar.errors) == (1, [])
    assert transport.recipients() == ["payer@beta-customer.test"]
    assert (await _invoice_state(factory, ALPHA, invoices[ALPHA]))["last_reminder_sent_at"] is None
