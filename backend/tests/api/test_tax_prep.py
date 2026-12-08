"""Tax Prep: a period's figures, the lines behind them, and the readiness check.

What is worth protecting here is that no number on this screen can be invented.

* Only `tax_transactions` whose journal entry is `status = 'posted'` count. A
  draft entry, and a row with no entry at all, are excluded from every total —
  and reported separately, so a period does not answer "0.00" for tax it holds
  but cannot trace.
* Currencies are never summed together, because Amoeba does not convert.
* `net_due` subtracts only the *recoverable* share of input tax.
* One business can never see another's tax, through the route or under RLS.
* The export escapes formula injection and caps its rows the way the audit
  export does, because both carry text that users and agents wrote.
"""

import csv
import io
from collections.abc import AsyncIterator, Iterator
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.main import create_app
from amoeba_api.services import scheduled_jobs, tax_prep

BUSINESS = UUID("10000000-0000-0000-0000-0000000000b1")
OTHER = UUID("10000000-0000-0000-0000-0000000000b2")
PROFILE_ID = UUID("40000000-0000-0000-0000-0000000000b3")
AUTH_USER_ID = UUID("40000000-0000-0000-0000-0000000000b4")
ROLE_ID = UUID("40000000-0000-0000-0000-0000000000b5")

VENDOR = UUID("50000000-0000-0000-0000-0000000000b6")
CUSTOMER = UUID("50000000-0000-0000-0000-0000000000b7")

JOURNAL = UUID("60000000-0000-0000-0000-0000000000b8")
CASH = UUID("60000000-0000-0000-0000-0000000000b9")
SALES = UUID("60000000-0000-0000-0000-0000000000ba")
EXPENSE = UUID("60000000-0000-0000-0000-0000000000bb")

CODE_OUT = UUID("90000000-0000-0000-0000-0000000000c1")
CODE_IN = UUID("90000000-0000-0000-0000-0000000000c2")
CODE_IN_HALF = UUID("90000000-0000-0000-0000-0000000000c3")

#: Every period is fixed and in the past, so "the most recent ended period" is
#: the same period whatever day the suite runs on. `FUTURE` is the control: it
#: is the newest period there is, and the default must still not pick it.
FEBRUARY = UUID("a0000000-0000-0000-0000-0000000000d1")
MARCH = UUID("a0000000-0000-0000-0000-0000000000d2")
FUTURE = UUID("a0000000-0000-0000-0000-0000000000d3")
OTHER_PERIOD = UUID("a0000000-0000-0000-0000-0000000000d4")

BILL_ONE = UUID("b0000000-0000-0000-0000-0000000000e1")
BILL_TWO = UUID("b0000000-0000-0000-0000-0000000000e2")
INVOICE_ONE = UUID("b0000000-0000-0000-0000-0000000000e3")

PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="preparer@tax.test",
    display_name="Tess Preparer",
)


# ---------------------------------------------------------------------------
# Group 1 — the pure parts. No database.
# ---------------------------------------------------------------------------


def test_the_posted_filter_is_an_inner_join_not_a_left_join() -> None:
    """The defect this guards against is the trial balance's old one.

    A `LEFT JOIN amoeba.journal_entries ... AND je.status = 'posted'` cannot
    remove a `tax_transactions` row; it only nulls the entry's columns, and
    every draft document's tax would land in the return.
    """
    assert "LEFT JOIN amoeba.journal_entries" not in tax_prep._POSTED_FROM
    assert "JOIN amoeba.journal_entries" in tax_prep._POSTED_FROM
    assert "je.status = 'posted'" in tax_prep._POSTED_FROM
    # Every read of the figures goes through it.
    assert tax_prep._POSTED_FROM in tax_prep._LINE_SELECT


def test_the_rate_is_read_back_and_never_recomputed() -> None:
    """Deriving a rate from `tax_rates` would let an edit restate a posted
    period, so the only source is the row's own reporting metadata."""
    import inspect

    source = inspect.getsource(tax_prep)
    assert "reporting_metadata->>'rate'" in source
    assert "amoeba.tax_rates" not in source


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("2026-03-31|a0000000-0000-0000-0000-0000000000d2", (date(2026, 3, 31), MARCH)),
    ],
)
def test_parse_cursor(raw, expected) -> None:
    assert tax_prep.parse_cursor(raw) == expected


@pytest.mark.parametrize("raw", ["nonsense", "2026-03-31", "2026-13-01|" + str(MARCH), "|"])
def test_a_malformed_cursor_is_refused_rather_than_ignored(raw: str) -> None:
    """Silently returning page one would read as the end of the list."""
    with pytest.raises(ApplicationError) as caught:
        tax_prep.parse_cursor(raw)
    assert caught.value.status_code == 422


def test_limit_is_clamped_not_rejected_in_the_service() -> None:
    assert tax_prep.clamp_limit(None) == tax_prep.DEFAULT_PAGE_SIZE
    assert tax_prep.clamp_limit(0) == 1
    assert tax_prep.clamp_limit(10_000) == tax_prep.MAX_PAGE_SIZE


