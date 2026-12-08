"""Bank accounts, and getting a statement into one.

Phase 1 of reconciliation. Two jobs: let a bank account exist through the
product at all, and let statement lines arrive without double-counting.

Both are shaped by what the imported Odoo data turned out to contain. Two bank
accounts pointed at two ledger accounts for the same real-world account, and
the resulting duplicate postings took a reversal of seventeen journal entries
to undo — so creating that situation is refused here rather than discovered
later.
"""

from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.main import create_app


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")

CHECKING_LEDGER = UUID("60000000-0000-0000-0000-000000000001")
SAVINGS_LEDGER = UUID("60000000-0000-0000-0000-000000000002")
REVENUE_LEDGER = UUID("60000000-0000-0000-0000-000000000003")

PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="operator@uat.test",
    display_name="UAT Operator",
)


def _async_database_url(connection):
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
                """
                INSERT INTO amoeba.user_profiles (
                    id, auth_user_id, display_name, primary_email, status
                ) VALUES (%s, %s, 'UAT Operator', 'operator@uat.test', 'active')
                """,
                (PROFILE_ID, AUTH_USER_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status, base_currency
                ) VALUES (%s, 'Amoeba UAT', 'Amoeba UAT', 'amoeba-uat', 'active', 'USD')
                """,
                (UAT_ID,),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.business_settings (business_id, namespace, settings)
                VALUES (%s, 'environment', '{"kind":"uat"}'::jsonb)
                """,
                (UAT_ID,),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.permissions (
                    permission_key, module_key, description, risk_level
                ) VALUES ('accounting.write', 'accounting', 'Manage accounting', 'high')
                """
            )
            membership_id, role_id = uuid4(), uuid4()
            cursor.execute(
                """
                INSERT INTO amoeba.business_memberships (
                    id, business_id, user_id, status, joined_at
                ) VALUES (%s, %s, %s, 'active', now())
                """,
                (membership_id, UAT_ID, PROFILE_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.business_roles (
                    id, business_id, role_key, name, risk_ceiling
                ) VALUES (%s, %s, 'uat_operator', 'UAT Operator', 'high')
                """,
                (role_id, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id)
                VALUES (%s, %s, %s)
                """,
                (UAT_ID, membership_id, role_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id)
                SELECT %s, %s, id FROM amoeba.permissions
                """,
                (UAT_ID, role_id),
            )
            for account_id, code, name, account_type, normal in (
                (CHECKING_LEDGER, "1100", "Checking", "asset_cash", "debit"),
                (SAVINGS_LEDGER, "1150", "Savings", "asset_cash", "debit"),
                (REVENUE_LEDGER, "4000", "Revenue", "income", "credit"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.ledger_accounts (
                        id, business_id, account_code, name, account_type, normal_balance
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (account_id, UAT_ID, code, name, account_type, normal),
                )


@pytest.fixture()
def client(clean_database) -> Iterator[TestClient]:
    _seed(clean_database)
    engine = create_async_engine(_async_database_url(clean_database), poolclass=NullPool)
    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        uat_business_id=UAT_ID,
    )
    app = create_app(settings)
    app.state.test_database = clean_database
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


def _create_account(client: TestClient, **overrides) -> dict:
    payload = {
        "account_name": "Checking",
        "currency": "USD",
        "ledger_account_id": str(CHECKING_LEDGER),
    }
    payload.update(overrides)
    return client.post(f"/v1/businesses/{UAT_ID}/accounting/bank-accounts", json=payload)


def _import(client: TestClient, account_id: str, rows: list[dict], force: bool = False) -> dict:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account_id}/statement-import",
        json={"rows": rows, "force": force},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


ROW_ONE = {"transaction_date": "2026-03-01", "amount": "1200.00", "description": "Client payment"}
ROW_TWO = {"transaction_date": "2026-03-04", "amount": "-89.50", "description": "AWS"}


# ---------------------------------------------------------------------------
# Bank accounts
# ---------------------------------------------------------------------------


