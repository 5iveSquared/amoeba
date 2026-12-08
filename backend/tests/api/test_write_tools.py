"""The connector's write tools, called the way Claude calls them.

Every call goes through `direct.call_tool_as_person`, so what is under test is
the whole path: the grant, the person's permission, the route's own request
model, and the route's own service. What these tests pin:

* a write lands in the books immediately, with no approval request;
* a person without the route's permission is refused before anything runs;
* a retry with a stale `expected_version` is refused rather than recorded twice;
* a statement preview writes nothing, and a re-import skips what is on file;
* bad nested input is reported in words, not as "the tool failed".
"""

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import establish_tenant_context
from amoeba_api.services.agent_runtime import direct, registry, system_agents
from amoeba_api.services.agent_runtime.system_agents import CONNECTOR_GRANTS
from amoeba_api.services.agent_runtime.tools_write import WRITE_TOOLS

BUSINESS = UUID("16000000-0000-0000-0000-0000000000a1")
OWNER = UUID("46000000-0000-0000-0000-0000000000b1")
VIEWER = UUID("46000000-0000-0000-0000-0000000000b2")
VENDOR = UUID("36000000-0000-0000-0000-0000000000d1")
AP = UUID("66000000-0000-0000-0000-0000000000c1")
EXPENSE = UUID("66000000-0000-0000-0000-0000000000c2")
CASH = UUID("66000000-0000-0000-0000-0000000000c3")
PURCHASES = UUID("76000000-0000-0000-0000-0000000000e1")
BANK = UUID("66000000-0000-0000-0000-0000000000c9")
#: Bluevine's own ledger account. Deliberately not the first cash account, so a
#: payment that ignored the bank and fell back to Cash would show it.
BLUEVINE = UUID("66000000-0000-0000-0000-0000000000c4")

