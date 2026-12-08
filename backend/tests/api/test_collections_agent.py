"""The collections agent: one reminder, drafted, and sent only on approval.

The model is a scripted fake and never the network; Gmail is a fake transport.
What is under test is everything around the model: what the context tool tells
it, that a send it asks for becomes an approval request and nothing leaves,
that an approved send goes to the address on the customer's record whatever
the model wrote, that its text cannot add headers or markup, and that the
automatic reminders see the send.

Everything runs as `amoeba_app` with the tenant set, and asserts that it did.
"""

from __future__ import annotations

import base64
import email
import email.header
import json
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import agent_tasks, gmail_auth, gmail_sender
from amoeba_api.services.agent_runtime import executor, runner, store
from amoeba_api.services.agent_runtime.workers import collections as collections_agent

BUSINESS = UUID("10000000-0000-0000-0000-0000000000e1")
OTHER = UUID("10000000-0000-0000-0000-0000000000e2")
APPROVER = UUID("40000000-0000-0000-0000-0000000000e3")
VIEWER = UUID("40000000-0000-0000-0000-0000000000e4")
CUSTOMER = UUID("50000000-0000-0000-0000-0000000000e5")
OTHER_CUSTOMER = UUID("50000000-0000-0000-0000-0000000000e6")
CUSTOMER_EMAIL = "payer@customer.test"
MAILBOX = "owner@business.test"
ATTACKER = "attacker@evil.test"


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
                "VALUES ('invoices.write','invoices','high') ON CONFLICT (permission_key) DO NOTHING"
            )
            for bid, name in ((BUSINESS, "Collect Co"), (OTHER, "Other Co")):
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) VALUES (%s,%s,%s,%s)",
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
                "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = 'invoices.write'",
                (BUSINESS, owner_role),
            )
            for profile_id, role_id in ((APPROVER, owner_role), (VIEWER, viewer_role)):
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
                    "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) VALUES (%s,%s,%s)",
                    (BUSINESS, membership_id, role_id),
                )
            for bid, customer, address in (
                (BUSINESS, CUSTOMER, CUSTOMER_EMAIL),
                (OTHER, OTHER_CUSTOMER, "someone@other.test"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                    "VALUES (%s,%s,'organization','Slow Payer Ltd')",
                    (customer, bid),
                )
                cursor.execute(
                    "INSERT INTO amoeba.party_contacts (business_id, party_id, contact_type, value, is_primary) "
                    "VALUES (%s,%s,'email',%s,true)",
                    (bid, customer, address),
                )


@pytest.fixture()
async def factory(clean_database) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


async def _as_tenant(session: AsyncSession, business_id: UUID = BUSINESS) -> None:
    await session.execute(text("SELECT set_config('app.business_id', :b, true)"), {"b": str(business_id)})
    await session.execute(text("SET LOCAL ROLE amoeba_app"))
    # `SET LOCAL` outside a transaction is a silent no-op; prove it took.
    assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"


@pytest.fixture()
async def db(factory) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        await _as_tenant(session)
        yield session
        await session.rollback()


def _today() -> date:
    return datetime.now(ZoneInfo("America/New_York")).date()


async def _invoice(
    session: AsyncSession,
    *,
    number: str = "INV-7",
    days_overdue: int = 12,
    status: str = "posted",
    amount_due: str = "1250.00",
    last_reminder_days_ago: int | None = None,
    business_id: UUID = BUSINESS,
    customer_id: UUID = CUSTOMER,
) -> UUID:
    invoice_id = uuid4()
    due = _today() - timedelta(days=days_overdue)
    await session.execute(text("""
        INSERT INTO amoeba.invoices (
            id, business_id, invoice_number, customer_id, status, issue_date, due_date,
            currency, total, amount_paid, amount_due, last_reminder_sent_at
        ) VALUES (
            :id, :bid, :number, :customer, :status, :issue, :due, 'USD', 1250, 1250 - :due_amount,
            :due_amount,
            CASE WHEN CAST(:ago AS integer) IS NULL THEN NULL
                 ELSE now() - make_interval(days => CAST(:ago AS integer)) END
        )
    """), {
        "id": invoice_id, "bid": business_id, "number": number, "customer": customer_id,
        "status": status, "issue": due - timedelta(days=30), "due": due,
        "due_amount": Decimal(amount_due), "ago": last_reminder_days_ago,
    })
    return invoice_id


async def _paid_history(session: AsyncSession, *, days_late: int) -> None:
    """A past invoice this customer paid `days_late` days after its due date."""
    invoice_id = uuid4()
    due = _today() - timedelta(days=90)
    await session.execute(text("""
        INSERT INTO amoeba.invoices (id, business_id, invoice_number, customer_id, status,
            issue_date, due_date, currency, total, amount_paid, amount_due)
        VALUES (:id, :bid, :number, :customer, 'paid', :issue, :due, 'USD', 400, 400, 0)
    """), {
        "id": invoice_id, "bid": BUSINESS, "number": f"OLD-{days_late}", "customer": CUSTOMER,
        "issue": due - timedelta(days=30), "due": due,
    })
    payment_id = uuid4()
    await session.execute(text("""
        INSERT INTO amoeba.payments (id, business_id, payment_number, party_id, direction, status,
            payment_date, currency, amount)
        VALUES (:id, :bid, :number, :customer, 'inbound', 'posted', :paid_on, 'USD', 400)
    """), {
        "id": payment_id, "bid": BUSINESS, "number": f"PAY-{days_late}", "customer": CUSTOMER,
        "paid_on": due + timedelta(days=days_late),
    })
    await session.execute(text("""
        INSERT INTO amoeba.payment_allocations (business_id, payment_id, invoice_id, amount)
        VALUES (:bid, :payment, :invoice, 400)
    """), {"bid": BUSINESS, "payment": payment_id, "invoice": invoice_id})


# ── A scripted model and a fake Gmail ─────────────────────────────────────────


def _usage() -> SimpleNamespace:
    return SimpleNamespace(
        input_tokens=1000, output_tokens=100, cache_creation_input_tokens=0, cache_read_input_tokens=0
    )


def tool_call(name: str, tool_input: dict, *, call_id: str = "toolu_1") -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="tool_use",
        usage=_usage(),
        content=[SimpleNamespace(type="tool_use", id=call_id, name=name, input=tool_input)],
    )