def test_a_bank_account_can_be_created(client) -> None:
    response = _create_account(client)
    assert response.status_code == 201, response.text
    account = response.json()["data"]
    assert account["account_name"] == "Checking"
    assert account["ledger_account_code"] == "1100"


def test_two_bank_accounts_cannot_share_a_ledger_account(client) -> None:
    """This is the mistake that took seventeen reversals to undo.

    Two bank accounts pointing at one ledger account cannot both reconcile
    against it — whichever is checked second sees the other's postings as an
    unexplained difference.
    """
    assert _create_account(client).status_code == 201
    second = _create_account(client, account_name="Checking (old)")

    assert second.status_code == 409, second.text
    assert second.json()["type"].endswith("/ledger-account-already-mapped")


def test_the_conflict_names_the_account_already_using_it(client) -> None:
    _create_account(client)
    detail = _create_account(client, account_name="Another").json()["detail"]
    assert "Checking" in detail


def test_a_bank_account_must_point_at_a_cash_account(client) -> None:
    """Reconciling a revenue account against a bank statement is meaningless."""
    response = _create_account(client, ledger_account_id=str(REVENUE_LEDGER))
    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("/ledger-account-not-cash")


def test_a_bank_account_must_point_at_an_account_in_this_business(client) -> None:
    response = _create_account(client, ledger_account_id=str(uuid4()))
    assert response.status_code == 404, response.text


def test_an_archived_bank_account_frees_its_ledger_account(client) -> None:
    """Otherwise a mis-mapped account is a permanent block on fixing it."""
    account = _create_account(client).json()["data"]
    archived = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account['id']}/archive", json={}
    )
    assert archived.status_code == 200, archived.text

    assert _create_account(client, account_name="Checking (new)").status_code == 201


def test_bank_accounts_are_listed(client) -> None:
    _create_account(client)
    _create_account(client, account_name="Savings", ledger_account_id=str(SAVINGS_LEDGER))
    response = client.get(f"/v1/businesses/{UAT_ID}/accounting/bank-accounts")
    assert response.status_code == 200, response.text
    assert {a["account_name"] for a in response.json()["data"]} == {"Checking", "Savings"}


# ---------------------------------------------------------------------------
# Statement import
# ---------------------------------------------------------------------------


def test_rows_are_imported(client) -> None:
    account = _create_account(client).json()["data"]
    result = _import(client, account["id"], [ROW_ONE, ROW_TWO])
    assert result["imported"] == 2
    assert result["duplicates"] == []


def test_an_imported_row_keeps_its_sign(client, clean_database) -> None:
    """A payment out is negative. Losing the sign silently inverts the books."""
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [ROW_ONE, ROW_TWO])

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT amount FROM amoeba.bank_transactions ORDER BY transaction_date"
        )
        amounts = [row[0] for row in cursor.fetchall()]
    assert amounts == [Decimal("1200.000000"), Decimal("-89.500000")]


def test_reimporting_the_same_rows_imports_nothing(client) -> None:
    """Overlapping statement ranges are normal; double-counting is not."""
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [ROW_ONE, ROW_TWO])
    again = _import(client, account["id"], [ROW_ONE, ROW_TWO])

    assert again["imported"] == 0
    assert len(again["duplicates"]) == 2


def test_an_overlapping_range_imports_only_what_is_new(client) -> None:
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [ROW_ONE])
    result = _import(client, account["id"], [ROW_ONE, ROW_TWO])

    assert result["imported"] == 1
    assert len(result["duplicates"]) == 1


def test_a_duplicate_is_reported_rather_than_silently_dropped(client) -> None:
    """A genuinely repeated payment is not a duplicate, and only a person can
    tell the difference — so the rows are named, not just counted."""
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [ROW_ONE])
    duplicate = _import(client, account["id"], [ROW_ONE])["duplicates"][0]

    assert duplicate["description"] == "Client payment"
    assert duplicate["transaction_date"] == "2026-03-01"


def test_a_real_repeat_can_be_forced_through(client) -> None:
    """Paying the same vendor the same amount twice in a day is legitimate."""
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [ROW_ONE])
    forced = _import(client, account["id"], [ROW_ONE], force=True)

    assert forced["imported"] == 1
    assert forced["duplicates"] == []


