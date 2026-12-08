"""Tests for the Gmail sender service.

Assertions are made against the **decoded MIME payload** — the bytes
`_build_mime_message` base64-encodes and hands to Gmail — rather than against
the intermediate strings, because that is what a recipient's mail client
actually renders. A test that checked the f-string would not have caught the
bug this file exists to prevent.

Two values in here are attacker-controlled and are treated as such throughout:
`customer_name`, which reaches the database via the unauthenticated storefront
checkout, and `extracted_vendor`, which is model output derived from an email a
stranger sent.

The reminder queries are exercised against a fake session, so the row filtering
itself is asserted as SQL rather than as behaviour. That is a real limit: these
tests prove the predicate is in the statement, not that Postgres applies it as
intended. The end-to-end proof belongs with the database-backed suite.
"""

from __future__ import annotations

import base64
import email
import email.header
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import gmail_sender
from amoeba_api.services.gmail_sender import (
    DEFAULT_MAX_REMINDERS_PER_RUN,
    _build_mime_message,
    _header_safe,
    send_ap_reminders,
    send_ar_reminders,
)

BUSINESS_ID = uuid4()
PROFILE_ID = uuid4()
CONN_ID = uuid4()

XSS_NAME = "<img src=x onerror=alert(1)>"
CRLF_VENDOR = "Acme\r\nBcc: attacker@example.com"


# ── Decoding helpers ──────────────────────────────────────────────────────────


def _decode(raw: str) -> email.message.Message:
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=="))


def _subject(msg: email.message.Message) -> str:
    return str(email.header.make_header(email.header.decode_header(msg["Subject"])))


def _part(msg: email.message.Message, subtype: str) -> str:
    for part in msg.walk():
        if part.get_content_subtype() == subtype:
            return part.get_payload(decode=True).decode("utf-8")
    raise AssertionError(f"no {subtype} part in message")


# ── Fakes ─────────────────────────────────────────────────────────────────────


class _Result:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def mappings(self) -> "_Result":
        return self

    def all(self) -> list[dict]:
        return list(self._rows)


class _Session:
    """Answers the one SELECT each reminder function makes; records the rest."""

    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = rows or []
        self.statements: list[tuple[str, dict]] = []

    async def execute(self, statement: Any, parameters: dict | None = None) -> _Result:
        sql = str(statement)
        self.statements.append((sql, dict(parameters or {})))
        if sql.strip().upper().startswith("SELECT"):
            return _Result(self.rows)
        return _Result([])

    @property
    def select_sql(self) -> str:
        return self.statements[0][0]

    @property
    def select_params(self) -> dict:
        return self.statements[0][1]


class _Response:
    status_code = 200

    def raise_for_status(self) -> None:
        return None


class _FakeHttpx:
    """Captures every `raw` posted to Gmail, and can be told to fail."""

    def __init__(self, fail_times: int = 0) -> None:
        self.sent: list[str] = []
        self.fail_times = fail_times

    def AsyncClient(self, *_args: Any, **_kwargs: Any) -> "_FakeHttpx":  # noqa: N802
        return self

    async def __aenter__(self) -> "_FakeHttpx":
        return self

    async def __aexit__(self, *_exc: Any) -> bool:
        return False

    async def post(
        self, _url: str, headers: dict | None = None, json: dict | None = None
    ) -> _Response:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("gmail rejected the message")
        self.sent.append(json["raw"])
        return _Response()

    def message(self, index: int = 0) -> email.message.Message:
        return _decode(self.sent[index])


@pytest.fixture()
def gmail(monkeypatch: pytest.MonkeyPatch):
    """Stub the Gmail HTTP call, the token refresh, and the audit append."""
    audits: list[dict] = []

    def _install(fail_times: int = 0) -> tuple[_FakeHttpx, list[dict]]:
        transport = _FakeHttpx(fail_times=fail_times)
        monkeypatch.setattr(gmail_sender, "httpx", transport)

        async def _token(_session, _settings, *, connection_id):
            return "access-token"

        async def _audit(_session, **kwargs):
            audits.append(kwargs)
            return uuid4()

        monkeypatch.setattr(gmail_sender, "get_valid_access_token", _token)
        monkeypatch.setattr(gmail_sender, "append_audit_event", _audit)
        return transport, audits

    return _install


def _invoice_row(**overrides: Any) -> dict:
    row = {
        "id": uuid4(),
        "business_id": BUSINESS_ID,
        "invoice_number": "INV-001",
        "currency": "USD",
        "amount_due": Decimal("120.00"),
        "due_date": date.today() - timedelta(days=1),
        "customer_email": "customer@example.com",
        "customer_name": "Ada Lovelace",
        "conn_id": CONN_ID,
        "gmail_address": "owner@business.example",
        "connected_by_profile_id": PROFILE_ID,
    }
    row.update(overrides)
    return row