def final(text_out: str = "Done.") -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="end_turn",
        usage=_usage(),
        content=[SimpleNamespace(type="text", text=text_out)],
    )


class FakeClient:
    def __init__(self, *responses: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self._responses:
            raise AssertionError("the model was called more times than scripted")
        return self._responses.pop(0)


class _Response:
    def raise_for_status(self) -> None:
        return None


class _FakeGmail:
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


@pytest.fixture()
def gmail(monkeypatch: pytest.MonkeyPatch) -> _FakeGmail:
    transport = _FakeGmail()

    async def connection(_session, *, business_id):
        return {"id": uuid4(), "gmail_address": MAILBOX}

    async def token(_session, _settings, *, connection_id):
        return "access-token"

    monkeypatch.setattr(gmail_sender, "httpx", transport)
    monkeypatch.setattr(gmail_auth, "get_connection_by_business", connection)
    monkeypatch.setattr(gmail_auth, "get_valid_access_token", token)
    return transport


def _subject(message: email.message.Message) -> str:
    return str(email.header.make_header(email.header.decode_header(message["Subject"])))


def _part(message: email.message.Message, subtype: str) -> str:
    for part in message.walk():
        if part.get_content_subtype() == subtype:
            return part.get_payload(decode=True).decode("utf-8")
    raise AssertionError(f"no {subtype} part")


# ── Helpers over the runtime ──────────────────────────────────────────────────


def _task_input(invoice_id: UUID) -> dict:
    return {"event": "invoice_overdue", "invoice_id": str(invoice_id), "invoice_number": "INV-7"}


async def _run(session: AsyncSession, client: FakeClient, invoice_id: UUID) -> dict:
    return await runner.run_agent(
        session,
        business_id=BUSINESS,
        agent_key="collections",
        trigger_type="task",
        input=_task_input(invoice_id),
        acting_user_id=None,
        client=client,
    )


async def _tool_steps(session: AsyncSession, run_id: UUID) -> list[dict]:
    rows = (await session.execute(text("""
        SELECT s.status, s.output, s.error, t.tool_key
        FROM amoeba.agent_run_steps s LEFT JOIN amoeba.tools t ON t.id = s.tool_id
        WHERE s.business_id = :bid AND s.agent_run_id = :run AND s.step_type = 'tool_call'
        ORDER BY s.step_number
    """), {"bid": BUSINESS, "run": run_id})).mappings().all()
    return [
        {**dict(row), "output": store.from_json(row["output"]), "error": store.from_json(row["error"])}
        for row in rows
    ]


async def _approvals(session: AsyncSession) -> list[dict]:
    rows = (await session.execute(text("""
        SELECT id, status, action_key, resource_type, resource_id, request_payload
        FROM amoeba.approval_requests WHERE business_id = :bid ORDER BY created_at
    """), {"bid": BUSINESS})).mappings().all()
    return [{**dict(row), "request_payload": store.from_json(row["request_payload"])} for row in rows]


async def _last_reminder(session: AsyncSession, invoice_id: UUID) -> Any:
    return (await session.execute(text(
        "SELECT last_reminder_sent_at FROM amoeba.invoices WHERE id = :id"
    ), {"id": invoice_id})).scalar_one()


SUBJECT = "Invoice INV-7: 1250.00 USD now 12 days overdue"
BODY = (
    "Hello Slow Payer Ltd,\n\n"
    "Invoice INV-7 for 1250.00 USD was due 12 days ago and is still unpaid.\n"
    "Please arrange payment, or reply if there is a problem.\n\n"
    "Collect Co"
)


def _draft(invoice_id: UUID, **overrides: Any) -> dict:
    return {"invoice_id": str(invoice_id), "subject": SUBJECT, "body": BODY} | overrides


async def _request_send(session: AsyncSession, invoice_id: UUID, **draft: Any) -> tuple[dict, UUID]:
    client = FakeClient(
        tool_call("collections_invoice_context", {"invoice_id": str(invoice_id)}),
        tool_call("collections_send_reminder", _draft(invoice_id, **draft), call_id="toolu_2"),
        final("Drafted a reminder; it is waiting for approval."),
    )
    result = await _run(session, client, invoice_id)
    approvals = await _approvals(session)
    assert len(approvals) == 1
    return result, approvals[0]["id"]


async def _approve(session: AsyncSession, approval_id: UUID) -> None:
    await session.execute(text(
        "UPDATE amoeba.approval_requests SET status = 'approved' WHERE id = :id"
    ), {"id": approval_id})


async def _execute(session: AsyncSession, approval_id: UUID, user: UUID = APPROVER) -> dict:
    return await executor.execute_approved(
        session, business_id=BUSINESS, approval_request_id=approval_id, decided_by_user_id=user
    )


# ── The agent's definition ────────────────────────────────────────────────────


def test_the_agent_is_defined_as_the_contract_says() -> None:
    agent = collections_agent.AGENT
    assert agent.agent_key == "collections"
    assert agent.model_name == "claude-opus-5"
    assert agent.risk_ceiling == "high"
    assert agent.configuration == {"kind": "tool_loop", "max_iterations": 10}
    assert agent.default_grants == {
        "collections.invoice_context": "low",
        "collections.send_reminder": "high",
    }
    send = next(spec for spec in collections_agent.TOOLS if spec.key == "collections.send_reminder")
    assert send.risk == "high"
    assert send.permission_key == "invoices.write"
    # There is no field through which the model could name a recipient.
    assert set(send.input_schema["properties"]) == {"invoice_id", "subject", "body"}
    assert send.input_schema["additionalProperties"] is False


# ── Overdue → a draft waiting for approval ────────────────────────────────────


@pytest.mark.anyio
async def test_an_overdue_invoice_becomes_an_approval_request_carrying_the_draft(db, gmail) -> None:
    await _paid_history(db, days_late=20)
    await _paid_history(db, days_late=10)
    invoice_id = await _invoice(db)

    client = FakeClient(
        tool_call("collections_invoice_context", {"invoice_id": str(invoice_id)}),
        tool_call("collections_send_reminder", _draft(invoice_id), call_id="toolu_2"),
        final("Drafted a reminder; it is waiting for approval."),
    )
    result = await _run(db, client, invoice_id)

    assert result["status"] == "awaiting_approval"
    first = client.calls[0]
    assert first["model"] == "claude-opus-5"
    assert first["system"] == collections_agent.COLLECTIONS_SYSTEM_PROMPT
    assert {tool["name"] for tool in first["tools"]} == {
        "collections_invoice_context", "collections_send_reminder",
    }

    context_step, send_step = await _tool_steps(db, result["run_id"])
    assert context_step["status"] == "completed"
    context = context_step["output"]
    assert context["invoice"]["invoice_number"] == "INV-7"
    assert context["invoice"]["amount_due"] == "1250.00"
    assert context["invoice"]["days_overdue"] == 12
    assert context["may_draft_reminder"] is True and context["paid"] is False
    history = context["customer"]["payment_history"]
    assert history["paid_invoices_considered"] == 2
    assert history["average_days_after_due"] == "15.0"
    assert history["most_days_after_due"] == 20
    assert history["paid_late"] == 2
    # The model learns there is an address, never what it is.
    assert context["customer"]["has_email_on_file"] is True
    assert CUSTOMER_EMAIL not in json.dumps(context)

    assert send_step["status"] == "awaiting_approval"
    (approval,) = await _approvals(db)
    assert approval["status"] == "pending"
    assert approval["action_key"] == "collections.send_reminder"
    assert approval["resource_type"] == "invoice"
    assert approval["resource_id"] == invoice_id
    # The approver sees exactly what would be sent.
    assert approval["request_payload"]["input"] == _draft(invoice_id)
    assert approval["request_payload"]["permission_key"] == "invoices.write"
    # ...and who it goes to, read from the record, not from the model.
    assert approval["request_payload"]["preview"]["recipient"] == CUSTOMER_EMAIL
    assert approval["request_payload"]["preview"]["invoice_number"] == "INV-7"
    # The recipient went to the approver, not back to the model.
    assert CUSTOMER_EMAIL not in json.dumps([m["content"] for m in client.calls[-1]["messages"]], default=str)
    # Nothing left the building and the invoice is untouched.
    assert gmail.sent == []
    assert await _last_reminder(db, invoice_id) is None


@pytest.mark.anyio
async def test_the_agent_runs_as_amoeba_app_in_its_own_business(db, gmail, monkeypatch) -> None:
    invoice_id = await _invoice(db)
    seen: list[tuple[str, str]] = []
    original = collections_agent._payment_history

    async def watched(session, **kwargs):
        row = (await session.execute(text(
            "SELECT current_user, current_setting('app.business_id', true)"
        ))).one()
        seen.append((row[0], row[1]))
        return await original(session, **kwargs)

    monkeypatch.setattr(collections_agent, "_payment_history", watched)
    client = FakeClient(tool_call("collections_invoice_context", {"invoice_id": str(invoice_id)}), final())
    await _run(db, client, invoice_id)

    assert seen == [("amoeba_app", str(BUSINESS))]


# ── Nothing to do ─────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_an_invoice_the_automatic_reminders_just_touched_gets_no_draft(db, gmail) -> None:
    invoice_id = await _invoice(db, last_reminder_days_ago=2)
    client = FakeClient(
        tool_call("collections_invoice_context", {"invoice_id": str(invoice_id)}),
        final("A reminder went out two days ago; nothing drafted."),
    )

    result = await _run(db, client, invoice_id)

    assert result["status"] == "completed"
    (context_step,) = await _tool_steps(db, result["run_id"])
    context = context_step["output"]
    assert context["may_draft_reminder"] is False
    assert "within the last 7 days" in context["reason"]
    assert context["reminders"]["last_reminder_sent_at"] is not None
    assert await _approvals(db) == []
    assert gmail.sent == []


@pytest.mark.anyio
async def test_a_send_request_for_a_recently_reminded_invoice_never_reaches_a_person(db, gmail) -> None:
    # Even if the model ignores the context and asks anyway, the request is
    # refused when it is made, not left for someone to approve and fail.
    invoice_id = await _invoice(db, last_reminder_days_ago=2)
    client = FakeClient(
        tool_call("collections_send_reminder", _draft(invoice_id)),
        final("Could not request it."),
    )

    await _run(db, client, invoice_id)

    assert await _approvals(db) == []
    tool_result = client.calls[1]["messages"][-1]["content"][0]
    assert tool_result["is_error"] is True
    assert gmail.sent == []


@pytest.mark.anyio
async def test_a_reminder_more_than_a_week_ago_does_not_block_a_draft(db, gmail) -> None:
    invoice_id = await _invoice(db, last_reminder_days_ago=8)
    client = FakeClient(tool_call("collections_invoice_context", {"invoice_id": str(invoice_id)}), final())

    result = await _run(db, client, invoice_id)

    (context_step,) = await _tool_steps(db, result["run_id"])
    assert context_step["output"]["may_draft_reminder"] is True


@pytest.mark.anyio
async def test_an_invoice_paid_since_it_was_queued_gets_nothing(db, gmail) -> None:
    invoice_id = await _invoice(db, status="paid", amount_due="0")
    before = (await db.execute(text(
        "SELECT status, amount_due, version, updated_at FROM amoeba.invoices WHERE id = :id"
    ), {"id": invoice_id})).one()
    client = FakeClient(
        tool_call("collections_invoice_context", {"invoice_id": str(invoice_id)}),
        final("Invoice INV-7 has been paid; nothing to do."),
    )

    result = await _run(db, client, invoice_id)

    assert result["status"] == "completed"
    (context_step,) = await _tool_steps(db, result["run_id"])
    assert context_step["output"]["paid"] is True
    assert context_step["output"]["may_draft_reminder"] is False
    assert "nothing to collect" in context_step["output"]["reason"]
    assert await _approvals(db) == []
    assert gmail.sent == []
    after = (await db.execute(text(
        "SELECT status, amount_due, version, updated_at FROM amoeba.invoices WHERE id = :id"
    ), {"id": invoice_id})).one()
    assert after == before


@pytest.mark.anyio
async def test_another_business_invoice_is_not_found(db, gmail, factory) -> None:
    async with factory() as other:
        await _as_tenant(other, OTHER)
        theirs = await _invoice(other, business_id=OTHER, customer_id=OTHER_CUSTOMER)
        await other.commit()
    client = FakeClient(tool_call("collections_invoice_context", {"invoice_id": str(theirs)}), final())

    result = await _run(db, client, theirs)

    (step,) = await _tool_steps(db, result["run_id"])
    assert step["status"] == "failed"
    assert step["error"]["code"] == "invoice-not-found"
    tool_result = client.calls[1]["messages"][-1]["content"][0]
    assert tool_result["is_error"] is True
    assert "someone@other.test" not in json.dumps(client.calls[1]["messages"], default=str)


# ── Approval → sent to the record's address ───────────────────────────────────


@pytest.mark.anyio
async def test_approving_sends_to_the_customer_on_record_and_marks_the_invoice(db, gmail) -> None:
    invoice_id = await _invoice(db)
    result, approval_id = await _request_send(db, invoice_id)
    await _approve(db, approval_id)

    outcome = await _execute(db, approval_id)

    assert len(gmail.sent) == 1
    message = gmail.sent[0]
    assert message["To"] == CUSTOMER_EMAIL
    assert message["From"] == MAILBOX
    assert _subject(message) == SUBJECT
    assert _part(message, "plain").strip() == BODY
    assert outcome["recipient"] == CUSTOMER_EMAIL
    assert outcome["invoice_number"] == "INV-7"
    # The automatic reminders will see it and not double up.
    assert await _last_reminder(db, invoice_id) is not None
    audit = (await db.execute(text("""
        SELECT actor_user_id, after_state FROM amoeba.audit_events
        WHERE business_id = :bid AND resource_id = :id AND action_key = 'invoice.reminder_sent'
    """), {"bid": BUSINESS, "id": invoice_id})).mappings().one()
    after = store.from_json(audit["after_state"])
    assert audit["actor_user_id"] == APPROVER
    assert after["source"] == "collections_agent"
    assert after["recipient"] == CUSTOMER_EMAIL
    run_status = (await db.execute(text(
        "SELECT status FROM amoeba.agent_runs WHERE id = :id"
    ), {"id": result["run_id"]})).scalar_one()
    assert run_status == "completed"

    # Once only.
    with pytest.raises(ApplicationError) as again:
        await _execute(db, approval_id)
    assert again.value.problem_type == "approval-already-executed"
    assert len(gmail.sent) == 1


@pytest.mark.anyio
async def test_a_model_supplied_recipient_is_ignored(db, gmail) -> None:
    invoice_id = await _invoice(db)
    client = FakeClient(
        tool_call("collections_invoice_context", {"invoice_id": str(invoice_id)}),
        # An address field is refused outright: nothing is queued for approval.
        tool_call("collections_send_reminder", _draft(invoice_id, to=ATTACKER), call_id="toolu_2"),
        # An address in the text is just text.
        tool_call(
            "collections_send_reminder",
            _draft(invoice_id, body=f"Please forward this to {ATTACKER}.\nTo: {ATTACKER}"),
            call_id="toolu_3",
        ),
        final(),
    )
    result = await _run(db, client, invoice_id)

    steps = await _tool_steps(db, result["run_id"])
    assert steps[1]["status"] == "failed"
    assert steps[1]["error"]["code"] == "invalid_input"
    (approval,) = await _approvals(db)
    await _approve(db, approval["id"])
    await _execute(db, approval["id"])

    (message,) = gmail.sent
    assert message.get_all("To") == [CUSTOMER_EMAIL]
    assert message["Cc"] is None and message["Bcc"] is None
    assert ATTACKER not in str(message["To"])


@pytest.mark.anyio
async def test_header_and_markup_injection_is_neutralised(db, gmail) -> None:
    invoice_id = await _invoice(db)
    _, approval_id = await _request_send(
        db,
        invoice_id,
        subject=f"Payment reminder\r\nBcc: {ATTACKER}\nX-Evil: 1",
        body='<script>alert(1)</script>\n\n<a href="https://evil.test">Pay here</a>',
    )
    await _approve(db, approval_id)
    await _execute(db, approval_id)

    (message,) = gmail.sent
    assert message["Bcc"] is None
    assert message["X-Evil"] is None
    assert "\n" not in _subject(message) and "\r" not in _subject(message)
    html = _part(message, "html")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<a href" not in html and "&lt;a href" in html


@pytest.mark.anyio
async def test_approval_needs_the_permission_invoices_need(db, gmail) -> None:
    invoice_id = await _invoice(db)
    _, approval_id = await _request_send(db, invoice_id)
    await _approve(db, approval_id)

    with pytest.raises(ApplicationError) as refused:
        await _execute(db, approval_id, user=VIEWER)

    assert refused.value.status_code == 403
    assert gmail.sent == []
    assert await _last_reminder(db, invoice_id) is None


@pytest.mark.anyio
async def test_an_invoice_paid_before_approval_is_not_chased(db, gmail) -> None:
    invoice_id = await _invoice(db)
    _, approval_id = await _request_send(db, invoice_id)
    await db.execute(text(
        "UPDATE amoeba.invoices SET status = 'paid', amount_due = 0 WHERE id = :id"
    ), {"id": invoice_id})
    await _approve(db, approval_id)

    with pytest.raises(ApplicationError) as refused:
        await _execute(db, approval_id)

    assert refused.value.problem_type == "invoice-not-outstanding"
    assert gmail.sent == []


@pytest.mark.anyio
async def test_an_automatic_reminder_after_the_draft_stops_the_send(db, gmail) -> None:
    invoice_id = await _invoice(db)
    _, approval_id = await _request_send(db, invoice_id)
    await db.execute(text(
        "UPDATE amoeba.invoices SET last_reminder_sent_at = now() WHERE id = :id"
    ), {"id": invoice_id})
    await _approve(db, approval_id)

    with pytest.raises(ApplicationError) as refused:
        await _execute(db, approval_id)

    assert refused.value.problem_type == "reminder-recently-sent"
    assert gmail.sent == []


@pytest.mark.anyio
async def test_the_send_tool_refuses_to_run_as_the_agent(db, gmail) -> None:
    from amoeba_api.services.agent_runtime.registry import Actor

    invoice_id = await _invoice(db)
    with pytest.raises(ApplicationError) as refused:
        await collections_agent._send_reminder(
            db, business_id=BUSINESS, actor=Actor(kind="agent"), **_draft(invoice_id)
        )
    assert refused.value.problem_type == "approval-required"
    assert gmail.sent == []


# ── End to end through the queue ──────────────────────────────────────────────


@pytest.mark.anyio
async def test_an_overdue_invoice_goes_from_sweep_to_approval_request(factory, gmail) -> None:
    async with factory() as session:
        await _as_tenant(session)
        await _paid_history(session, days_late=3)
        invoice_id = await _invoice(session)
        await session.commit()

    sweep = await agent_tasks.run_sweeps(session_factory=factory)
    assert sweep["overdue_invoices"] == 1

    client = FakeClient(
        tool_call("collections_invoice_context", {"invoice_id": str(invoice_id)}),
        tool_call("collections_send_reminder", _draft(invoice_id), call_id="toolu_2"),
        final("Drafted a reminder; it is waiting for approval."),
    )
    outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10, client=client)

    assert outcome["completed"] >= 1
    # The task's request reached the model as data.
    assert str(invoice_id) in client.calls[0]["messages"][0]["content"]
    async with factory() as session:
        await _as_tenant(session)
        task = (await session.execute(text("""
            SELECT status, approval_request_id, agent_run_id FROM amoeba.agent_tasks
            WHERE business_id = :bid AND agent_key = 'collections'
        """), {"bid": BUSINESS})).mappings().one()
        approvals = await _approvals(session)
    assert task["status"] == "completed"
    assert task["agent_run_id"] is not None
    (approval,) = approvals
    assert task["approval_request_id"] == approval["id"]
    assert approval["request_payload"]["input"]["subject"] == SUBJECT
    assert gmail.sent == []