def test_the_bank_s_own_id_is_trusted_over_the_content_hash(client) -> None:
    """Two identical-looking rows with distinct bank ids are distinct rows."""
    account = _create_account(client).json()["data"]
    rows = [
        {**ROW_ONE, "external_id": "bank-aaa"},
        {**ROW_ONE, "external_id": "bank-bbb"},
    ]
    result = _import(client, account["id"], rows)
    assert result["imported"] == 2


def test_the_same_bank_id_twice_is_one_row(client) -> None:
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [{**ROW_ONE, "external_id": "bank-aaa"}])
    again = _import(client, account["id"], [{**ROW_TWO, "external_id": "bank-aaa"}])

    assert again["imported"] == 0, "the bank says this is the same transaction"


def test_importing_into_another_business_account_is_not_found(client) -> None:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{uuid4()}/statement-import",
        json={"rows": [ROW_ONE], "force": False},
    )
    assert response.status_code == 404, response.text


def test_an_empty_import_is_not_an_error(client) -> None:
    account = _create_account(client).json()["data"]
    result = _import(client, account["id"], [])
    assert result["imported"] == 0


def test_imported_rows_are_visible_on_the_account(client) -> None:
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [ROW_ONE, ROW_TWO])

    response = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account['id']}/transactions"
    )
    assert response.status_code == 200, response.text
    rows = response.json()["data"]
    assert [row["description"] for row in rows] == ["Client payment", "AWS"]
    # These routes use `response_model_exclude_none`, so an unmatched row omits
    # `journal_entry_id` entirely rather than sending null.
    assert all(row.get("journal_entry_id") is None for row in rows), "nothing is matched yet"


# ---------------------------------------------------------------------------
# An archived account is not a missing one
# ---------------------------------------------------------------------------


def test_importing_into_an_archived_account_says_it_is_archived(client) -> None:
    """"Not found" sends someone hunting for an account that is right there.

    The remedy is different too: a missing account needs creating, an archived
    one needs a decision about whether archiving it was right.
    """
    account = _create_account(client).json()["data"]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account['id']}/archive", json={}
    )

    response = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account['id']}/statement-import",
        json={"rows": [ROW_ONE], "force": False},
    )
    assert response.status_code == 409, response.text
    assert response.json()["type"].endswith("/bank-account-archived")


def test_an_account_that_never_existed_is_still_not_found(client) -> None:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{uuid4()}/statement-import",
        json={"rows": [ROW_ONE], "force": False},
    )
    assert response.status_code == 404, response.text
    assert response.json()["type"].endswith("/bank-account-not-found")


def test_the_archived_message_names_the_account(client) -> None:
    account = _create_account(client, account_name="Old Checking").json()["data"]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account['id']}/archive", json={}
    )
    detail = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account['id']}/transactions"
    ).json()["detail"]
    assert "Old Checking" in detail


# ── Reading a statement PDF ───────────────────────────────────────────────────
#
# The extraction itself is covered in `test_statement_pdf.py`, which does not
# need a database. What matters here is that the route guards the account the
# same way import does, and fails honestly when it cannot run at all.

MINIMAL_PDF = b"%PDF-1.4\n%%EOF\n"


def _extract(client, account_id, *, data: bytes = MINIMAL_PDF, name: str = "statement.pdf"):
    return client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account_id}/statement-extract",
        files={"file": (name, data, "application/pdf")},
    )


def test_reading_a_pdf_without_a_key_says_so_and_points_at_csv(client) -> None:
    """No API key is a configuration gap, not a broken statement.

    Saying "that statement could not be read" would send someone back to the
    bank for a different export that would fail in exactly the same way.
    """
    account = _create_account(client).json()["data"]

    response = _extract(client, account["id"])

    assert response.status_code == 503, response.text
    assert response.json()["type"].endswith("/pdf-reading-not-configured")
    assert "CSV import still works" in response.json()["detail"]