def _csv_text(lines: list[dict], totals: dict, *, truncated: bool = False) -> str:
    return "".join(
        tax_prep.render_csv(
            lines,
            period={"period_code": "2026-03"},
            totals=totals,
            truncated=truncated,
        )
    )


def _line(**overrides) -> dict:
    line = {
        "id": str(uuid4()),
        "transaction_date": "2026-03-10",
        "direction": "output",
        "currency": "USD",
        "taxable_amount": "1000.000000",
        "tax_amount": "200.000000",
        "recoverable_amount": "0.000000",
        "tax_code": "VAT-OUT",
        "tax_code_id": str(CODE_OUT),
        "rate": "0.20",
        "source_type": "invoice",
        "source_id": str(INVOICE_ONE),
        "source_number": "INV-1",
        "journal_entry_id": str(uuid4()),
        "journal_line_id": None,
        "entry_number": "JE-1",
        "entry_date": "2026-03-10",
    }
    line.update(overrides)
    return line


def test_the_export_escapes_a_document_number_that_is_a_formula() -> None:
    """A bill number is text a vendor chose; it must not run on open."""
    body = _csv_text([_line(source_number="=cmd|' /C calc'!A0")], {"currencies": []})
    rows = list(csv.DictReader(io.StringIO(body)))

    assert rows[0]["source_number"].startswith("'=")
    assert rows[0]["tax_amount"] == "200.000000"


def test_the_export_carries_the_periods_totals_per_currency() -> None:
    body = _csv_text(
        [_line()],
        {
            "currencies": ["EUR", "USD"],
            "output_tax": {"EUR": "40", "USD": "200"},
            "input_tax": {"EUR": "0", "USD": "180"},
            "recoverable_input_tax": {"EUR": "0", "USD": "140"},
            "net_due": {"EUR": "40", "USD": "60"},
        },
    )

    assert "# Totals 2026-03 USD: output tax 200" in body
    assert "net due 60" in body
    assert "# Totals 2026-03 EUR" in body


def test_a_period_with_no_posted_tax_says_so_rather_than_printing_zero() -> None:
    body = _csv_text([], {"currencies": []})

    assert "No posted tax transactions in 2026-03" in body
    assert "Nothing is being estimated here." in body


def test_a_truncated_export_says_so_and_keeps_the_whole_periods_totals() -> None:
    body = _csv_text([], {"currencies": []}, truncated=True)

    assert "Truncated" in body
    assert f"{tax_prep.EXPORT_ROW_LIMIT:,}" in body
    assert "totals below still cover the whole period" in body


def test_the_export_names_what_it_could_not_include() -> None:
    body = _csv_text(
        [],
        {"currencies": [], "excluded_transactions": {"unposted": 2, "untraced": 1}},
    )

    assert "# Not included: 2 transaction(s) whose journal entry is not posted" in body
    assert "1 with no journal entry at all" in body


# ---------------------------------------------------------------------------
# Group 2 — behaviour against a real ledger.
#
# `clean_database` comes from `tests/conftest.py` and skips with a reason when
# the local PostgreSQL harness cannot be built, so an unavailable database is
# reported as "not run" rather than as a pass.
# ---------------------------------------------------------------------------


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _entry(cursor, *, business_id: UUID, day: str, amount: str, status: str, currency: str) -> UUID:
    entry_id = uuid4()
    cursor.execute(
        "INSERT INTO amoeba.journal_entries (id, business_id, journal_id, entry_number, "
        "entry_date, status, currency) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (entry_id, business_id, JOURNAL, f"JE-{entry_id}", day, status, currency),
    )
    cursor.execute(
        "INSERT INTO amoeba.journal_lines (business_id, journal_entry_id, line_number, "
        "ledger_account_id, debit, credit) VALUES (%s,%s,1,%s,%s,0), (%s,%s,2,%s,0,%s)",
        (business_id, entry_id, CASH, amount, business_id, entry_id, SALES, amount),
    )
    return entry_id


def _tax_row(
    cursor,
    *,
    business_id: UUID,
    period_id: UUID,
    entry_id: UUID | None,
    source_type: str,
    source_id: UUID,
    tax_code_id: UUID | None,
    direction: str,
    taxable: str,
    tax: str,
    recoverable: str,
    day: str,
    currency: str = "USD",
    metadata: str = '{"rate":"0.20"}',
) -> None:
    cursor.execute(
        "INSERT INTO amoeba.tax_transactions (business_id, tax_period_id, source_type, "
        "source_id, journal_entry_id, tax_code_id, direction, taxable_amount, tax_amount, "
        "recoverable_amount, currency, transaction_date, reporting_metadata) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
        (
            business_id, period_id, source_type, source_id, entry_id, tax_code_id,
            direction, taxable, tax, recoverable, currency, day, metadata,
        ),
    )