def _inbox_row(**overrides: Any) -> dict:
    row = {
        "id": uuid4(),
        "business_id": BUSINESS_ID,
        "extracted_vendor": "Acme Supplies",
        "extracted_amount": Decimal("410.00"),
        "extracted_currency": "USD",
        "extracted_due_date": date.today() - timedelta(days=1),
        "conn_id": CONN_ID,
        "gmail_address": "owner@business.example",
        "connected_by_profile_id": PROFILE_ID,
    }
    row.update(overrides)
    return row


# ── 4a. HTML escaping ─────────────────────────────────────────────────────────


def test_build_mime_message_encodes_to_base64url():
    raw = _build_mime_message(
        to="customer@example.com",
        from_address="billing@business.com",
        subject="Invoice #INV-001",
        body_text="You owe $100.",
        body_html="<p>You owe $100.</p>",
    )
    assert isinstance(raw, str)
    assert "+" not in raw
    assert "/" not in raw


def test_build_mime_message_contains_recipient():
    msg = _decode(
        _build_mime_message(
            to="customer@example.com",
            from_address="billing@business.com",
            subject="Test",
            body_text="Hello",
            body_html="<p>Hello</p>",
        )
    )
    assert msg["To"] == "customer@example.com"
    assert msg["From"] == "billing@business.com"


@pytest.mark.asyncio
async def test_customer_name_is_html_escaped_in_invoice_email(
    gmail, test_settings, monkeypatch
):
    transport, _audits = gmail()

    async def _connection(_session, *, business_id):
        return {"id": CONN_ID, "gmail_address": "owner@business.example"}

    monkeypatch.setattr(gmail_sender, "get_connection_by_business", _connection)

    sent = await gmail_sender.send_invoice_email(
        _Session(),
        test_settings,
        business_id=BUSINESS_ID,
        invoice_number="INV-001",
        customer_email="customer@example.com",
        customer_name=XSS_NAME,
        amount_due="120.00",
        currency="USD",
        due_date=date.today(),
    )

    assert sent is True
    html = _part(transport.message(), "html")
    assert "&lt;img" in html
    assert "<img" not in html
    assert "onerror=alert(1)>" not in html


@pytest.mark.asyncio
async def test_vendor_name_is_html_escaped_in_ap_reminder(gmail, test_settings):
    transport, _audits = gmail()
    session = _Session([_inbox_row(extracted_vendor=XSS_NAME)])

    outcome = await send_ap_reminders(session, test_settings)

    assert outcome.sent == 1
    html = _part(transport.message(), "html")
    assert "&lt;img" in html
    assert "<img" not in html


@pytest.mark.asyncio
async def test_ar_reminder_html_is_not_rebuilt_from_the_text_body(gmail, test_settings):
    """The `body_text.replace(chr(10), '<br>')` hack re-injected markup."""
    transport, _audits = gmail()
    session = _Session([_invoice_row(customer_name=XSS_NAME)])

    await send_ar_reminders(session, test_settings)

    html = _part(transport.message(), "html")
    assert "<br>" not in html
    assert "&lt;img" in html
    assert "<img" not in html


# ── 4b. Header sanitisation ───────────────────────────────────────────────────


def test_header_safe_strips_crlf():
    assert _header_safe(CRLF_VENDOR) == "Acme Bcc: attacker@example.com"
    assert "\r" not in _header_safe(CRLF_VENDOR)
    assert "\n" not in _header_safe(CRLF_VENDOR)


def test_subject_strips_crlf():
    msg = _decode(
        _build_mime_message(
            to="customer@example.com",
            from_address="billing@business.com",
            subject="Invoice\r\nBcc: attacker@example.com",
            body_text="hi",
            body_html="<p>hi</p>",
        )
    )
    assert msg["Bcc"] is None
    assert "\n" not in _subject(msg)


@pytest.mark.asyncio
async def test_vendor_crlf_cannot_inject_a_header(gmail, test_settings):
    transport, _audits = gmail()
    session = _Session([_inbox_row(extracted_vendor=CRLF_VENDOR)])

    await send_ap_reminders(session, test_settings)

    msg = transport.message()
    assert msg["Bcc"] is None
    assert msg.get_all("To") == ["owner@business.example"]


@pytest.mark.parametrize(
    "address",
    [
        "not-an-address",
        "victim@example.com\r\nBcc: attacker@example.com",
        "",
        "@example.com",
        "a@b",
    ],
)
def test_invalid_recipient_address_is_rejected_before_send(address):
    with pytest.raises(ApplicationError) as caught:
        _build_mime_message(
            to=address,
            from_address="billing@business.com",
            subject="Test",
            body_text="hi",
            body_html="<p>hi</p>",
        )
    assert caught.value.status_code == 422


# ── 4c. Not dunning settled debts ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ar_reminders_skip_fully_paid_invoices(gmail, test_settings):
    """The single most damaging non-security bug: "OVERDUE" mail to payers."""
    transport, _audits = gmail()
    # The row set the database returns once the predicate excludes settled
    # invoices: empty. The predicate itself is asserted below.
    session = _Session([])

    outcome = await send_ar_reminders(session, test_settings)

    assert outcome.sent == 0
    assert transport.sent == []
    assert "i.amount_due > 0" in session.select_sql
    assert session.select_params["statuses"] == ["posted"]