def test_reading_into_an_archived_account_says_it_is_archived(client) -> None:
    """The account is checked before anything is spent reading the file."""
    account = _create_account(client).json()["data"]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{account['id']}/archive", json={}
    )

    response = _extract(client, account["id"])

    assert response.status_code == 409, response.text
    assert response.json()["type"].endswith("/bank-account-archived")


def test_reading_into_an_account_that_does_not_exist_is_not_found(client) -> None:
    response = _extract(client, uuid4())

    assert response.status_code == 404, response.text
    assert response.json()["type"].endswith("/bank-account-not-found")


# ── The same transaction arriving from a second source ────────────────────────
#
# The exact fingerprint hashes the description, so it only ever catches a
# re-import of the same export. A PDF of a month already imported from CSV words
# every line differently, every hash misses, and the account silently doubles.


def test_the_same_transaction_worded_differently_is_held_back(client) -> None:
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [
        {"transaction_date": "2026-03-02", "amount": "-320.00", "description": "ACME SUPPLIES"},
    ])

    body = _import(client, account["id"], [
        {
            "transaction_date": "2026-03-02",
            "amount": "-320.00",
            "description": "ACME SUPPLIES, INC - INVOICE 4471",
        },
    ])

    assert body["imported"] == 0
    assert len(body["possible_duplicates"]) == 1
    assert body["possible_duplicates"][0]["existing_descriptions"] == ["ACME SUPPLIES"]


def test_the_warning_shows_what_it_would_be_duplicating(client) -> None:
    """A warning a person cannot check is a warning they learn to click past."""
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [
        {"transaction_date": "2026-03-18", "amount": "-12.00", "description": "Monthly bank fee"},
    ])

    body = _import(client, account["id"], [
        {
            "transaction_date": "2026-03-18",
            "amount": "-12.00",
            "description": "MONTHLY MAINTENANCE FEE",
        },
    ])

    held = body["possible_duplicates"][0]
    assert held["description"] == "MONTHLY MAINTENANCE FEE"
    assert "Monthly bank fee" in held["existing_descriptions"]


def test_a_genuinely_separate_payment_can_still_be_imported(client) -> None:
    """Two identical amounts on one day are real. This warns; it does not refuse."""
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [
        {"transaction_date": "2026-03-18", "amount": "-12.00", "description": "Fee"},
    ])
    row = {"transaction_date": "2026-03-18", "amount": "-12.00", "description": "Second fee"}
    assert _import(client, account["id"], [row])["imported"] == 0

    forced = _import(client, account["id"], [row], force=True)

    assert forced["imported"] == 1


def test_a_file_is_not_flagged_against_its_own_rows(client) -> None:
    """Two genuine same-day, same-amount rows in one file must both import.

    Checking against rows written earlier in the same loop would flag the second
    one against the first, and the file would import half of itself.
    """
    account = _create_account(client).json()["data"]

    body = _import(client, account["id"], [
        {"transaction_date": "2026-03-18", "amount": "-12.00", "description": "Fee one"},
        {"transaction_date": "2026-03-18", "amount": "-12.00", "description": "Fee two"},
    ])

    assert body["imported"] == 2
    assert body["possible_duplicates"] == []


def test_a_different_amount_on_the_same_day_is_not_a_duplicate(client) -> None:
    account = _create_account(client).json()["data"]
    _import(client, account["id"], [
        {"transaction_date": "2026-03-18", "amount": "-12.00", "description": "Fee"},
    ])

    body = _import(client, account["id"], [
        {"transaction_date": "2026-03-18", "amount": "-15.00", "description": "Other fee"},
    ])

    assert body["imported"] == 1
    assert body["possible_duplicates"] == []


def test_an_exact_repeat_is_still_reported_as_an_exact_duplicate(client) -> None:
    """The weaker check must not swallow the precise one it sits behind."""
    account = _create_account(client).json()["data"]
    row = {"transaction_date": "2026-03-18", "amount": "-12.00", "description": "Fee"}
    _import(client, account["id"], [row])

    body = _import(client, account["id"], [row])

    assert len(body["duplicates"]) == 1
    assert body["possible_duplicates"] == []