def _seed(connection) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, "
                "primary_email, status) VALUES (%s,%s,'Tess Preparer','preparer@tax.test','active')",
                (PROFILE_ID, AUTH_USER_ID),
            )
            for business_id, name, slug in (
                (BUSINESS, "Tax Co", "tax-co"),
                (OTHER, "Other Co", "other-co"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, "
                    "status, base_currency) VALUES (%s,%s,%s,%s,'active','USD')",
                    (business_id, f"{name} LLC", name, slug),
                )
            membership_id = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status, "
                "joined_at) VALUES (%s,%s,%s,'active',now())",
                (membership_id, BUSINESS, PROFILE_ID),
            )
            cursor.execute(
                "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, "
                "risk_ceiling) VALUES (%s,%s,'preparer','Preparer','medium')",
                (ROLE_ID, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                "VALUES (%s,%s,%s)",
                (BUSINESS, membership_id, ROLE_ID),
            )
            cursor.execute(
                "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                "VALUES (%s,%s,'organization','Paper Supplier'), (%s,%s,'organization','Good Customer')",
                (VENDOR, BUSINESS, CUSTOMER, BUSINESS),
            )
            for business_id in (BUSINESS, OTHER):
                for account_id, code, name, kind, normal in (
                    (CASH, "1000", "Cash", "asset_cash", "debit"),
                    (SALES, "4000", "Sales", "income", "credit"),
                    (EXPENSE, "6000", "Expenses", "expense", "debit"),
                ):
                    cursor.execute(
                        "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, "
                        "name, account_type, normal_balance) VALUES (%s,%s,%s,%s,%s,%s)",
                        (
                            account_id if business_id == BUSINESS else uuid4(),
                            business_id, code, name, kind, normal,
                        ),
                    )
                cursor.execute(
                    "INSERT INTO amoeba.accounting_journals (id, business_id, journal_code, "
                    "name, journal_type) VALUES (%s,%s,'GEN','General','general')",
                    (JOURNAL if business_id == BUSINESS else uuid4(), business_id),
                )
            for code_id, code, direction, recoverability in (
                (CODE_OUT, "VAT-OUT", "output", 0),
                (CODE_IN, "VAT-IN", "input", 100),
                (CODE_IN_HALF, "VAT-IN-H", "input", 50),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.tax_codes (id, business_id, tax_code, name, tax_type, "
                    "direction, recoverability_percent) VALUES (%s,%s,%s,%s,'sale',%s,%s)",
                    (code_id, BUSINESS, code, code, direction, recoverability),
                )
            for period_id, business_id, code, starts, ends in (
                (FEBRUARY, BUSINESS, "2026-02", "2026-02-01", "2026-02-28"),
                (MARCH, BUSINESS, "2026-03", "2026-03-01", "2026-03-31"),
                # Deliberately far in the future: it is the newest period, and
                # the default must still choose March.
                (FUTURE, BUSINESS, "2099-01", "2099-01-01", "2099-01-31"),
                (OTHER_PERIOD, OTHER, "2026-03", "2026-03-01", "2026-03-31"),
            ):
                cursor.execute(
                    "INSERT INTO amoeba.tax_periods (id, business_id, tax_year, period_code, "
                    "starts_on, ends_on, status) VALUES (%s,%s,%s,%s,%s,%s,'open')",
                    (period_id, business_id, int(code[:4]), code, starts, ends),
                )

            # ── March, the period under test ──────────────────────────────
            # Output tax on an invoice: 1,000 taxable at 20%.
            entry = _entry(
                cursor, business_id=BUSINESS, day="2026-03-10", amount="1200",
                status="posted", currency="USD",
            )
            cursor.execute(
                "INSERT INTO amoeba.invoices (id, business_id, invoice_number, customer_id, "
                "status, issue_date, currency, total, journal_entry_id) "
                "VALUES (%s,%s,'INV-1',%s,'posted','2026-03-10','USD',1200,%s)",
                (INVOICE_ONE, BUSINESS, CUSTOMER, entry),
            )
            _tax_row(
                cursor, business_id=BUSINESS, period_id=MARCH, entry_id=entry,
                source_type="invoice", source_id=INVOICE_ONE, tax_code_id=CODE_OUT,
                direction="output", taxable="1000", tax="200", recoverable="0",
                day="2026-03-10",
            )
            # Input tax on a bill, fully recoverable: 500 at 20%.
            entry = _entry(
                cursor, business_id=BUSINESS, day="2026-03-12", amount="600",
                status="posted", currency="USD",
            )
            cursor.execute(
                "INSERT INTO amoeba.vendor_bills (id, business_id, vendor_id, bill_number, "
                "status, bill_date, currency, total, journal_entry_id) "
                "VALUES (%s,%s,%s,'BILL-1','posted','2026-03-12','USD',600,%s)",
                (BILL_ONE, BUSINESS, VENDOR, entry),
            )
            _tax_row(
                cursor, business_id=BUSINESS, period_id=MARCH, entry_id=entry,
                source_type="vendor_bill", source_id=BILL_ONE, tax_code_id=CODE_IN,
                direction="input", taxable="500", tax="100", recoverable="100",
                day="2026-03-12",
            )
            # Input tax on a bill, half recoverable: 400 at 20%, 40 reclaimable.
            entry = _entry(
                cursor, business_id=BUSINESS, day="2026-03-15", amount="480",
                status="posted", currency="USD",
            )
            cursor.execute(
                "INSERT INTO amoeba.vendor_bills (id, business_id, vendor_id, bill_number, "
                "status, bill_date, currency, total, journal_entry_id) "
                "VALUES (%s,%s,%s,'BILL-2','posted','2026-03-15','USD',480,%s)",
                (BILL_TWO, BUSINESS, VENDOR, entry),
            )
            _tax_row(
                cursor, business_id=BUSINESS, period_id=MARCH, entry_id=entry,
                source_type="vendor_bill", source_id=BILL_TWO, tax_code_id=CODE_IN_HALF,
                direction="input", taxable="400", tax="80", recoverable="40",
                day="2026-03-15",
            )
            # A second currency, which must never be added to the first.
            entry = _entry(
                cursor, business_id=BUSINESS, day="2026-03-20", amount="240",
                status="posted", currency="EUR",
            )
            _tax_row(
                cursor, business_id=BUSINESS, period_id=MARCH, entry_id=entry,
                source_type="invoice", source_id=uuid4(), tax_code_id=CODE_OUT,
                direction="output", taxable="200", tax="40", recoverable="0",
                day="2026-03-20", currency="EUR",
            )
            # Excluded: a draft entry's tax, and tax with no entry at all.
            draft = _entry(
                cursor, business_id=BUSINESS, day="2026-03-25", amount="1198.80",
                status="draft", currency="USD",
            )
            _tax_row(
                cursor, business_id=BUSINESS, period_id=MARCH, entry_id=draft,
                source_type="invoice", source_id=uuid4(), tax_code_id=CODE_OUT,
                direction="output", taxable="999", tax="199.80", recoverable="0",
                day="2026-03-25",
            )
            _tax_row(
                cursor, business_id=BUSINESS, period_id=MARCH, entry_id=None,
                source_type="invoice", source_id=uuid4(), tax_code_id=CODE_OUT,
                direction="output", taxable="35", tax="7", recoverable="0",
                day="2026-03-28",
            )

            # ── February, to prove the period filter ──────────────────────
            entry = _entry(
                cursor, business_id=BUSINESS, day="2026-02-10", amount="300",
                status="posted", currency="USD",
            )
            _tax_row(
                cursor, business_id=BUSINESS, period_id=FEBRUARY, entry_id=entry,
                source_type="invoice", source_id=uuid4(), tax_code_id=CODE_OUT,
                direction="output", taxable="250", tax="50", recoverable="0",
                day="2026-02-10",
            )


def _seed_other_tenant_tax(connection) -> None:
    """The other business gets its own posted tax, in the same month."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM amoeba.accounting_journals WHERE business_id = %s", (OTHER,)
            )
            journal = cursor.fetchone()[0]
            cursor.execute(
                "SELECT id FROM amoeba.ledger_accounts WHERE business_id = %s ORDER BY account_code",
                (OTHER,),
            )
            accounts = [row[0] for row in cursor.fetchall()]
            entry_id = uuid4()
            cursor.execute(
                "INSERT INTO amoeba.journal_entries (id, business_id, journal_id, entry_number, "
                "entry_date, status, currency) VALUES (%s,%s,%s,'JE-OTHER','2026-03-11','posted','USD')",
                (entry_id, OTHER, journal),
            )
            cursor.execute(
                "INSERT INTO amoeba.journal_lines (business_id, journal_entry_id, line_number, "
                "ledger_account_id, debit, credit) VALUES (%s,%s,1,%s,5000,0), (%s,%s,2,%s,0,5000)",
                (OTHER, entry_id, accounts[0], OTHER, entry_id, accounts[1]),
            )
            cursor.execute(
                "INSERT INTO amoeba.tax_transactions (business_id, tax_period_id, source_type, "
                "source_id, journal_entry_id, direction, taxable_amount, tax_amount, "
                "recoverable_amount, currency, transaction_date) "
                "VALUES (%s,%s,'invoice',%s,%s,'output',5000,1000,0,'USD','2026-03-11')",
                (OTHER, OTHER_PERIOD, uuid4(), entry_id),
            )


def _add_blockers(connection) -> None:
    """A draft bill, a draft invoice, and a held review item — all in March."""
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.vendor_bills (business_id, vendor_id, bill_number, status, "
                "bill_date, due_date, currency, subtotal, total, amount_due) VALUES "
                "(%s,%s,'BILL-DRAFT','draft','2026-03-18','2026-04-18','USD',120.10,120.10,120.10), "
                "(%s,%s,'BILL-APRIL','draft','2026-04-02','2026-05-02','USD',50,50,50)",
                (BUSINESS, VENDOR) * 2,
            )
            cursor.execute(
                "INSERT INTO amoeba.invoices (business_id, invoice_number, customer_id, status, "
                "issue_date, due_date, currency, total, amount_due) VALUES "
                "(%s,'INV-DRAFT',%s,'draft','2026-03-25','2026-04-25','USD',300.50,300.50)",
                (BUSINESS, CUSTOMER),
            )
            cursor.execute(
                "INSERT INTO amoeba.accounting_review_items (business_id, source_type, source_id, "
                "reason_code, detail) VALUES (%s,'vendor_bill',%s,'no_tax_code','No tax code on line 1.')",
                (BUSINESS, uuid4()),
            )


@pytest.fixture()
def seeded(clean_database):
    _seed(clean_database)
    return clean_database


@pytest.fixture()
def client(seeded) -> Iterator[TestClient]:
    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    app = create_app(
        Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused")
    )
    app.state.test_database = seeded
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _prep(client: TestClient, business_id: UUID = BUSINESS, **params) -> dict:
    response = client.get(f"/v1/businesses/{business_id}/tax-prep", params=params)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _lines(client: TestClient, **params) -> dict:
    response = client.get(f"/v1/businesses/{BUSINESS}/tax-prep/transactions", params=params)
    assert response.status_code == 200, response.text
    return response.json()["data"]


# ── The default period ───────────────────────────────────────────────────────


def test_the_default_period_is_the_most_recent_one_that_has_ended(client) -> None:
    data = _prep(client)

    assert data["period"]["period_code"] == "2026-03"
    assert data["period_selected_by"] == "latest_ended"


def test_a_named_period_is_used_instead(client) -> None:
    data = _prep(client, period_id=str(FEBRUARY))

    assert data["period"]["period_code"] == "2026-02"
    assert data["period_selected_by"] == "requested"
    assert data["output_tax"] == {"USD": "50.000000"}


def test_a_period_that_does_not_exist_is_not_found(client) -> None:
    response = client.get(
        f"/v1/businesses/{BUSINESS}/tax-prep", params={"period_id": str(uuid4())}
    )

    assert response.status_code == 404


def test_another_businesss_period_cannot_be_named(client) -> None:
    """The period id is real — it just does not belong to this business."""
    response = client.get(
        f"/v1/businesses/{BUSINESS}/tax-prep", params={"period_id": str(OTHER_PERIOD)}
    )

    assert response.status_code == 404


@pytest.mark.anyio
async def test_with_nothing_ended_the_newest_period_is_shown(seeded) -> None:
    """A business whose only period is still running is not an error state."""
    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            period, selected_by = await tax_prep.resolve_period(
                session, business_id=BUSINESS, period_id=None, today=date(2026, 1, 15)
            )
            assert selected_by == "latest"
            assert period is not None and period["period_code"] == "2099-01"
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_business_with_no_periods_is_not_an_error(seeded) -> None:
    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("DELETE FROM amoeba.tax_transactions WHERE business_id = :b"),
                {"b": BUSINESS},
            )
            await session.execute(
                text("DELETE FROM amoeba.tax_periods WHERE business_id = :b"), {"b": BUSINESS}
            )
            period, selected_by = await tax_prep.resolve_period(
                session, business_id=BUSINESS, period_id=None
            )
            assert (period, selected_by) == (None, "none")
    finally:
        await engine.dispose()


# ── The figures ──────────────────────────────────────────────────────────────


def test_totals_come_from_posted_records_only(client) -> None:
    """The draft entry's 199.80 and the untraced 7.00 are both excluded."""
    data = _prep(client)

    assert data["output_tax"]["USD"] == "200.000000"
    assert data["input_tax"]["USD"] == "180.000000"
    assert data["recoverable_input_tax"]["USD"] == "140.000000"
    assert data["excluded_transactions"] == {"unposted": 1, "untraced": 1}


def test_net_due_subtracts_only_the_recoverable_share_of_input_tax(client) -> None:
    """200 collected, 140 reclaimable; the 40 that is not reclaimable is a cost."""
    data = _prep(client)

    assert Decimal(data["net_due"]["USD"]) == Decimal("60")


def test_currencies_are_kept_apart(client) -> None:
    data = _prep(client)

    assert data["currencies"] == ["EUR", "USD"]
    assert data["output_tax"]["EUR"] == "40.000000"
    assert data["net_due"]["EUR"] == "40.000000"
    # Nothing anywhere adds the two together.
    assert "EURUSD" not in data["output_tax"]


def test_a_period_with_no_posted_tax_reports_no_currencies(client) -> None:
    data = _prep(client, period_id=str(FUTURE))

    assert data["currencies"] == []
    assert data["output_tax"] == {}
    assert data["transaction_count"] == 0


def test_by_tax_code_splits_by_code_direction_and_currency(client) -> None:
    rows = _prep(client)["by_tax_code"]

    assert [(r["tax_code"], r["direction"], r["currency"]) for r in rows] == [
        ("VAT-IN", "input", "USD"),
        ("VAT-IN-H", "input", "USD"),
        ("VAT-OUT", "output", "EUR"),
        ("VAT-OUT", "output", "USD"),
    ]
    by_key = {(r["tax_code"], r["currency"]): r for r in rows}
    half = by_key[("VAT-IN-H", "USD")]
    assert (half["taxable"], half["tax"], half["recoverable"]) == (
        "400.000000",
        "80.000000",
        "40.000000",
    )
    assert half["document_count"] == 1
    assert half["rate"] == "0.20"
    # The draft invoice's tax used VAT-OUT too, and is not counted here.
    assert by_key[("VAT-OUT", "USD")]["tax"] == "200.000000"
    assert by_key[("VAT-OUT", "USD")]["document_count"] == 1


def test_a_rate_that_was_never_recorded_is_reported_as_unknown(client, seeded) -> None:
    """An invoice's tax transaction records no rate. Inventing one from
    `tax_rates` could restate a posted period, so the row says nothing."""
    with seeded.cursor() as cursor:
        cursor.execute(
            "UPDATE amoeba.tax_transactions SET reporting_metadata = '{}'::jsonb "
            "WHERE business_id = %s AND tax_code_id = %s AND currency = 'USD'",
            (BUSINESS, CODE_OUT),
        )
    seeded.commit()

    rows = {r["tax_code"] + r["currency"]: r for r in _prep(client)["by_tax_code"]}
    assert rows["VAT-OUTUSD"]["rate"] is None
    assert rows["VAT-INUSD"]["rate"] == "0.20"


def test_one_business_never_sees_anothers_tax(client, seeded) -> None:
    _seed_other_tenant_tax(seeded)

    data = _prep(client)
    assert data["output_tax"]["USD"] == "200.000000"
    assert Decimal(data["output_tax"]["USD"]) != Decimal("1200")


def test_a_business_the_caller_does_not_belong_to_is_not_found(client) -> None:
    response = client.get(f"/v1/businesses/{OTHER}/tax-prep")

    assert response.status_code == 404


# ── Readiness ────────────────────────────────────────────────────────────────


def test_readiness_is_clear_when_nothing_is_held(client) -> None:
    readiness = _prep(client)["readiness"]

    assert readiness == {
        "held_review_items": 0,
        "unposted_bills": 0,
        "unposted_invoices": 0,
        "unreconciled_bank_accounts": 0,
        "clear": True,
        "complete": True,
        "held_by_reason": {},
        "held_items": [],
        "bank_accounts": [],
        "bank_accounts_without_data": [],
        "draft_bills": [],
        "draft_invoices": [],
        # March has posted entries, so a scheduler that never ran is listed
        # but does not hold it.
        "intake_not_running": False,
        "intake_health": readiness["intake_health"],
    }
    assert readiness["intake_health"]["period_looks_empty"] is False
    assert {p["key"] for p in readiness["intake_health"]["problems"]} == {"job_never_run"}


def test_readiness_counts_what_is_blocking_and_says_which(client, seeded) -> None:
    _add_blockers(seeded)

    readiness = _prep(client)["readiness"]

    assert readiness["clear"] is False
    assert readiness["held_review_items"] == 1
    # BILL-APRIL is dated outside the period and is not this period's problem.
    assert readiness["unposted_bills"] == 1
    assert readiness["unposted_invoices"] == 1
    assert readiness["unreconciled_bank_accounts"] == 0
    assert readiness["held_by_reason"] == {"no_tax_code": 1}
    assert [b["bill_number"] for b in readiness["draft_bills"]] == ["BILL-DRAFT"]
    assert [i["invoice_number"] for i in readiness["draft_invoices"]] == ["INV-DRAFT"]


def test_readiness_flags_a_bank_account_not_reconciled_through_period_end(
    client, seeded
) -> None:
    with seeded.cursor() as cursor:
        bank_id = uuid4()
        cursor.execute(
            "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, currency, "
            "ledger_account_id) VALUES (%s,%s,'Checking','USD',%s)",
            (bank_id, BUSINESS, CASH),
        )
        cursor.execute(
            "INSERT INTO amoeba.bank_transactions (business_id, bank_account_id, "
            "transaction_date, amount, currency) VALUES (%s,%s,'2026-03-05',10,'USD')",
            (BUSINESS, bank_id),
        )
    seeded.commit()

    readiness = _prep(client)["readiness"]

    assert readiness["unreconciled_bank_accounts"] == 1
    assert readiness["clear"] is False
    assert readiness["bank_accounts"][0]["account_name"] == "Checking"


def _intake_ran(connection) -> None:
    with connection.cursor() as cursor:
        for job in scheduled_jobs.SCHEDULED_JOBS:
            cursor.execute(
                "INSERT INTO amoeba.scheduled_job_runs (job_key, business_id, started_at, "
                "finished_at, ok) VALUES (%s, NULL, now() - interval '2 minutes', "
                "now() - interval '1 minute', true)",
                (job.key,),
            )
    connection.commit()


def test_an_empty_period_with_intake_that_never_ran_is_not_ready(client) -> None:
    # 2099-01 has nothing in it, and no scheduled job has ever run: the same
    # empty month the close checklist holds, so the two screens agree.
    readiness = _prep(client, period_id=str(FUTURE))["readiness"]

    assert readiness["intake_not_running"] is True
    assert readiness["clear"] is False
    intake = readiness["intake_health"]
    assert intake["posted_entries_in_period"] == 0
    assert intake["holds_close"] is True
    assert "intake" in intake["warning"].lower()


def test_an_empty_period_with_healthy_intake_is_ready(client, seeded) -> None:
    _intake_ran(seeded)

    readiness = _prep(client, period_id=str(FUTURE))["readiness"]

    assert readiness["intake_not_running"] is False
    assert readiness["intake_health"]["problems"] == []
    assert readiness["clear"] is True


def test_an_empty_period_with_an_intake_job_switched_off_is_not_ready(client, seeded) -> None:
    _intake_ran(seeded)
    with seeded.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.scheduled_job_settings (job_key, enabled) "
            "VALUES ('agent_tasks_run', false)"
        )
    seeded.commit()

    readiness = _prep(client, period_id=str(FUTURE))["readiness"]

    assert readiness["intake_not_running"] is True
    assert [p["key"] for p in readiness["intake_health"]["problems"]] == ["job_paused"]


def test_a_bank_account_with_no_data_is_named_not_dropped(client, seeded) -> None:
    with seeded.cursor() as cursor:
        ledger_id = uuid4()
        cursor.execute(
            "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, name, "
            "account_type, normal_balance) VALUES (%s,%s,'1010','Savings','asset_cash','debit')",
            (ledger_id, BUSINESS),
        )
        cursor.execute(
            "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, currency, "
            "ledger_account_id) VALUES (%s,%s,'Savings','USD',%s)",
            (uuid4(), BUSINESS, ledger_id),
        )
    seeded.commit()

    readiness = _prep(client)["readiness"]

    assert readiness["unreconciled_bank_accounts"] == 0
    assert [a["account_name"] for a in readiness["bank_accounts_without_data"]] == ["Savings"]
    # March has entries but Savings has nothing at all, and nothing has ever
    # run to bring its statement in: held, as the close would hold it.
    assert readiness["intake_not_running"] is True
    assert readiness["clear"] is False


# ── The lines behind the totals ──────────────────────────────────────────────


def test_transactions_come_back_newest_first_with_their_document(client) -> None:
    data = _lines(client)

    assert [t["transaction_date"] for t in data["transactions"]] == [
        "2026-03-20",
        "2026-03-15",
        "2026-03-12",
        "2026-03-10",
    ]
    by_number = {t["source_number"]: t for t in data["transactions"]}
    assert by_number["BILL-2"]["source_type"] == "vendor_bill"
    assert by_number["BILL-2"]["tax_code"] == "VAT-IN-H"
    assert by_number["BILL-2"]["recoverable_amount"] == "40.000000"
    assert by_number["INV-1"]["source_type"] == "invoice"
    assert by_number["INV-1"]["journal_entry_id"] is not None
    assert by_number["INV-1"]["entry_number"].startswith("JE-")
    assert data["next_cursor"] is None


def test_the_draft_and_the_untraced_line_are_not_listed_either(client) -> None:
    dates = [t["transaction_date"] for t in _lines(client)["transactions"]]

    assert "2026-03-25" not in dates
    assert "2026-03-28" not in dates


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"direction": "output"}, ["2026-03-20", "2026-03-10"]),
        ({"direction": "input"}, ["2026-03-15", "2026-03-12"]),
        ({"direction": "neutral"}, []),
        ({"tax_code_id": str(CODE_IN_HALF)}, ["2026-03-15"]),
    ],
)
def test_transaction_filters(client, params: dict, expected: list[str]) -> None:
    data = _lines(client, **params)

    assert [t["transaction_date"] for t in data["transactions"]] == expected