@pytest.mark.asyncio
async def test_ap_reminders_skip_paid_or_void_bills(gmail, test_settings):
    transport, _audits = gmail()
    session = _Session([])

    outcome = await send_ap_reminders(session, test_settings)

    assert outcome.sent == 0
    assert transport.sent == []
    assert session.select_params["settled"] == ["paid", "void"]
    assert "vb.amount_due > 0" in session.select_sql


# ── 4d. Failures surface ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_send_failure_is_reported_not_swallowed(gmail, test_settings):
    _transport, _audits = gmail(fail_times=1)
    first, second = _invoice_row(), _invoice_row(invoice_number="INV-002")
    session = _Session([first, second])

    outcome = await send_ar_reminders(session, test_settings)

    # The first send failed; the second still went out.
    assert outcome.sent == 1
    assert len(outcome.errors) == 1
    assert str(first["id"]) in outcome.errors[0]
    assert "gmail rejected the message" in outcome.errors[0]


@pytest.mark.asyncio
async def test_a_totally_broken_connection_does_not_report_success(gmail, test_settings):
    _transport, _audits = gmail(fail_times=3)
    session = _Session([_invoice_row(), _invoice_row(), _invoice_row()])

    outcome = await send_ar_reminders(session, test_settings)

    assert outcome.sent == 0
    assert len(outcome.errors) == 3


# ── Audit trail ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_successful_reminder_writes_audit_event(gmail, test_settings):
    _transport, audits = gmail()
    row = _invoice_row()
    session = _Session([row])

    await send_ar_reminders(session, test_settings)

    assert len(audits) == 1
    assert audits[0]["action_key"] == "invoice.reminder_sent"
    assert audits[0]["resource_type"] == "invoice"
    assert audits[0]["resource_id"] == row["id"]
    assert audits[0]["principal"].profile_id == PROFILE_ID


@pytest.mark.asyncio
async def test_ap_reminder_writes_audit_event(gmail, test_settings):
    _transport, audits = gmail()
    session = _Session([_inbox_row()])

    await send_ap_reminders(session, test_settings)

    assert [a["action_key"] for a in audits] == ["vendor_bill.reminder_sent"]


@pytest.mark.asyncio
async def test_a_failed_send_writes_no_audit_event(gmail, test_settings):
    _transport, audits = gmail(fail_times=1)
    session = _Session([_invoice_row()])

    await send_ar_reminders(session, test_settings)

    assert audits == []


@pytest.mark.asyncio
async def test_send_without_a_known_connector_is_not_attributed(gmail, test_settings):
    """No fabricated actor when the connecting profile is unknown."""
    _transport, audits = gmail()
    session = _Session([_invoice_row(connected_by_profile_id=None)])

    outcome = await send_ar_reminders(session, test_settings)

    assert outcome.sent == 1
    assert audits == []


# ── Blast radius ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reminder_run_respects_max_per_run(gmail, test_settings):
    _transport, _audits = gmail()
    session = _Session([])

    await send_ar_reminders(session, test_settings)
    assert session.select_params["limit"] == DEFAULT_MAX_REMINDERS_PER_RUN
    assert "LIMIT :limit" in session.select_sql

    await send_ap_reminders(session, test_settings)
    assert session.statements[-1][1]["limit"] == DEFAULT_MAX_REMINDERS_PER_RUN


@pytest.mark.asyncio
async def test_configured_max_per_run_is_honoured(gmail):
    """`_max_per_run` reads the field the moment `Settings` declares one.

    `AMOEBA_REMINDER_MAX_PER_RUN` is not a `Settings` field yet — `config.py`
    belongs to another change in this wave, and pydantic refuses attributes it
    has not declared — so the stand-in here is what a settings object will look
    like once it is added.
    """
    _transport, _audits = gmail()
    session = _Session([])

    await send_ar_reminders(session, SimpleNamespace(reminder_max_per_run=7))

    assert session.select_params["limit"] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ar", "ap"])
async def test_a_reminder_is_listed_as_sent_only_after_its_mark_is_committed(
    gmail, test_settings, kind
):
    """Run now's `sent` list is only what was delivered *and* marked: a commit
    that fails after the send must not leave a reminder listed whose mark
    rolled back."""
    gmail()
    row = _invoice_row() if kind == "ar" else _inbox_row(bill_number=None)
    send = send_ar_reminders if kind == "ar" else send_ap_reminders

    async def after_each(ok: bool) -> None:
        raise RuntimeError("commit failed")

    with gmail_sender.recording_sent() as sent:
        with pytest.raises(RuntimeError):
            await send(_Session([row]), test_settings, after_each=after_each)

    assert sent == []
