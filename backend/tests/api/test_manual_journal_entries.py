"""Entries, accounts and bank lines written by hand, called the way Claude calls them.

Through `direct.call_tool_as_person`, so the grant, the person's permission and
the route's own request model are all under test along with the service. What
these pin:

* a balanced entry posts at once, in the general journal, audited as the person
  via the connector; a retry returns the first entry instead of a second;
* AR and AP lines, unbalanced entries and locked periods are refused;
* only hand-written entries reverse here, once, and not while reconciled;
* a categorized bank line takes the line's own date, amount and direction, and
  is matched in the open reconciliation;
* accounts get the next code of their type, and banks, AR and AP can't be added.
"""

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import establish_tenant_context
from amoeba_api.services.agent_runtime import direct, registry, system_agents

BUSINESS = UUID("17000000-0000-0000-0000-0000000000a1")
OWNER = UUID("47000000-0000-0000-0000-0000000000b1")
VIEWER = UUID("47000000-0000-0000-0000-0000000000b2")
AR = UUID("67000000-0000-0000-0000-0000000000c1")
AP = UUID("67000000-0000-0000-0000-0000000000c2")
BLUEVINE = UUID("67000000-0000-0000-0000-0000000000c3")
OWNER_DRAW = UUID("67000000-0000-0000-0000-0000000000c4")
SALES = UUID("67000000-0000-0000-0000-0000000000c5")
SOFTWARE = UUID("67000000-0000-0000-0000-0000000000c6")
LOANS = UUID("67000000-0000-0000-0000-0000000000c7")
BANK = UUID("67000000-0000-0000-0000-0000000000d1")
MISC = UUID("77000000-0000-0000-0000-0000000000e1")


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
    """An owner who may write the books and a viewer who may not, a chart with
    the control accounts in it, a general journal, and a Bluevine account."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                "VALUES ('accounting.write','accounting','medium') ON CONFLICT (permission_key) DO NOTHING"
            )
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, status, "
                "base_currency) VALUES (%s,'Hand Co LLC','Hand Co','hand-co','active','USD')",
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
                "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = 'accounting.write'",
                (BUSINESS, owner_role),
            )
            for profile_id, role_id in ((OWNER, owner_role), (VIEWER, viewer_role)):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, "
                    "primary_email, status) VALUES (%s,%s,'Person',%s,'active')",
                    (profile_id, profile_id, f"{profile_id}@hand.test"),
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
            for account_id, code, name, kind, normal in (
                (AR, "1.121.000", "Accounts Receivable", "asset_receivable", "debit"),
                (BLUEVINE, "1.103.000", "Bluevine", "asset_cash", "debit"),
                (AP, "2.111.000", "Accounts Payable", "liability_payable", "credit"),
                (LOANS, "2.201.000", "Long-term loans", "liability_non_current", "credit"),
                (OWNER_DRAW, "3.101.000", "Owner's Current Account", "equity", "credit"),
                (SALES, "4.101.000", "Product Sales", "income", "credit"),
                (SOFTWARE, "6.101.000", "Subscriptions", "expense", "debit"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, name, "
                    "account_type, normal_balance) VALUES (%s,%s,%s,%s,%s,%s)",
                    (account_id, BUSINESS, code, name, kind, normal),
                )
            cursor.execute(
                "INSERT INTO amoeba.accounting_journals (id, business_id, journal_code, name, "
                "journal_type) VALUES (%s,%s,'MISC','Miscellaneous Operations','general'), "
                "(%s,%s,'EXCH','Exchange Difference','general')",
                (MISC, BUSINESS, uuid4(), BUSINESS),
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


async def _scalar(db: AsyncSession, sql: str, **params):
    return (await db.execute(text(sql), params)).scalar_one()


def _loan(amount: str = "300.00", reference: str | None = "CHASE TRANSFER") -> dict:
    return {
        "entry_date": "2026-08-04",
        "description": "Loan from owner",
        "reference": reference,
        "lines": [
            {"ledger_account_id": str(BLUEVINE), "debit": amount},
            {"ledger_account_id": str(LOANS), "credit": amount},
        ],
    }


async def _import(db: AsyncSession, *rows: tuple[str, str, str]) -> dict[str, str]:
    """Statement lines on Bluevine, returning description → id."""
    result = await _call(
        db, "bank.statement_import", bank_account_id=str(BANK),
        rows=[{"transaction_date": d, "amount": a, "description": desc} for d, a, desc in rows],
    )
    assert result.is_error is False, result.text
    found = (await db.execute(text(
        "SELECT description, id FROM amoeba.bank_transactions WHERE bank_account_id = :b"
    ), {"b": BANK})).all()
    return {description: str(row_id) for description, row_id in found}


# ── Entries ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_entry_posts_in_the_general_journal_and_is_audited(session):
    result = await _call(session, "journal_entries.create", **_loan())
    assert result.is_error is False, result.text
    entry = result.output
    assert entry["status"] == "posted"
    assert entry["source_type"] == "manual"
    assert entry["journal_code"] == "MISC"
    assert entry["currency"] == "USD"
    assert Decimal(entry["total_debit"]) == Decimal("300") == Decimal(entry["total_credit"])
    assert {(line["account_code"], Decimal(line["debit"]), Decimal(line["credit"])) for line in entry["lines"]} == {
        ("1.103.000", Decimal("300"), Decimal("0")),
        ("2.201.000", Decimal("0"), Decimal("300")),
    }
    audit = (await session.execute(text(
        "SELECT action_key, request_id FROM amoeba.audit_events "
        "WHERE resource_type = 'journal_entry' AND resource_id = :id"
    ), {"id": entry["id"]})).one()
    assert audit.action_key == "journal_entry.posted"
    assert audit.request_id.startswith("mcp:")


@pytest.mark.anyio
async def test_a_retried_entry_returns_the_first(session):
    first = await _call(session, "journal_entries.create", **_loan())
    again = await _call(session, "journal_entries.create", **_loan())
    assert again.is_error is False, again.text
    assert again.output["id"] == first.output["id"]
    # A real twin needs a different reference, and then posts.
    twin = await _call(session, "journal_entries.create", **_loan(reference="CHASE TRANSFER 2"))
    assert twin.output["id"] != first.output["id"]
    assert await _scalar(
        session, "SELECT count(*) FROM amoeba.journal_entries WHERE source_type = 'manual'"
    ) == 2


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("lines", "problem"),
    [
        (
            [{"ledger_account_id": str(BLUEVINE), "debit": "300.00"},
             {"ledger_account_id": str(LOANS), "credit": "299.99"}],
            "Debits total 300.00 and credits total 299.99",
        ),
        (
            [{"ledger_account_id": str(AR), "debit": "50.00"},
             {"ledger_account_id": str(SALES), "credit": "50.00"}],
            "Receivables and payables move only through invoices and bills",
        ),
        (
            [{"ledger_account_id": str(SOFTWARE), "debit": "50.00"},
             {"ledger_account_id": str(AP), "credit": "50.00"}],
            "Receivables and payables move only through invoices and bills",
        ),
        (
            [{"ledger_account_id": str(BLUEVINE), "debit": "10.00", "credit": "10.00"},
             {"ledger_account_id": str(LOANS), "credit": "0"}],
            "exactly one side",
        ),
        (
            [{"ledger_account_id": str(BLUEVINE), "debit": "10.005"},
             {"ledger_account_id": str(LOANS), "credit": "10.005"}],
            "decimal",
        ),
    ],
)
async def test_bad_entries_are_refused_in_words(session, lines, problem):
    result = await _call(
        session, "journal_entries.create",
        entry_date="2026-08-04", description="Bad", lines=lines,
    )
    assert result.is_error is True
    assert problem in result.text
    assert await _scalar(session, "SELECT count(*) FROM amoeba.journal_entries") == 0


@pytest.mark.anyio
async def test_a_locked_period_refuses_the_entry(session):
    await session.execute(text(
        "INSERT INTO amoeba.tax_periods (business_id, tax_year, period_code, starts_on, ends_on, status) "
        "VALUES (:b, 2026, '2026-08', '2026-08-01', '2026-08-31', 'locked')"
    ), {"b": BUSINESS})
    result = await _call(session, "journal_entries.create", **_loan())
    assert result.is_error is True
    assert "2026-08" in result.text and "locked" in result.text


@pytest.mark.anyio
async def test_a_person_without_accounting_write_is_refused(session):
    result = await _call(session, "journal_entries.create", user=VIEWER, **_loan())
    assert result.is_error is True
    assert await _scalar(session, "SELECT count(*) FROM amoeba.journal_entries") == 0


# ── Reversal ──────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_reversal_mirrors_the_entry_once(session):
    entry = (await _call(session, "journal_entries.create", **_loan())).output
    result = await _call(
        session, "journal_entries.reverse", entry_id=entry["id"],
        reason="Was a contribution, not a loan", reversal_date="2026-08-31",
    )
    assert result.is_error is False, result.text
    reversal = result.output
    assert reversal["reversal_of_entry_id"] == entry["id"]
    assert reversal["entry_date"] == "2026-08-31"
    assert {(line["account_code"], Decimal(line["debit"]), Decimal(line["credit"])) for line in reversal["lines"]} == {
        ("1.103.000", Decimal("0"), Decimal("300")),
        ("2.201.000", Decimal("300"), Decimal("0")),
    }
    # The loan account nets to nothing.
    assert await _scalar(
        session, "SELECT sum(debit - credit) FROM amoeba.journal_lines WHERE ledger_account_id = :a", a=LOANS
    ) == 0

    detail = await _call(session, "journal_entries.reverse", entry_id=entry["id"], reason="Again")
    assert detail.is_error is True and "already reversed" in detail.text.lower()
    of_reversal = await _call(session, "journal_entries.reverse", entry_id=reversal["id"], reason="Undo")
    assert of_reversal.is_error is True and "reverses another entry" in of_reversal.text


@pytest.mark.anyio
async def test_a_document_entry_is_reversed_on_its_document_not_here(session):
    entry_id = await _scalar(session, """
        INSERT INTO amoeba.journal_entries (business_id, journal_id, entry_number, entry_date,
            status, currency, source_type)
        VALUES (:b, :j, 'JE-900001', '2026-10-02', 'posted', 'USD', 'vendor_bill_payment')
        RETURNING id
    """, b=BUSINESS, j=MISC)
    result = await _call(session, "journal_entries.reverse", entry_id=str(entry_id), reason="Wrong bank")
    assert result.is_error is True
    assert "reverse the payment on the bill" in result.text


# ── Bank lines ────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_categorize_books_the_line_and_matches_it(session):
    ids = await _import(
        session,
        ("2026-08-04", "300.00", "CHASE TRANSFER IN"),
        ("2026-09-05", "-19.89", "HARRIS TEETER"),
    )
    rec = await _call(
        session, "reconciliation.start", bank_account_id=str(BANK),
        statement_starts_on="2026-08-01", statement_ends_on="2026-09-30",
        statement_opening_balance="0", statement_closing_balance="280.11",
    )
    assert rec.is_error is False, rec.text

    money_in = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["CHASE TRANSFER IN"], ledger_account_id=str(LOANS),
    )
    assert money_in.is_error is False, money_in.text
    entry = money_in.output["entry"]
    assert money_in.output["matched_in"] == rec.output["reconciliation_number"]
    assert entry["entry_date"] == "2026-08-04"
    assert entry["source_type"] == "bank_categorization"
    assert {(line["account_code"], Decimal(line["debit"]), Decimal(line["credit"])) for line in entry["lines"]} == {
        ("1.103.000", Decimal("300"), Decimal("0")),
        ("2.201.000", Decimal("0"), Decimal("300")),
    }

    money_out = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["HARRIS TEETER"], ledger_account_id=str(OWNER_DRAW),
    )
    assert {(line["account_code"], Decimal(line["debit"]), Decimal(line["credit"])) for line in money_out.output["entry"]["lines"]} == {
        ("1.103.000", Decimal("0"), Decimal("19.89")),
        ("3.101.000", Decimal("19.89"), Decimal("0")),
    }

    # Nothing left to explain: both lines are booked and matched.
    assert await _scalar(
        session, "SELECT count(*) FROM amoeba.reconciliation_items WHERE reconciliation_id = :r",
        r=rec.output["id"],
    ) == 2

    unmatched = await _call(session, "bank.transactions_recent", unmatched_only=True)
    assert unmatched.output["transactions"] == []


@pytest.mark.anyio
async def test_categorize_retry_returns_the_first_and_a_rebook_needs_a_reversal(session):
    ids = await _import(session, ("2026-08-10", "33.00", "PAYPAL TRANSFER"))
    first = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["PAYPAL TRANSFER"], ledger_account_id=str(SALES),
    )
    again = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["PAYPAL TRANSFER"], ledger_account_id=str(SALES),
    )
    assert again.output["entry"]["id"] == first.output["entry"]["id"]

    other = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["PAYPAL TRANSFER"], ledger_account_id=str(LOANS),
    )
    assert other.is_error is True and "Reverse that entry first" in other.text

    # No open reconciliation, so it wasn't matched, and reversing frees the line.
    assert first.output["matched_in"] is None
    undone = await _call(
        session, "journal_entries.reverse", entry_id=first.output["entry"]["id"], reason="Wrong account"
    )
    assert undone.is_error is False, undone.text
    rebooked = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["PAYPAL TRANSFER"], ledger_account_id=str(LOANS),
    )
    assert rebooked.is_error is False, rebooked.text


@pytest.mark.anyio
async def test_a_matched_entry_is_not_reversed(session):
    ids = await _import(session, ("2026-08-04", "300.00", "CHASE TRANSFER IN"))
    await _call(
        session, "reconciliation.start", bank_account_id=str(BANK),
        statement_starts_on="2026-08-01", statement_ends_on="2026-08-31",
        statement_opening_balance="0", statement_closing_balance="300",
    )
    booked = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["CHASE TRANSFER IN"], ledger_account_id=str(LOANS),
    )
    result = await _call(
        session, "journal_entries.reverse", entry_id=booked.output["entry"]["id"], reason="No"
    )
    assert result.is_error is True and "Unmatch it there" in result.text


@pytest.mark.anyio
async def test_categorize_refuses_the_banks_own_account_and_control_accounts(session):
    ids = await _import(session, ("2026-08-04", "300.00", "CHASE TRANSFER IN"))
    own = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["CHASE TRANSFER IN"], ledger_account_id=str(BLUEVINE),
    )
    assert own.is_error is True and "own account" in own.text
    control = await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["CHASE TRANSFER IN"], ledger_account_id=str(AR),
    )
    assert control.is_error is True
    assert await _scalar(session, "SELECT count(*) FROM amoeba.journal_entries") == 0


# ── Accounts ──────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_new_account_gets_the_next_code_of_its_type(session):
    result = await _call(
        session, "ledger.accounts_create",
        name="Loan from owner", account_type="liability_non_current",
    )
    assert result.is_error is False, result.text
    assert result.output["account_code"] == "2.201.001"
    assert result.output["normal_balance"] == "credit"

    income = await _call(
        session, "ledger.accounts_create",
        name="Shopify Partner Commissions", account_type="income",
    )
    assert income.output["account_code"] == "4.101.001"

    again = await _call(
        session, "ledger.accounts_create",
        name="Loan from owner", account_type="liability_non_current",
    )
    assert again.output["id"] == result.output["id"]

    listed = await _call(session, "ledger.accounts_list")
    by_code = {a["account_code"]: a for a in listed.output["accounts"]}
    assert by_code["2.201.001"]["manual_entries_allowed"] is True
    assert by_code["1.121.000"]["manual_entries_allowed"] is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("payload", "problem"),
    [
        ({"name": "product sales", "account_type": "income"}, "already called"),
        ({"name": "Chase", "account_type": "asset_cash"}, "through bank accounts"),
        ({"name": "AR 2", "account_type": "asset_receivable"}, "maintained by Amoeba"),
        ({"name": "Odd", "account_type": "cost_of_revenue"}, "not an account type"),
        ({"name": "Dup code", "account_type": "income", "account_code": "4.101.000"}, "already Product Sales"),
    ],
)
async def test_bad_accounts_are_refused(session, payload, problem):
    result = await _call(session, "ledger.accounts_create", **payload)
    assert result.is_error is True
    assert problem in result.text


@pytest.mark.anyio
async def test_rename_checks_the_version(session):
    created = (await _call(
        session, "ledger.accounts_create", name="Loan from owner", account_type="liability_non_current",
    )).output
    renamed = await _call(
        session, "ledger.accounts_update", account_id=created["id"],
        expected_version=created["version"], name="Loan from owner",
    )
    assert renamed.is_error is False, renamed.text
    assert renamed.output["name"] == "Loan from owner"
    stale = await _call(
        session, "ledger.accounts_update", account_id=created["id"],
        expected_version=created["version"], name="Again",
    )
    assert stale.is_error is True and "changed since it was read" in stale.text


# ── Reads a new conversation needs ────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_new_conversation_can_find_and_read_an_open_reconciliation(session):
    ids = await _import(
        session,
        ("2026-08-04", "300.00", "CHASE TRANSFER IN"),
        ("2026-09-05", "-19.89", "HARRIS TEETER"),
    )
    started = await _call(
        session, "reconciliation.start", bank_account_id=str(BANK),
        statement_starts_on="2026-08-01", statement_ends_on="2026-09-30",
        statement_opening_balance="0", statement_closing_balance="280.11",
    )
    await _call(
        session, "bank.transactions_categorize",
        bank_transaction_id=ids["CHASE TRANSFER IN"], ledger_account_id=str(LOANS),
    )

    listed = await _call(session, "reconciliations.list", open_only=True)
    assert listed.is_error is False, listed.text
    [rec] = listed.output["reconciliations"]
    assert rec["id"] == started.output["id"]
    assert rec["bank_account_name"] == "Operating"
    assert Decimal(rec["difference"]) == Decimal("-19.89")

    detail = await _call(session, "reconciliation.get", reconciliation_id=rec["id"])
    assert detail.is_error is False, detail.text
    assert detail.output["matched_count"] == 1
    assert "matched" not in detail.output
    assert [line["id"] for line in detail.output["unmatched_bank_lines"]] == [ids["HARRIS TEETER"]]
    assert detail.output["unmatched_book_count"] == 0


@pytest.mark.anyio
async def test_bank_lines_read_a_window_and_say_where_to_continue(session):
    await _import(
        session,
        ("2026-05-01", "-1.00", "MAY"),
        ("2026-06-01", "-2.00", "JUNE"),
        ("2026-07-01", "-3.00", "JULY"),
    )
    window = await _call(
        session, "bank.transactions_recent", date_from="2026-05-01", date_to="2026-06-30"
    )
    assert [t["description"] for t in window.output["transactions"]] == ["JUNE", "MAY"]
    assert "older_not_shown" not in window.output

    first = await _call(session, "bank.transactions_recent", limit=2)
    assert [t["description"] for t in first.output["transactions"]] == ["JULY", "JUNE"]
    assert first.output["older_not_shown"] == 1
    assert first.output["next_date_to"] == "2026-06-01"


# ── Routes ────────────────────────────────────────────────────────────────────


@pytest.fixture()
def client(clean_database):
    """The app over the same seed, signed in as whoever `client.person` names."""
    import asyncio

    from fastapi.testclient import TestClient

    from amoeba_api.api.dependencies import get_session
    from amoeba_api.auth.claims import Principal
    from amoeba_api.auth.dependencies import get_principal
    from amoeba_api.core.config import Environment, Settings
    from amoeba_api.main import create_app

    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused"))
    app.state.test_database = clean_database
    signed_in = {"id": OWNER}

    def principal() -> Principal:
        return Principal(
            profile_id=signed_in["id"], auth_user_id=signed_in["id"],
            email=f"{signed_in['id']}@hand.test", display_name="Person",
        )

    async def provide_session():
        async with AsyncSession(engine) as db:
            try:
                yield db
            except Exception:
                await db.rollback()
                raise

    app.dependency_overrides[get_principal] = principal
    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            test_client.signed_in = signed_in
            yield test_client
    finally:
        asyncio.run(engine.dispose())


def _url(path: str) -> str:
    return f"/v1/businesses/{BUSINESS}/accounting/{path}"


def test_routes_post_reverse_and_show_the_link(client):
    posted = client.post(_url("journal-entries"), json=_loan(), headers={"Idempotency-Key": "loan-1"})
    assert posted.status_code == 201, posted.text
    entry = posted.json()["data"]
    replay = client.post(_url("journal-entries"), json=_loan(), headers={"Idempotency-Key": "loan-1"})
    assert replay.json()["data"]["id"] == entry["id"]

    reversed_ = client.post(_url(f"journal-entries/{entry['id']}/reverse"), json={"reason": "Wrong"})
    assert reversed_.status_code == 201, reversed_.text
    detail = client.get(_url(f"journal-entries/{entry['id']}")).json()["data"]
    assert detail["reversed_by_entry_id"] == reversed_.json()["data"]["id"]


def test_routes_create_and_rename_an_account(client):
    created = client.post(_url("ledger-accounts"), json={"name": "Loan from owner", "account_type": "liability_non_current"})
    assert created.status_code == 201, created.text
    account = created.json()["data"]
    renamed = client.patch(
        _url(f"ledger-accounts/{account['id']}"),
        json={"expected_version": account["version"], "name": "Loan from owner"},
    )
    assert renamed.status_code == 200, renamed.text
    chart = client.get(_url("chart-of-accounts")).json()["data"]
    assert "Loan from owner" in {a["name"] for a in chart}


def test_routes_need_accounting_write(client):
    client.signed_in["id"] = VIEWER
    for method, path, body in (
        ("post", "journal-entries", _loan()),
        ("post", "ledger-accounts", {"name": "X", "account_type": "income"}),
        ("post", f"bank-transactions/{uuid4()}/categorize", {"ledger_account_id": str(LOANS)}),
    ):
        response = getattr(client, method)(_url(path), json=body)
        assert response.status_code == 403, (path, response.text)