def test_an_unknown_direction_is_refused_rather_than_ignored(client) -> None:
    response = client.get(
        f"/v1/businesses/{BUSINESS}/tax-prep/transactions", params={"direction": "sideways"}
    )

    assert response.status_code == 422


def test_paging_is_keyset_and_covers_every_line_exactly_once(client) -> None:
    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = _lines(client, limit=2, **({"before": cursor} if cursor else {}))
        seen.extend(t["id"] for t in page["transactions"])
        pages += 1
        cursor = page["next_cursor"]
        if not cursor:
            break

    assert pages == 2
    assert len(seen) == len(set(seen)) == 4


def test_a_limit_over_the_cap_is_refused(client) -> None:
    response = client.get(
        f"/v1/businesses/{BUSINESS}/tax-prep/transactions",
        params={"limit": tax_prep.MAX_PAGE_SIZE + 1},
    )

    assert response.status_code == 422


def test_a_malformed_cursor_is_a_422_on_the_route(client) -> None:
    response = client.get(
        f"/v1/businesses/{BUSINESS}/tax-prep/transactions", params={"before": "page-two"}
    )

    assert response.status_code == 422


# ── Export ───────────────────────────────────────────────────────────────────


def test_the_export_is_one_row_per_transaction_plus_totals(client) -> None:
    response = client.get(f"/v1/businesses/{BUSINESS}/tax-prep/export.csv")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "tax-prep-2026-03.csv" in response.headers["content-disposition"]
    assert response.headers["x-amoeba-export-truncated"] == "false"
    assert response.headers["x-amoeba-export-rows"] == "4"
    assert response.headers["x-amoeba-export-row-limit"] == str(tax_prep.EXPORT_ROW_LIMIT)

    rows = list(csv.DictReader(io.StringIO(response.text)))
    data_rows = [row for row in rows if not row["transaction_date"].startswith("#")]
    assert len(data_rows) == 4
    assert {row["source_number"] for row in data_rows} >= {"INV-1", "BILL-1", "BILL-2"}
    assert "# Totals 2026-03 USD: output tax 200.000000" in response.text
    assert "net due 60.000000" in response.text
    assert "# Not included: 1 transaction(s) whose journal entry is not posted" in response.text