WRITE_PERMISSIONS = (
    "vendor_bills.write",
    "invoices.write",
    "accounting.write",
    "vendors.write",
    "deployment.configure",
)


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
    """A business with an owner who may write, a viewer who may not, a vendor,
    the accounts a bill posts and pays through, and a bank account."""
    with connection:
        with connection.cursor() as cursor:
            for key in WRITE_PERMISSIONS:
                cursor.execute(
                    "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                    "VALUES (%s,'accounting','medium') ON CONFLICT (permission_key) DO NOTHING",
                    (key,),
                )
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, status, "
                "base_currency) VALUES (%s,'Write Co LLC','Write Co','write-co','active','USD')",
                (BUSINESS,),
            )
            owner_role, viewer_role = uuid4(), uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                "VALUES (%s,%s,'bookkeeper','Bookkeeper','medium'), (%s,%s,'viewer','Viewer','low')",
                (owner_role, BUSINESS, viewer_role, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = ANY(%s)",
                (BUSINESS, owner_role, list(WRITE_PERMISSIONS)),
            )
            for profile_id, role_id in ((OWNER, owner_role), (VIEWER, viewer_role)):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, "
                    "primary_email, status) VALUES (%s,%s,'Person',%s,'active')",
                    (profile_id, profile_id, f"{profile_id}@write.test"),
                )
                membership_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status, "
                    "joined_at) VALUES (%s,%s,%s,'active',now())",
                    (membership_id, BUSINESS, profile_id),
                )
                cursor.execute(
                    "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                    "VALUES (%s,%s,%s)",
                    (BUSINESS, membership_id, role_id),
                )
            cursor.execute(
                "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                "VALUES (%s,%s,'organization','Acme Supplies')",
                (VENDOR, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.party_roles (business_id, party_id, role_key) "
                "VALUES (%s,%s,'vendor')",
                (BUSINESS, VENDOR),
            )
            for account_id, code, name, kind, normal in (
                (AP, "2000", "Accounts Payable", "liability_payable", "credit"),
                (EXPENSE, "6000", "Operating Expenses", "expense", "debit"),
                (CASH, "1000", "Cash", "asset_cash", "debit"),
                (BLUEVINE, "1010", "Bluevine", "asset_cash", "debit"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, name, "
                    "account_type, normal_balance) VALUES (%s,%s,%s,%s,%s,%s)",
                    (account_id, BUSINESS, code, name, kind, normal),
                )
            cursor.execute(
                "INSERT INTO amoeba.accounting_journals (id, business_id, journal_code, name, "
                "journal_type) VALUES (%s,%s,'PUR','Purchases','purchase')",
                (PURCHASES, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, bank_name, "
                "currency, ledger_account_id) VALUES (%s,%s,'Operating','Bluevine','USD',%s)",
                (BANK, BUSINESS, BLUEVINE),
            )


@pytest.fixture()
async def session(clean_database):
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            await establish_tenant_context(db, BUSINESS)
            await system_agents.ensure_system_agents(db, business_id=BUSINESS)
            yield db
    finally:
        await engine.dispose()


async def _call(db: AsyncSession, tool: str, *, user: UUID = OWNER, **tool_input) -> direct.DirectResult:
    return await direct.call_tool_as_person(
        db, business_id=BUSINESS, acting_user_id=user,
        tool_name=registry.model_tool_name(tool), tool_input=tool_input,
    )


async def _count(db: AsyncSession, sql: str, **params) -> int:
    return (await db.execute(text(sql), params)).scalar_one()


def _rows() -> list[dict]:
    return [
        {"transaction_date": "2026-09-05", "amount": "-19.89", "description": "HARRIS TEETER"},
        {"transaction_date": "2026-09-08", "amount": "1500.00", "description": "STRIPE PAYOUT"},
    ]


def test_every_write_tool_is_medium_permissioned_and_granted_to_the_connector():
    for spec in WRITE_TOOLS:
        assert spec.key in CONNECTOR_GRANTS, spec.key
        if spec.risk == "low":
            continue
        assert spec.risk == "medium", spec.key
        if spec.key != "briefing.dismiss":  # the person's own view, not the books
            assert spec.permission_key in WRITE_PERMISSIONS, spec.key
        assert CONNECTOR_GRANTS[spec.key] == "medium", spec.key


@pytest.mark.anyio
async def test_connector_lists_the_write_tools(session):
    listed = {spec.key for spec in await direct.connector_tools(session, business_id=BUSINESS)}
    assert {spec.key for spec in WRITE_TOOLS} <= listed
    assert "invoices.send" not in listed


@pytest.mark.anyio
async def test_bank_accounts_list(session):
    result = await _call(session, "bank.accounts_list")
    assert result.is_error is False, result.text
    assert [a["id"] for a in result.output["bank_accounts"]] == [str(BANK)]


@pytest.mark.anyio
async def test_statement_import_writes_and_reimport_skips(session):
    first = await _call(session, "bank.statement_import", bank_account_id=str(BANK), rows=_rows())
    assert first.is_error is False, first.text
    assert first.output["imported"] == 2
    assert first.output["preview"] is False

    again = await _call(session, "bank.statement_import", bank_account_id=str(BANK), rows=_rows())
    assert again.output["imported"] == 0
    assert len(again.output["duplicates"]) == 2
    assert await _count(
        session, "SELECT count(*) FROM amoeba.bank_transactions WHERE bank_account_id = :a", a=BANK
    ) == 2


@pytest.mark.anyio
async def test_statement_preview_writes_nothing(session):
    tasks_before = await _count(session, "SELECT count(*) FROM amoeba.agent_tasks")
    result = await _call(
        session, "bank.statement_import", bank_account_id=str(BANK), rows=_rows(), preview=True
    )
    assert result.is_error is False, result.text
    assert result.output["imported"] == 2
    assert result.output["preview"] is True
    assert await _count(session, "SELECT count(*) FROM amoeba.bank_transactions") == 0
    assert await _count(session, "SELECT count(*) FROM amoeba.agent_tasks") == tasks_before


@pytest.mark.anyio
async def test_bad_row_is_reported_in_words(session):
    rows = [{"transaction_date": "Sept 5", "amount": "-19.89"}]
    result = await _call(session, "bank.statement_import", bank_account_id=str(BANK), rows=rows)
    assert result.is_error is True
    assert result.text.startswith("rows.0.transaction_date:")


@pytest.mark.anyio
async def test_viewer_is_refused_before_anything_runs(session):
    result = await _call(
        session, "bank.statement_import", user=VIEWER, bank_account_id=str(BANK), rows=_rows()
    )
    assert result.is_error is True
    assert "accounting.write" in result.text
    assert await _count(session, "SELECT count(*) FROM amoeba.bank_transactions") == 0


async def _posted_bill(db: AsyncSession, amount: str = "550.00") -> dict:
    created = await _call(
        db, "bills.create",
        vendor_id=str(VENDOR), bill_date="2026-01-01", due_date="2026-01-22", currency="USD",
        lines=[{"description": "Consulting", "quantity": "1", "unit_price": amount,
                "expense_account_id": str(EXPENSE)}],
    )
    assert created.is_error is False, created.text
    posted = await _call(
        db, "bills.post", bill_id=created.output["id"], expected_version=created.output["version"]
    )
    assert posted.is_error is False, posted.text
    return posted.output


@pytest.mark.anyio
async def test_bill_create_post_and_pay_with_no_approval(session):
    approvals_before = await _count(session, "SELECT count(*) FROM amoeba.approval_requests")
    bill = await _posted_bill(session)

    paid = await _call(
        session, "bills.record_payment",
        bill_id=bill["id"], expected_version=bill["version"],
        amount="550.00", payment_date="2026-01-20", bank_account_id=str(BANK),
    )
    assert paid.is_error is False, paid.text
    assert Decimal(paid.output["amount_due"]) == Decimal("0")
    assert await _count(session, "SELECT count(*) FROM amoeba.approval_requests") == approvals_before


@pytest.mark.anyio
async def test_a_retried_payment_is_refused_not_recorded_twice(session):
    bill = await _posted_bill(session, amount="100.00")
    payment = dict(bill_id=bill["id"], expected_version=bill["version"],
                   amount="40.00", payment_date="2026-01-20", bank_account_id=str(BANK))

    first = await _call(session, "bills.record_payment", **payment)
    assert first.is_error is False, first.text
    retry = await _call(session, "bills.record_payment", **payment)

    assert retry.is_error is True
    assert Decimal(first.output["amount_due"]) == Decimal("60.00")
    payments = await _count(session, """
        SELECT count(*) FROM amoeba.journal_entries
        WHERE business_id = :bid AND source_type ILIKE '%%payment%%'
    """, bid=BUSINESS)
    assert payments == 1


@pytest.mark.anyio
async def test_bill_void(session):
    bill = await _posted_bill(session, amount="25.00")
    voided = await _call(session, "bills.void", bill_id=bill["id"], expected_version=bill["version"])
    assert voided.is_error is False, voided.text
    assert voided.output["status"] == "void"


@pytest.mark.anyio
async def test_service_audit_row_says_it_came_through_the_connector(session):
    bill = await _posted_bill(session, amount="10.00")
    request_ids = (await session.execute(text("""
        SELECT request_id FROM amoeba.audit_events
        WHERE business_id = :bid AND resource_id = :id
    """), {"bid": BUSINESS, "id": UUID(bill["id"])})).scalars().all()
    assert request_ids and all(rid.startswith("mcp:") for rid in request_ids)


@pytest.mark.anyio
async def test_reconciliation_start_and_auto_match(session):
    await _call(session, "bank.statement_import", bank_account_id=str(BANK), rows=_rows())
    started = await _call(
        session, "reconciliation.start", bank_account_id=str(BANK),
        statement_starts_on="2026-09-01", statement_ends_on="2026-09-30",
        statement_opening_balance="0", statement_closing_balance="1480.11",
    )
    assert started.is_error is False, started.text
    matched = await _call(session, "reconciliation.auto_match", reconciliation_id=started.output["id"])
    assert matched.is_error is False, matched.text


@pytest.mark.anyio
@pytest.mark.parametrize("tool,extra", [
    ("invoices.update", {"expected_version": 1}),
    ("invoices.post", {"expected_version": 1}),
    ("invoices.record_payment", {"expected_version": 1, "amount": "5", "payment_date": "2026-01-01"}),
    ("invoices.void", {"expected_version": 1, "reason": "Entered twice"}),
])
async def test_invoice_tools_reach_their_service(session, tool, extra):
    """The invoice services refuse an unknown invoice in their own words, which
    is only possible if the tool called them with the arguments they take."""
    result = await _call(session, tool, invoice_id=str(uuid4()), **extra)
    assert result.is_error is True
    assert "tool failed" not in result.text.lower()
    assert "invoice" in result.text.lower()



async def _needs_you(db: AsyncSession) -> list[dict]:
    result = await _call(db, "briefing.get")
    assert result.is_error is False, result.text
    return result.output["needs_you"]


def _overdue(items: list[dict]) -> dict | None:
    return next((item for item in items if "overdue" in item["key"] and "bill" in item["key"]), None)


@pytest.mark.anyio
async def test_dismissed_alert_is_hidden_until_it_changes(session):
    await _posted_bill(session, amount="550.00")
    item = _overdue(await _needs_you(session))
    assert item is not None, "an overdue bill should be in the briefing"

    dismissed = await _call(session, "briefing.dismiss", item_id=item["id"])
    assert dismissed.is_error is False, dismissed.text
    assert _overdue(await _needs_you(session)) is None

    # Another overdue bill changes what the line says, so it is news again.
    await _posted_bill(session, amount="25.00")
    assert _overdue(await _needs_you(session)) is not None


@pytest.mark.anyio
async def test_dismissal_is_per_person(session):
    await _posted_bill(session, amount="550.00")
    item = _overdue(await _needs_you(session))
    await _call(session, "briefing.dismiss", item_id=item["id"])

    viewer = await _call(session, "briefing.get", user=VIEWER)
    assert viewer.is_error is False, viewer.text
    assert any(entry["id"] == item["id"] for entry in viewer.output["needs_you"])


@pytest.mark.anyio
async def test_dismissing_an_unknown_id_is_refused(session):
    result = await _call(session, "briefing.dismiss", item_id="0000000000000000")
    assert result.is_error is True
    assert "briefing" in result.text



def _vendor(**overrides) -> dict:
    return {"party_type": "organization", "display_name": "SerpApi", "email": "billing@serpapi.test", **overrides}


@pytest.mark.anyio
async def test_vendor_create_then_list_then_bill_it(session):
    created = await _call(session, "vendors.create", **_vendor())
    assert created.is_error is False, created.text
    vendor_id = created.output["id"]

    listed = await _call(session, "vendors.list", search="Serp")
    assert [v["id"] for v in listed.output["vendors"]] == [vendor_id]

    bill = await _call(
        session, "bills.create", vendor_id=vendor_id, bill_date="2026-05-19", currency="USD",
        lines=[{"description": "API plan", "unit_price": "25.00", "expense_account_id": str(EXPENSE)}],
    )
    assert bill.is_error is False, bill.text


@pytest.mark.anyio
async def test_the_same_vendor_sent_twice_is_created_once(session):
    first = await _call(session, "vendors.create", **_vendor())
    second = await _call(session, "vendors.create", **_vendor())
    assert second.is_error is False, second.text
    assert second.output["id"] == first.output["id"]
    count = await _count(session, """
        SELECT count(*) FROM amoeba.parties WHERE business_id = :bid AND display_name = 'SerpApi'
    """, bid=BUSINESS)
    assert count == 1


@pytest.mark.anyio
async def test_vendor_without_email_says_why(session):
    result = await _call(session, "vendors.create", party_type="organization", display_name="Google")
    assert result.is_error is True
    assert "Email is required for vendors." in result.text


@pytest.mark.anyio
async def test_vendor_update(session):
    created = await _call(session, "vendors.create", **_vendor())
    updated = await _call(
        session, "vendors.update", vendor_id=created.output["id"],
        expected_version=created.output["version"], website="https://serpapi.test",
    )
    assert updated.is_error is False, updated.text


@pytest.mark.anyio
async def test_viewer_cannot_create_a_vendor(session):
    result = await _call(session, "vendors.create", user=VIEWER, **_vendor())
    assert result.is_error is True
    assert "vendors.write" in result.text



async def _balance(db: AsyncSession, account: UUID) -> Decimal:
    value = await db.execute(text("""
        SELECT coalesce(sum(jl.debit - jl.credit), 0)
        FROM amoeba.journal_lines jl
        JOIN amoeba.journal_entries je ON je.id = jl.journal_entry_id AND je.business_id = jl.business_id
        WHERE jl.business_id = :bid AND jl.ledger_account_id = :account AND je.status = 'posted'
    """), {"bid": BUSINESS, "account": account})
    return Decimal(str(value.scalar_one()))


@pytest.mark.anyio
async def test_bill_payment_is_booked_to_the_named_bank_not_cash(session):
    bill = await _posted_bill(session, amount="6.99")
    paid = await _call(
        session, "bills.record_payment", bill_id=bill["id"], expected_version=bill["version"],
        amount="6.99", payment_date="2026-10-02", bank_account_id=str(BANK),
    )
    assert paid.is_error is False, paid.text
    assert await _balance(session, BLUEVINE) == Decimal("-6.99")
    assert await _balance(session, CASH) == Decimal("0")
    [payment] = paid.output["payments"]
    assert payment["bank_account_id"] == str(BANK)
    assert payment["ledger_account_name"] == "Bluevine"


@pytest.mark.anyio
async def test_the_connector_will_not_record_a_payment_without_a_bank(session):
    bill = await _posted_bill(session, amount="6.99")
    result = await _call(
        session, "bills.record_payment", bill_id=bill["id"], expected_version=bill["version"],
        amount="6.99", payment_date="2026-10-02",
    )
    assert result.is_error is True
    assert "bank_account_id" in result.text
    assert await _balance(session, CASH) == Decimal("0")


@pytest.mark.anyio
async def test_reverse_a_payment_then_pay_it_again_then_void(session):
    bill = await _posted_bill(session, amount="6.99")
    paid = await _call(
        session, "bills.record_payment", bill_id=bill["id"], expected_version=bill["version"],
        amount="6.99", payment_date="2026-10-02", bank_account_id=str(BANK),
    )
    payment_id = paid.output["payments"][0]["id"]

    reversed_ = await _call(
        session, "bills.reverse_payment", bill_id=bill["id"],
        expected_version=paid.output["version"], payment_id=payment_id,
        reason="Recorded against the wrong account", reversal_date="2026-10-29",
    )
    assert reversed_.is_error is False, reversed_.text
    assert reversed_.output["status"] == "posted"
    assert Decimal(reversed_.output["amount_due"]) == Decimal("6.99")
    assert reversed_.output["payments"][0]["reversed"] is True
    assert await _balance(session, BLUEVINE) == Decimal("0")

    again = await _call(
        session, "bills.reverse_payment", bill_id=bill["id"],
        expected_version=reversed_.output["version"], payment_id=payment_id, reason="twice",
    )
    assert again.is_error is True
    assert "already been reversed" in again.text

    # Reopened, so it can be voided now — which a paid bill cannot.
    voided = await _call(
        session, "bills.void", bill_id=bill["id"], expected_version=reversed_.output["version"]
    )
    assert voided.is_error is False, voided.text


@pytest.mark.anyio
async def test_reversing_a_payment_from_another_bill_is_refused(session):
    first = await _posted_bill(session, amount="10.00")
    second = await _posted_bill(session, amount="20.00")
    paid = await _call(
        session, "bills.record_payment", bill_id=first["id"], expected_version=first["version"],
        amount="10.00", payment_date="2026-10-02", bank_account_id=str(BANK),
    )
    result = await _call(
        session, "bills.reverse_payment", bill_id=second["id"], expected_version=second["version"],
        payment_id=paid.output["payments"][0]["id"], reason="wrong bill",
    )
    assert result.is_error is True
    assert "no payment with that id" in result.text


# ── Scheduled jobs ────────────────────────────────────────────────────────────

JOB_TOOLS = ("scheduled_jobs.list", "scheduled_jobs.set_enabled", "scheduled_jobs.run")
SCAN = "gmail_scan_all"
REMINDERS = "gmail_send_reminders"
PAYER = "payer@customer.test"


async def _commit(db: AsyncSession) -> None:
    """End the call's transaction, as the connector does, and start the next.

    Run now works on sessions of its own, so it must not wait on a lock the
    previous call (the switch's audit event locks the business) still holds.
    """
    await db.commit()
    await establish_tenant_context(db, BUSINESS)


async def _settings_rows(db: AsyncSession) -> int:
    return await _count(db, "SELECT count(*) FROM amoeba.scheduled_job_settings")


def test_job_tools_are_granted_to_the_connector_at_their_own_level():
    assert CONNECTOR_GRANTS["scheduled_jobs.list"] == "low"
    assert CONNECTOR_GRANTS["scheduled_jobs.set_enabled"] == "medium"
    assert CONNECTOR_GRANTS["scheduled_jobs.run"] == "medium"
    for key in JOB_TOOLS[1:]:
        assert registry.get(key).permission_key == "deployment.configure"
    assert registry.model_tool_name("scheduled_jobs.run") == "scheduled_jobs_run"
    assert "gmail_send_reminders" in registry.get("scheduled_jobs.run").description
    assert "confirm" in registry.get("scheduled_jobs.run").description


@pytest.mark.anyio
async def test_connector_lists_jobs(session):
    result = await _call(session, "scheduled_jobs.list")

    assert result.is_error is False, result.text
    jobs = {job["key"]: job for job in result.output["scheduled_jobs"]}
    assert set(jobs) == {SCAN, REMINDERS, "agent_tasks_run", "gmail_renew_watches"}
    scan = jobs[SCAN]
    assert set(scan) == {"key", "name", "cadence", "enabled", "version", "state", "last_run"}
    assert (scan["enabled"], scan["version"]) == (True, 0)
    assert jobs[REMINDERS]["enabled"] is False
    assert jobs[REMINDERS]["state"] == "paused"


@pytest.mark.anyio
async def test_connector_switches_a_job_off(session):
    result = await _call(
        session, "scheduled_jobs.set_enabled", job_key=SCAN, enabled=False, expected_version=0
    )

    assert result.is_error is False, result.text
    assert result.output["enabled"] is False and result.output["version"] == 1
    listed = await _call(session, "scheduled_jobs.list")
    scan = next(job for job in listed.output["scheduled_jobs"] if job["key"] == SCAN)
    assert (scan["enabled"], scan["state"], scan["version"]) == (False, "paused", 1)
    # Audited the way the Automations screen's own switch is.
    event = (await session.execute(text("""
        SELECT request_id, after_state FROM amoeba.audit_events
        WHERE business_id = :bid AND action_key = 'scheduled_job.switched'
    """), {"bid": BUSINESS})).mappings().one()
    assert event["request_id"].startswith("mcp:")
    assert event["after_state"]["job_key"] == SCAN and event["after_state"]["enabled"] is False
    # And a retry quoting the old version is refused, not applied twice.
    stale = await _call(
        session, "scheduled_jobs.set_enabled", job_key=SCAN, enabled=True, expected_version=0
    )
    assert stale.is_error is True


@pytest.mark.anyio
async def test_connector_job_tools_need_configure(session):
    switched = await _call(
        session, "scheduled_jobs.set_enabled", user=VIEWER,
        job_key=SCAN, enabled=False, expected_version=0,
    )
    ran = await _call(session, "scheduled_jobs.run", user=VIEWER, job_key=SCAN)

    for result in (switched, ran):
        assert result.is_error is True
        assert "deployment.configure" in result.text
    assert await _settings_rows(session) == 0
    assert await _count(session, "SELECT count(*) FROM amoeba.scheduled_job_runs") == 0
    assert await _count(
        session, "SELECT count(*) FROM amoeba.audit_events WHERE action_key = 'scheduled_job.switched'"
    ) == 0


@pytest.mark.anyio
async def test_connector_refuses_an_unknown_job_and_a_job_that_is_off(session):
    unknown = await _call(
        session, "scheduled_jobs.set_enabled", job_key="nope", enabled=True, expected_version=0
    )
    off = await _call(
        session, "scheduled_jobs.run", job_key=REMINDERS, confirm=True, preview_token="x"
    )

    assert unknown.is_error is True and "nope" in unknown.text
    assert off.is_error is True and "Switch this job on" in off.text


@pytest.mark.anyio
async def test_connector_previews_reminders_while_they_are_off(session):
    preview = await _call(session, "scheduled_jobs.run", job_key=REMINDERS)

    assert preview.is_error is False, preview.text
    assert preview.output["preview"] is True
    assert preview.output["would_send"] == []
    assert preview.output["preview_token"]


def test_run_tool_says_preview_works_while_off_and_to_pass_the_token():
    description = registry.get("scheduled_jobs.run").description
    assert "preview_token" in description
    assert "switched off" in description and "preview" in description.lower()
    assert "preview_token" in registry.get("scheduled_jobs.run").input_schema["properties"]


@pytest.mark.anyio
async def test_connector_run_sets_a_lock_timeout_on_the_jobs_sessions(session, monkeypatch):
    """The run's own sessions give up on a lock after 30s rather than hang on
    one the caller's still-open transaction holds."""
    from amoeba_api.services import scheduled_job_settings

    seen: list[str] = []

    async def fake_run_now(*, session_factory, **_kwargs):
        async with session_factory() as job_session:
            seen.append((await job_session.execute(text("SHOW lock_timeout"))).scalar_one())
            await job_session.commit()
            seen.append((await job_session.execute(text("SHOW lock_timeout"))).scalar_one())
            await job_session.rollback()
        return {"ran": True, "summary": {}, "result": {}}

    monkeypatch.setattr(scheduled_job_settings, "run_now", fake_run_now)

    result = await _call(session, "scheduled_jobs.run", job_key=SCAN)

    assert result.is_error is False, result.text
    # Every transaction on them, not just the first.
    assert seen == ["30s", "30s"]
    # And the caller's own session is untouched.
    assert (await session.execute(text("SHOW lock_timeout"))).scalar_one() == "0"


class _Response:
    def raise_for_status(self) -> None:
        return None


class _FakeGmail:
    """Stands in for `httpx` in `gmail_sender`: counts the messages posted."""

    def __init__(self) -> None:
        self.sent = 0

    def AsyncClient(self, *_args, **_kwargs):  # noqa: N802
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def post(self, _url, headers=None, json=None):
        self.sent += 1
        return _Response()


@pytest.mark.anyio
async def test_connector_run_previews_reminders_then_sends(session, clean_database, monkeypatch):
    from datetime import date, timedelta

    from amoeba_api.services import gmail_sender

    fake = _FakeGmail()

    async def token(_session, _settings, *, connection_id):
        return "access-token"

    monkeypatch.setattr(gmail_sender, "httpx", fake)
    monkeypatch.setattr(gmail_sender, "get_valid_access_token", token)
    yesterday = date.today() - timedelta(days=1)
    customer = uuid4()
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.gmail_connections (business_id, gmail_address, status, "
            "connected_by_profile_id) VALUES (%s,'owner@write.test','active',%s)",
            (BUSINESS, OWNER),
        )
        cursor.execute(
            "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
            "VALUES (%s,%s,'organization','A Customer')",
            (customer, BUSINESS),
        )
        cursor.execute(
            "INSERT INTO amoeba.party_contacts (business_id, party_id, contact_type, value, "
            "is_primary) VALUES (%s,%s,'email',%s,true)",
            (BUSINESS, customer, PAYER),
        )
        cursor.execute(
            "INSERT INTO amoeba.invoices (id, business_id, invoice_number, customer_id, status, "
            "issue_date, due_date, currency, total, amount_due) "
            "VALUES (%s,%s,'INV-7',%s,'posted',%s,%s,'USD',250,250)",
            (uuid4(), BUSINESS, customer, yesterday, yesterday),
        )
    on = await _call(
        session, "scheduled_jobs.set_enabled", job_key=REMINDERS, enabled=True, expected_version=0
    )
    assert on.is_error is False, on.text
    await _commit(session)

    preview = await _call(session, "scheduled_jobs.run", job_key=REMINDERS)

    assert preview.is_error is False, preview.text
    assert preview.output["preview"] is True
    assert [row["recipient"] for row in preview.output["would_send"]] == [PAYER]
    assert fake.sent == 0
    await _commit(session)

    assert preview.output["would_send"][0]["item_id"].startswith("ar:")
    sent = await _call(
        session, "scheduled_jobs.run", job_key=REMINDERS, confirm=True,
        preview_token=preview.output["preview_token"],
    )

    assert sent.is_error is False, sent.text
    assert sent.output["ran"] is True
    assert [row["recipient"] for row in sent.output["sent"]] == [PAYER]
    assert fake.sent == 1
