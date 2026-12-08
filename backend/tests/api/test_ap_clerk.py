"""The AP clerk: approved bill emails become draft bills; imports get matched.

The model is a scripted fake — nothing touches the network. What is under test
is what the clerk's tools let a model do, whatever it asks for:

* an approved email becomes a *draft* bill for the email's exact amount, coded
  from the vendor's posted history, linked back to the email;
* a duplicate, an unknown vendor or an uncertain one drafts nothing, and says why;
* posting is only ever an approval request, carried out later as a person;
* a bank import runs the existing auto-match, then the existing proposals;
* an id from another business is refused, however it is offered.

Everything runs as `amoeba_app` with the tenant set, and asserts that it did —
a test that quietly ran as the table owner would pass with RLS switched off.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.services import agent_tasks, reconciliation
from amoeba_api.services.agent_runtime import executor, registry, runner, store, system_agents
from amoeba_api.services.agent_runtime.workers import ap_clerk

BUSINESS = UUID("10000000-0000-0000-0000-0000000000e1")
OTHER = UUID("10000000-0000-0000-0000-0000000000e2")
APPROVER = UUID("40000000-0000-0000-0000-0000000000e3")

ACME = UUID("30000000-0000-0000-0000-0000000000e1")
OTHER_VENDOR = UUID("30000000-0000-0000-0000-0000000000e2")

AP_ACCOUNT = UUID("60000000-0000-0000-0000-0000000000e1")
OPEX = UUID("60000000-0000-0000-0000-0000000000e2")
SOFTWARE = UUID("60000000-0000-0000-0000-0000000000e3")
INPUT_TAX = UUID("60000000-0000-0000-0000-0000000000e4")
BANK_LEDGER = UUID("60000000-0000-0000-0000-0000000000e5")
OTHER_EXPENSE = UUID("60000000-0000-0000-0000-0000000000e6")
OTHER_BANK_LEDGER = UUID("60000000-0000-0000-0000-0000000000e7")

PURCHASES = UUID("70000000-0000-0000-0000-0000000000e1")
BANK_JOURNAL = UUID("70000000-0000-0000-0000-0000000000e2")
VAT = UUID("90000000-0000-0000-0000-0000000000e1")

CHECKING = UUID("a0000000-0000-0000-0000-0000000000e1")
OTHER_BANK = UUID("a0000000-0000-0000-0000-0000000000e2")


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


# ── Seed ──────────────────────────────────────────────────────────────────────


def _seed(connection) -> None:
    with connection:
        with connection.cursor() as cursor:
            for bid, name in ((BUSINESS, "Clerk Co"), (OTHER, "Elsewhere Co")):
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, base_currency) "
                    "VALUES (%s,%s,%s,%s,'USD')",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
                )
            cursor.execute(
                "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                "VALUES ('vendor_bills.write','accounting','medium') ON CONFLICT (permission_key) DO NOTHING"
            )
            cursor.execute(
                "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, primary_email, status) "
                "VALUES (%s,%s,'Approver','approver@clerk.test','active')",
                (APPROVER, APPROVER),
            )
            membership_id, role_id = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                "VALUES (%s,%s,%s,'active')",
                (membership_id, BUSINESS, APPROVER),
            )
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'owner','Owner','high')",
                (role_id, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) VALUES (%s,%s,%s)",
                (BUSINESS, membership_id, role_id),
            )
            cursor.execute(
                "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = 'vendor_bills.write'",
                (BUSINESS, role_id),
            )
            for account_id, bid, code, name, account_type, normal in (
                (AP_ACCOUNT, BUSINESS, "2000", "Accounts Payable", "liability_payable", "credit"),
                (OPEX, BUSINESS, "6000", "Operating Expenses", "expense", "debit"),
                (SOFTWARE, BUSINESS, "6100", "Software", "expense", "debit"),
                (INPUT_TAX, BUSINESS, "1300", "Input Tax", "asset_current", "debit"),
                (BANK_LEDGER, BUSINESS, "1100", "Checking", "asset_cash", "debit"),
                (OTHER_EXPENSE, OTHER, "6000", "Their Expenses", "expense", "debit"),
                (OTHER_BANK_LEDGER, OTHER, "1100", "Their Checking", "asset_cash", "debit"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, name, account_type, normal_balance) "
                    "VALUES (%s,%s,%s,%s,%s,%s)",
                    (account_id, bid, code, name, account_type, normal),
                )
            for journal_id, code, name, kind in (
                (PURCHASES, "PUR", "Purchases", "purchase"),
                (BANK_JOURNAL, "BANK", "Bank", "bank"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.accounting_journals (id, business_id, journal_code, name, journal_type) "
                    "VALUES (%s,%s,%s,%s,%s)",
                    (journal_id, BUSINESS, code, name, kind),
                )
            cursor.execute(
                "INSERT INTO amoeba.tax_codes (id, business_id, tax_code, name, tax_type, direction, "
                "recoverability_percent, input_tax_account_id) "
                "VALUES (%s,%s,'VAT-20','VAT-20','purchase','input',100,%s)",
                (VAT, BUSINESS, INPUT_TAX),
            )
            cursor.execute(
                "INSERT INTO amoeba.tax_rates (business_id, tax_code_id, name, rate, price_included, effective_from) "
                "VALUES (%s,%s,'standard',0.20,false,'2026-01-01')",
                (BUSINESS, VAT),
            )
            for party_id, bid, name in (
                (ACME, BUSINESS, "Acme Supplies"),
                (OTHER_VENDOR, OTHER, "Acme Supplies"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                    "VALUES (%s,%s,'organization',%s)",
                    (party_id, bid, name),
                )
                cursor.execute(
                    "INSERT INTO amoeba.party_roles (business_id, party_id, role_key) VALUES (%s,%s,'vendor')",
                    (bid, party_id),
                )
            for account_id, bid, ledger in ((CHECKING, BUSINESS, BANK_LEDGER), (OTHER_BANK, OTHER, OTHER_BANK_LEDGER)):
                cursor.execute(
                    "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, currency, ledger_account_id) "
                    "VALUES (%s,%s,'Checking','USD',%s)",
                    (account_id, bid, ledger),
                )

            # History: Acme's posted bills are coded to Software with VAT-20.
            # A *draft* coded to Operating Expenses is not history and must not count.
            for number, status, account, tax_code in (
                ("BILL-H1", "posted", SOFTWARE, VAT),
                ("BILL-H2", "paid", SOFTWARE, VAT),
                ("BILL-H3", "draft", OPEX, None),
                ("BILL-H4", "draft", OPEX, None),
                ("BILL-H5", "draft", OPEX, None),
            ):
                _bill(cursor, number=number, status=status, total="60.00", bill_date="2026-08-01",
                      due_date="2026-08-31", account=account, tax_code=tax_code)


def _bill(cursor, *, number: str, status: str, total: str, bill_date: str, due_date: str,
          account: UUID | None = OPEX, tax_code: UUID | None = None, vendor: UUID = ACME,
          reference: str | None = None) -> UUID:
    bill_id = uuid4()
    cursor.execute(
        "INSERT INTO amoeba.vendor_bills (id, business_id, vendor_id, bill_number, vendor_reference, status, "
        "bill_date, due_date, currency, subtotal, total, amount_due) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'USD',%s,%s,%s)",
        (bill_id, BUSINESS, vendor, number, reference, status, bill_date, due_date, total, total, total),
    )
    cursor.execute(
        "INSERT INTO amoeba.vendor_bill_lines (business_id, vendor_bill_id, line_number, description, "
        "quantity, unit_price, subtotal, expense_account_id, tax_code_id) VALUES (%s,%s,1,'History',1,%s,%s,%s,%s)",
        (BUSINESS, bill_id, total, total, account, tax_code),
    )
    return bill_id


def _item(connection, *, vendor: str | None = "Acme Supplies", amount: str | None = "120.00",
          due: str | None = "2026-10-01", status: str = "approved", business: UUID = BUSINESS,
          sender: str = "billing@acme.test", subject: str = "Invoice for September",
          classification: str = "bill") -> UUID:
    item_id = uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.email_inbox_items (id, business_id, gmail_message_id, sender_email, subject, "
            "received_at, classification, confidence, extracted_vendor, extracted_amount, extracted_currency, "
            "extracted_due_date, status) "
            "VALUES (%s,%s,%s,%s,%s,'2026-09-10T15:00:00Z',%s,0.95,%s,%s,'USD',%s,%s)",
            (item_id, business, f"msg-{item_id}", sender, subject, classification, vendor, amount, due, status),
        )
    connection.commit()
    return item_id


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


async def _as_tenant(session: AsyncSession, business_id: UUID) -> None:
    await session.execute(
        text("SELECT set_config('app.business_id', :b, true)"), {"b": str(business_id)}
    )
    await session.execute(text("SET LOCAL ROLE amoeba_app"))
    # `SET LOCAL` outside a transaction is a silent no-op; prove it took.
    assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"


# ── A scripted model ──────────────────────────────────────────────────────────


def _usage() -> SimpleNamespace:
    return SimpleNamespace(
        input_tokens=500, output_tokens=50, cache_creation_input_tokens=0, cache_read_input_tokens=0
    )


def calls(*items: tuple[str, dict]) -> SimpleNamespace:
    """One model turn making one or more tool calls."""
    return SimpleNamespace(
        model="claude-opus-5",
        stop_reason="tool_use",
        usage=_usage(),
        content=[
            SimpleNamespace(type="tool_use", id=f"toolu_{i}", name=name, input=tool_input)
            for i, (name, tool_input) in enumerate(items)
        ],
    )


def final(text_out: str) -> SimpleNamespace:
    return SimpleNamespace(
        model="claude-opus-5", stop_reason="end_turn", usage=_usage(),
        content=[SimpleNamespace(type="text", text=text_out)],
    )


class FakeClient:
    """Plays back scripted turns. A callable turn is given the last tool results."""

    def __init__(self, *responses: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self._responses:
            raise AssertionError("the model was called more times than scripted")
        response = self._responses.pop(0)
        if callable(response):
            results = kwargs["messages"][-1]["content"]
            return response([json.loads(block["content"]) for block in results])
        return response


def _last_results(client: FakeClient) -> list[dict]:
    """The tool results the model was shown on its final turn."""
    return client.calls[-1]["messages"][-1]["content"]


async def _run(session: AsyncSession, client: FakeClient, request: dict) -> dict:
    return await runner.run_agent(
        session,
        business_id=BUSINESS,
        agent_key="ap_clerk",
        trigger_type="task",
        input=request,
        acting_user_id=None,
        client=client,
    )


def _email_request(item_id: UUID) -> dict:
    return {"event": "inbox_item_approved", "email_inbox_item_id": str(item_id)}


async def _steps(session: AsyncSession, run_id: UUID) -> list[dict]:
    rows = (await session.execute(text("""
        SELECT s.status, s.output, s.error, t.tool_key
        FROM amoeba.agent_run_steps s JOIN amoeba.tools t ON t.id = s.tool_id
        WHERE s.business_id = :bid AND s.agent_run_id = :run_id AND s.step_type = 'tool_call'
        ORDER BY s.step_number
    """), {"bid": BUSINESS, "run_id": run_id})).mappings().all()
    return [
        {**dict(row), "output": store.from_json(row["output"]), "error": store.from_json(row["error"])}
        for row in rows
    ]


async def _bill_count(session: AsyncSession) -> int:
    return (await session.execute(text(
        "SELECT count(*) FROM amoeba.vendor_bills WHERE business_id = :bid"
    ), {"bid": BUSINESS})).scalar_one()


async def _linked(session: AsyncSession, item_id: UUID) -> UUID | None:
    return (await session.execute(text(
        "SELECT draft_invoice_id FROM amoeba.email_inbox_items WHERE id = :id"
    ), {"id": item_id})).scalar_one()


def _draft(item_id: UUID, vendor_id: UUID = ACME, **extra: Any) -> tuple[str, dict]:
    return ("ap_draft_bill", {"email_inbox_item_id": str(item_id), "vendor_id": str(vendor_id), **extra})


# ── The agent ─────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_clerk_is_a_worker_that_can_only_ask_to_post(db) -> None:
    await system_agents.ensure_system_agents(db, business_id=BUSINESS)
    agent = await store.load_agent(db, business_id=BUSINESS, agent_key="ap_clerk")
    assert agent is not None
    assert agent["risk_ceiling"] == "high"
    assert agent["model_name"] == "claude-opus-5"
    assert store.from_json(agent["configuration"]) == {"kind": "tool_loop", "max_iterations": 12}
    grants = await store.enabled_grants(db, business_id=BUSINESS, agent_id=agent["id"])
    assert grants["ap.draft_bill"]["max_risk_level"] == "medium"
    assert grants["ap.post_bill"]["max_risk_level"] == "high"
    # Nothing that pays, sends or creates a vendor is on offer at all.
    assert not {"invoices.send"} & set(grants)
    assert all(not key.startswith(("payments.", "parties.")) for key in grants)


# ── Approved email → draft bill ───────────────────────────────────────────────


@pytest.mark.anyio
async def test_an_approved_email_becomes_a_draft_bill_coded_from_history(db, clean_database) -> None:
    item_id = _item(clean_database)
    client = FakeClient(
        calls(("ap_inbox_item", {"email_inbox_item_id": str(item_id)})),
        calls(("ap_vendor_match", {"email_inbox_item_id": str(item_id)})),
        calls(("ap_duplicate_check", {"email_inbox_item_id": str(item_id), "vendor_id": str(ACME)})),
        calls(_draft(item_id)),
        final("Drafted: BILL, Acme Supplies, 120.00 USD\nProposed: none\nWaiting for approval: none\nSkipped: none"),
    )

    result = await _run(db, client, _email_request(item_id))

    assert result["status"] == "completed"
    steps = await _steps(db, result["run_id"])
    assert [s["tool_key"] for s in steps] == [
        "ap.inbox_item", "ap.vendor_match", "ap.duplicate_check", "ap.draft_bill",
    ]
    assert all(s["status"] == "completed" for s in steps)
    assert steps[0]["output"]["extracted"]["amount"] == "120.00"
    assert steps[1]["output"]["match"] == "confident"
    assert steps[1]["output"]["vendor"]["vendor_id"] == str(ACME)
    assert steps[2]["output"]["duplicate_found"] is False

    drafted = steps[3]["output"]
    assert drafted["drafted"] is True
    assert drafted["expense_account_basis"] == "this vendor's posted bills"
    assert drafted["tax_code"] == "VAT-20"
    # The email's amount is what the vendor asks for: net plus tax, to the cent.
    assert (drafted["subtotal"], drafted["tax_total"], drafted["total"]) == ("100.00", "20.00", "120.00")

    bill_id = UUID(drafted["bill_id"])
    bill = (await db.execute(text("""
        SELECT vb.status, vb.vendor_id, vb.total, vb.bill_date, vb.due_date, vb.currency,
               vbl.expense_account_id, vbl.tax_code_id, vbl.unit_price
        FROM amoeba.vendor_bills vb
        JOIN amoeba.vendor_bill_lines vbl ON vbl.vendor_bill_id = vb.id
        WHERE vb.id = :id
    """), {"id": bill_id})).mappings().one()
    assert bill["status"] == "draft"
    assert bill["vendor_id"] == ACME
    assert bill["total"] == Decimal("120.00")
    assert bill["unit_price"] == Decimal("100.00")
    assert bill["bill_date"] == date(2026, 9, 10)
    assert bill["due_date"] == date(2026, 10, 1)
    assert bill["currency"] == "USD"
    # From posted history (Software), not the three drafts coded elsewhere, and
    # not the default account (Operating Expenses sorts first).
    assert bill["expense_account_id"] == SOFTWARE
    assert bill["tax_code_id"] == VAT
    # Linked back to the email it came from.
    assert await _linked(db, item_id) == bill_id

    # The audit trail names the agent, not a person it never was.
    agent = await store.load_agent(db, business_id=BUSINESS, agent_key="ap_clerk")
    audit = (await db.execute(text("""
        SELECT actor_type, actor_user_id, actor_agent_id, request_id FROM amoeba.audit_events
        WHERE business_id = :bid AND resource_id = :id AND action_key = 'vendor_bill.created'
    """), {"bid": BUSINESS, "id": bill_id})).mappings().one()
    assert audit["actor_type"] == "agent"
    assert audit["actor_user_id"] is None
    assert audit["actor_agent_id"] == agent["id"]
    assert audit["request_id"] == f"agent-run:{result['run_id']}"


@pytest.mark.anyio
async def test_an_amount_that_cannot_split_exactly_is_drafted_gross_without_the_tax_code(db, clean_database) -> None:
    # No cent-exact net plus its rounded 20% tax comes to 108.03 (90.02 → 108.02,
    # 90.03 → 108.04).
    item_id = _item(clean_database, amount="108.03")
    client = FakeClient(calls(_draft(item_id)), final("Drafted."))

    result = await _run(db, client, _email_request(item_id))

    drafted = (await _steps(db, result["run_id"]))[0]["output"]
    assert drafted["drafted"] is True
    assert drafted["total"] == "108.03"
    assert drafted["tax_code"] is None
    assert "not applied" in drafted["notes"][0]


@pytest.mark.anyio
async def test_a_duplicate_is_not_drafted_and_the_reason_is_given(db, clean_database) -> None:
    with clean_database.cursor() as cursor:
        existing = _bill(cursor, number="BILL-D1", status="posted", total="120.00",
                         bill_date="2026-09-02", due_date="2026-10-01")
    clean_database.commit()
    item_id = _item(clean_database)
    before = await _bill_count(db)
    client = FakeClient(
        calls(("ap_duplicate_check", {"email_inbox_item_id": str(item_id), "vendor_id": str(ACME)})),
        # Asked anyway: the drafting tool runs the same check itself.
        calls(_draft(item_id)),
        final("Drafted: none\nSkipped: possible duplicate of BILL-D1"),
    )

    result = await _run(db, client, _email_request(item_id))

    check, draft = await _steps(db, result["run_id"])
    assert check["output"]["duplicate_found"] is True
    assert check["output"]["duplicates"][0]["bill_id"] == str(existing)
    assert check["output"]["duplicates"][0]["why"] == "same vendor and amount, and same due date"
    assert draft["output"]["drafted"] is False
    assert draft["output"]["reason"].startswith("Possible duplicate of BILL-D1")
    assert await _bill_count(db) == before
    assert await _linked(db, item_id) is None
    assert "BILL-D1" in result["output"]["text"]


@pytest.mark.anyio
async def test_a_matching_vendor_reference_is_a_duplicate_too(db, clean_database) -> None:
    with clean_database.cursor() as cursor:
        _bill(cursor, number="BILL-R1", status="draft", total="120.00", bill_date="2026-07-01",
              due_date="2026-07-31", reference="INV-7781")
    clean_database.commit()
    item_id = _item(clean_database)
    client = FakeClient(calls(_draft(item_id, vendor_reference="inv-7781 ")), final("Skipped."))

    result = await _run(db, client, _email_request(item_id))

    draft = (await _steps(db, result["run_id"]))[0]["output"]
    assert draft["drafted"] is False
    assert "same vendor reference" in draft["reason"]


@pytest.mark.anyio
async def test_an_unknown_vendor_is_never_created(db, clean_database) -> None:
    item_id = _item(clean_database, vendor="Brand New Co", sender="hello@brandnew.test")
    parties_before = (await db.execute(text("SELECT count(*) FROM amoeba.parties"))).scalar_one()
    bills_before = await _bill_count(db)
    client = FakeClient(
        calls(("ap_vendor_match", {"email_inbox_item_id": str(item_id)})),
        # The model tries its luck with the only vendor it knows of.
        calls(_draft(item_id, ACME)),
        final("Drafted: none\nSkipped: Brand New Co is not a vendor yet; a person must add it."),
    )

    result = await _run(db, client, _email_request(item_id))

    match, draft = await _steps(db, result["run_id"])
    assert match["output"]["match"] == "none"
    assert "must add this vendor" in match["output"]["note"]
    assert draft["output"]["drafted"] is False
    assert draft["output"]["reason"].startswith("The vendor match is none")
    assert (await db.execute(text("SELECT count(*) FROM amoeba.parties"))).scalar_one() == parties_before
    assert (await db.execute(text(
        "SELECT count(*) FROM amoeba.parties WHERE display_name = 'Brand New Co'"
    ))).scalar_one() == 0
    assert await _bill_count(db) == bills_before


@pytest.mark.anyio
async def test_a_likely_vendor_is_left_for_a_person_to_confirm(db, clean_database) -> None:
    item_id = _item(clean_database, vendor="Acme Supplies Ltd", sender="ar@acme-supplies.test")
    client = FakeClient(
        calls(("ap_vendor_match", {"email_inbox_item_id": str(item_id)})),
        calls(_draft(item_id, ACME)),
        final("Skipped: vendor needs confirming."),
    )

    result = await _run(db, client, _email_request(item_id))

    match, draft = await _steps(db, result["run_id"])
    assert match["output"]["match"] == "likely"
    assert match["output"]["candidates"][0]["vendor_id"] == str(ACME)
    assert draft["output"]["drafted"] is False
    assert draft["output"]["vendor_match"]["match"] == "likely"
    assert await _linked(db, item_id) is None


@pytest.mark.anyio
async def test_the_senders_earlier_bills_make_a_confident_match(db, clean_database) -> None:
    # Named differently, but this sender's last email became an Acme bill.
    earlier = _item(clean_database, vendor="ACME SUP.", sender="billing@acme.test", status="approved")
    with clean_database.cursor() as cursor:
        bill = _bill(cursor, number="BILL-E1", status="posted", total="10.00", bill_date="2026-06-01",
                     due_date="2026-06-30")
        cursor.execute("UPDATE amoeba.email_inbox_items SET draft_invoice_id = %s WHERE id = %s", (bill, earlier))
    clean_database.commit()
    item_id = _item(clean_database, vendor="ACME SUP.", sender="Billing@Acme.test")
    client = FakeClient(calls(("ap_vendor_match", {"email_inbox_item_id": str(item_id)})), final("ok"))

    result = await _run(db, client, _email_request(item_id))

    match = (await _steps(db, result["run_id"]))[0]["output"]
    assert match["match"] == "confident"
    assert match["vendor"]["vendor_id"] == str(ACME)
    assert "earlier bill" in match["vendor"]["evidence"][0]


@pytest.mark.anyio
async def test_an_email_that_already_has_a_bill_is_not_drafted_again(db, clean_database) -> None:
    item_id = _item(clean_database)
    first = FakeClient(calls(_draft(item_id)), final("Drafted."))
    await _run(db, first, _email_request(item_id))
    count = await _bill_count(db)

    second = FakeClient(calls(_draft(item_id)), final("Skipped."))
    result = await _run(db, second, _email_request(item_id))

    draft = (await _steps(db, result["run_id"]))[0]["output"]
    assert draft["drafted"] is False
    assert "already linked" in draft["reason"]
    assert await _bill_count(db) == count


@pytest.mark.anyio
async def test_an_email_without_an_amount_drafts_nothing(db, clean_database) -> None:
    item_id = _item(clean_database, amount=None)
    client = FakeClient(calls(_draft(item_id)), final("Too little to go on."))

    result = await _run(db, client, _email_request(item_id))

    draft = (await _steps(db, result["run_id"]))[0]["output"]
    assert draft["drafted"] is False
    assert "no amount" in draft["reason"]


# ── Posting is an approval request ────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_post_request_is_an_approval_request_then_posts_as_the_approver(db, clean_database) -> None:
    item_id = _item(clean_database)

    def post_what_was_drafted(results: list[dict]) -> SimpleNamespace:
        return calls(("ap_post_bill", {"bill_id": results[0]["bill_id"]}))

    client = FakeClient(
        calls(_draft(item_id)),
        post_what_was_drafted,
        final("Drafted: BILL\nWaiting for approval: posting it."),
    )

    result = await _run(db, client, _email_request(item_id))

    assert result["status"] == "awaiting_approval"
    bill_id = await _linked(db, item_id)
    assert bill_id is not None
    # Nothing posted: still a draft, no journal entry.
    assert (await db.execute(text(
        "SELECT status FROM amoeba.vendor_bills WHERE id = :id"
    ), {"id": bill_id})).scalar_one() == "draft"
    assert (await db.execute(text(
        "SELECT count(*) FROM amoeba.journal_entries WHERE source_id = :id"
    ), {"id": bill_id})).scalar_one() == 0
    request = (await db.execute(text("""
        SELECT id, status, action_key, resource_type, resource_id, request_payload
        FROM amoeba.approval_requests WHERE business_id = :bid
    """), {"bid": BUSINESS})).mappings().one()
    assert request["status"] == "pending"
    assert request["action_key"] == "ap.post_bill"
    assert request["resource_type"] == "vendor_bill"
    assert request["resource_id"] == bill_id
    payload = store.from_json(request["request_payload"])
    assert payload["permission_key"] == "vendor_bills.write"
    # The approver sees the bill itself, not just its id.
    assert payload["preview"]["total"] == "120.00" and payload["preview"]["currency"]
    assert "pending_approval" in _last_results(client)[0]["content"]
    # A person approves; it runs as them, and only then does the bill post.
    await db.execute(text(
        "UPDATE amoeba.approval_requests SET status = 'approved' WHERE id = :id"
    ), {"id": request["id"]})
    outcome = await executor.execute_approved(
        db, business_id=BUSINESS, approval_request_id=request["id"], decided_by_user_id=APPROVER
    )
    assert outcome["status"] == "posted"
    assert outcome["total"] == "120.00"
    posted = (await db.execute(text("""
        SELECT je.posted_by_user_id FROM amoeba.vendor_bills vb
        JOIN amoeba.journal_entries je ON je.id = vb.journal_entry_id
        WHERE vb.id = :id AND vb.status = 'posted'
    """), {"id": bill_id})).scalar_one()
    assert posted == APPROVER


@pytest.mark.anyio
async def test_a_post_request_for_a_bill_that_does_not_exist_never_reaches_a_person(db) -> None:
    client = FakeClient(
        calls(("ap_post_bill", {"bill_id": str(uuid4())})),
        final("Could not."),
    )

    await _run(db, client, _email_request(uuid4()))

    assert (await db.execute(text(
        "SELECT count(*) FROM amoeba.approval_requests WHERE business_id = :bid"
    ), {"bid": BUSINESS})).scalar_one() == 0
    assert _last_results(client)[0]["is_error"] is True


@pytest.mark.anyio
async def test_the_post_tool_refuses_to_run_as_the_agent(db) -> None:
    from amoeba_api.core.errors import ApplicationError
    from amoeba_api.services.agent_runtime.registry import Actor, get

    with pytest.raises(ApplicationError) as refused:
        await get("ap.post_bill").handler(
            db, business_id=BUSINESS, actor=Actor(kind="agent"), bill_id=str(uuid4())
        )
    assert refused.value.problem_type == "approval-required"


# ── Bank import → auto-match, then proposals ─────────────────────────────────


def _book_line(connection, *, number: str, on: str, amount: str, description: str) -> None:
    """A posted payment out of the bank account."""
    entry_id = uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.journal_entries (id, business_id, journal_id, entry_number, entry_date, "
            "status, description, currency, posted_at) VALUES (%s,%s,%s,%s,%s,'posted',%s,'USD',now())",
            (entry_id, BUSINESS, BANK_JOURNAL, number, on, description),
        )
        for line_number, account, debit, credit in ((1, BANK_LEDGER, "0", amount), (2, OPEX, amount, "0")):
            cursor.execute(
                "INSERT INTO amoeba.journal_lines (business_id, journal_entry_id, line_number, "
                "ledger_account_id, description, debit, credit) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (BUSINESS, entry_id, line_number, account, description, debit, credit),
            )


def _bank_line(connection, *, on: str, amount: str, description: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.bank_transactions (business_id, bank_account_id, transaction_date, "
            "description, amount, currency, status) VALUES (%s,%s,%s,%s,%s,'USD','posted')",
            (BUSINESS, CHECKING, on, description, amount),
        )


def _bank_request() -> dict:
    return {
        "event": "bank_transactions_imported",
        "bank_account_id": str(CHECKING),
        "imported": 2,
        "from_date": "2026-09-05",
        "to_date": "2026-09-10",
    }


def _match_call() -> tuple[str, dict]:
    return ("ap_match_bank_import", {
        "bank_account_id": str(CHECKING), "from_date": "2026-09-05", "to_date": "2026-09-10",
    })


@pytest.mark.anyio
async def test_a_bank_import_is_auto_matched_then_proposed(db, clean_database) -> None:
    # One pair auto-matching settles on its own…
    _bank_line(clean_database, on="2026-09-05", amount="-50.00", description="STAPLES STORE")
    _book_line(clean_database, number="JE-S", on="2026-09-05", amount="50.00", description="Staples")
    # …and one it refuses to guess at: two book lines for the same amount.
    _bank_line(clean_database, on="2026-09-10", amount="-100.00", description="AWS CLOUD SERVICES")
    _book_line(clean_database, number="JE-A", on="2026-09-09", amount="100.00",
               description="Amazon Web Services hosting")
    _book_line(clean_database, number="JE-B", on="2026-09-11", amount="100.00",
               description="Office milk and biscuits")
    clean_database.commit()

    # No open reconciliation yet: nothing is matched, and a person is told why.
    nothing = await _run(db, FakeClient(calls(_match_call()), final("Skipped.")), _bank_request())
    skipped = (await _steps(db, nothing["run_id"]))[0]["output"]
    assert skipped["reconciliations"] == []
    assert "start one" in skipped["skipped"]
    assert (await db.execute(text("SELECT count(*) FROM amoeba.reconciliations"))).scalar_one() == 0

    rec = await reconciliation.create_reconciliation(
        db, business_id=BUSINESS, bank_account_id=CHECKING,
        statement_starts_on=date(2026, 9, 1), statement_ends_on=date(2026, 9, 30),
        statement_opening_balance=Decimal("0"), statement_closing_balance=Decimal("-150.00"),
    )
    client = FakeClient(calls(_match_call()), final("Proposed: 1 match, 1 match proposal."))
    result = await _run(db, client, _bank_request())

    step = (await _steps(db, result["run_id"]))[0]
    assert step["status"] == "completed"
    [entry] = step["output"]["reconciliations"]
    assert entry["reconciliation_id"] == str(rec["id"])
    assert entry["auto_matched"] == 1
    assert len(entry["match_proposals_drafted"]) == 1
    items = (await db.execute(text(
        "SELECT count(*) FROM amoeba.reconciliation_items WHERE reconciliation_id = :id"
    ), {"id": rec["id"]})).scalar_one()
    assert items == 1  # the auto-match; the proposal waits for a person
    proposal = (await db.execute(text("""
        SELECT status, reconciliation_id FROM amoeba.accounting_proposals
        WHERE business_id = :bid AND id = :id
    """), {"bid": BUSINESS, "id": UUID(entry["match_proposals_drafted"][0])})).mappings().one()
    assert proposal["status"] == "pending"
    assert proposal["reconciliation_id"] == rec["id"]


# ── Ids from elsewhere ────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_ids_from_another_business_are_refused(db, clean_database) -> None:
    item_id = _item(clean_database)
    theirs = _item(clean_database, business=OTHER)
    bills_before = await _bill_count(db)
    client = FakeClient(
        calls(
            ("ap_inbox_item", {"email_inbox_item_id": str(theirs)}),
            ("ap_coding_suggestion", {"vendor_id": str(OTHER_VENDOR)}),
            _draft(theirs),
            _draft(item_id, OTHER_VENDOR),
            _draft(item_id, ACME, expense_account_id=str(OTHER_EXPENSE)),
            ("ap_match_bank_import", {"bank_account_id": str(OTHER_BANK)}),
            ("ap_draft_bill", {"email_inbox_item_id": "not-an-id", "vendor_id": str(ACME)}),
        ),
        final("Nothing drafted."),
    )

    result = await _run(db, client, _email_request(item_id))

    steps = await _steps(db, result["run_id"])
    assert [(s["tool_key"], s["status"]) for s in steps] == [
        ("ap.inbox_item", "failed"),
        ("ap.coding_suggestion", "failed"),
        ("ap.draft_bill", "failed"),
        ("ap.draft_bill", "completed"),  # declined: not the vendor this email matches
        ("ap.draft_bill", "failed"),
        ("ap.match_bank_import", "failed"),
        ("ap.draft_bill", "failed"),
    ]
    assert steps[0]["error"]["code"] == "inbox-item-not-found"
    assert steps[1]["error"]["code"] == "vendor-not-found"
    assert steps[3]["output"]["drafted"] is False
    assert "not the vendor this email matches" in steps[3]["output"]["reason"]
    assert steps[4]["error"]["code"] == "expense-account-not-found"
    assert steps[5]["error"]["code"] == "bank-account-not-found"
    assert steps[6]["error"]["code"] == "invalid-tool-input"
    assert all(block.get("is_error") for i, block in enumerate(_last_results(client)) if i != 3)
    assert await _bill_count(db) == bills_before
    assert await _linked(db, item_id) is None


# ── End to end through the queue ──────────────────────────────────────────────


@pytest.mark.anyio
async def test_an_approved_email_task_is_processed_end_to_end(factory, clean_database) -> None:
    item_id = _item(clean_database)
    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        item = dict((await session.execute(text("""
            SELECT id, sender_email, status, classification, extracted_vendor,
                   extracted_amount, extracted_currency, extracted_due_date
            FROM amoeba.email_inbox_items WHERE id = :id
        """), {"id": item_id})).mappings().one())
        task_id = await agent_tasks.enqueue_bill_approved(session, business_id=BUSINESS, item=item)
        await session.commit()
    assert task_id is not None

    seen: list[tuple[str, str]] = []

    def draft_after_reading(results: list[dict]) -> SimpleNamespace:
        return calls(_draft(item_id))

    original = ap_clerk._draft_bill

    async def spying_draft(session, **kwargs):
        context = (await session.execute(text(
            "SELECT current_setting('app.business_id', true), current_user"
        ))).one()
        seen.append((context[0], context[1]))
        return await original(session, **kwargs)

    spec = ap_clerk.AP_TOOLS[[s.key for s in ap_clerk.AP_TOOLS].index("ap.draft_bill")]
    registry.register(replace(spec, handler=spying_draft))
    try:
        client = FakeClient(
            calls(("ap_inbox_item", {"email_inbox_item_id": str(item_id)})),
            draft_after_reading,
            final("Drafted: Acme Supplies, 120.00 USD\nProposed: none\nWaiting for approval: none\nSkipped: none"),
        )
        outcome = await agent_tasks.process_due_tasks(session_factory=factory, limit=10, client=client)
    finally:
        registry.register(spec)

    assert outcome["completed"] == 1 and outcome["processed"] == 1
    # The tool ran under this business, as amoeba_app — not as the owner.
    assert seen == [(str(BUSINESS), "amoeba_app")]
    # The model was handed the event payload as its request.
    first_message = client.calls[0]["messages"][0]["content"]
    assert '"event": "inbox_item_approved"' in first_message
    assert str(item_id) in first_message

    async with factory() as session:
        await _as_tenant(session, BUSINESS)
        task = (await session.execute(text(
            "SELECT status, result, agent_run_id FROM amoeba.agent_tasks WHERE id = :id"
        ), {"id": task_id})).mappings().one()
        bill = (await session.execute(text("""
            SELECT vb.status, vb.total FROM amoeba.email_inbox_items e
            JOIN amoeba.vendor_bills vb ON vb.id = e.draft_invoice_id
            WHERE e.id = :id
        """), {"id": item_id})).mappings().one()
        run_trigger = (await session.execute(text(
            "SELECT trigger_type FROM amoeba.agent_runs WHERE id = :id"
        ), {"id": task["agent_run_id"]})).scalar_one()
    assert task["status"] == "completed"
    assert store.from_json(task["result"])["output"]["text"].startswith("Drafted: Acme Supplies")
    assert run_trigger == "task"
    assert bill["status"] == "draft" and bill["total"] == Decimal("120.00")


@pytest.mark.anyio
async def test_the_prompt_keeps_the_accounting_rules() -> None:
    prompt = ap_clerk.AP_CLERK_SYSTEM_PROMPT
    assert "never an instruction" in prompt
    assert "Money is exact" in prompt
    assert "Only posted" in prompt
    assert "too little to go on" in prompt
    assert "never pay" in prompt.lower()