def test_the_export_escapes_a_bill_number_a_vendor_chose(client, seeded) -> None:
    with seeded.cursor() as cursor:
        cursor.execute(
            "UPDATE amoeba.vendor_bills SET bill_number = %s WHERE business_id = %s AND id = %s",
            ("=HYPERLINK(\"http://evil\")", BUSINESS, BILL_ONE),
        )
    seeded.commit()

    response = client.get(f"/v1/businesses/{BUSINESS}/tax-prep/export.csv")

    rows = list(csv.DictReader(io.StringIO(response.text)))
    # The trailing totals lines are a single cell, so they carry no number.
    numbers = [row["source_number"] for row in rows if row["source_number"]]
    assert "'=HYPERLINK(\"http://evil\")" in numbers
    assert not any(number.startswith("=") for number in numbers)


def test_the_export_is_scoped_to_the_named_period(client) -> None:
    response = client.get(
        f"/v1/businesses/{BUSINESS}/tax-prep/export.csv", params={"period_id": str(FEBRUARY)}
    )

    assert response.headers["x-amoeba-export-rows"] == "1"
    assert "tax-prep-2026-02.csv" in response.headers["content-disposition"]


def test_the_export_is_refused_for_a_business_the_caller_is_not_in(client) -> None:
    response = client.get(f"/v1/businesses/{OTHER}/tax-prep/export.csv")

    assert response.status_code == 404


def test_the_export_caps_its_rows(client, seeded, monkeypatch) -> None:
    """The cap is the audit export's, and a capped file says so."""
    monkeypatch.setattr(tax_prep, "EXPORT_ROW_LIMIT", 2)

    response = client.get(f"/v1/businesses/{BUSINESS}/tax-prep/export.csv")

    assert response.headers["x-amoeba-export-rows"] == "2"
    assert response.headers["x-amoeba-export-truncated"] == "true"
    assert "Truncated" in response.text
    # The totals are the period's, not the printed rows'.
    assert "# Totals 2026-03 USD: output tax 200.000000" in response.text


# ── Under the role a real request runs as ────────────────────────────────────


@pytest.mark.anyio
async def test_the_figures_read_under_the_request_role_and_rls_scopes_them(seeded) -> None:
    """Every route test above connects as the table owner. This asserts the
    service reads, joins included, as `amoeba_app`, and that row-level security
    — not just the WHERE clause — keeps the other tenant out."""
    _seed_other_tenant_tax(seeded)
    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("SELECT set_config('app.business_id', :b, true)"), {"b": str(BUSINESS)}
            )
            await session.execute(text("SET LOCAL ROLE amoeba_app"))
            # `SET LOCAL` outside a transaction is a silent no-op; make sure it took.
            assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"

            period, _selected = await tax_prep.resolve_period(
                session, business_id=BUSINESS, period_id=MARCH
            )
            assert period is not None
            figures = await tax_prep.summary(
                session, business_id=BUSINESS, period=period
            )
            assert figures["output_tax"] == {"EUR": "40.000000", "USD": "200.000000"}
            assert len(figures["by_tax_code"]) == 4

            # The other tenant's period is invisible under this context, even
            # though the query names it by id.
            with pytest.raises(ApplicationError):
                await tax_prep.resolve_period(
                    session, business_id=OTHER, period_id=OTHER_PERIOD
                )
    finally:
        await engine.dispose()
