"""Ledger-integrity contracts for the vendor bill lifecycle.

Three defects motivated this file:

* `reset_to_draft` issued `UPDATE amoeba.journal_entries SET status = 'cancelled'`
  against a *posted* entry. That contradicts the append-only ledger, and the
  `posted_journal_entries_immutable` trigger rejects it outright, so the
  transition could not succeed at all. It must post a reversal instead, sharing
  that logic with `void_bill`.
* `void_bill` set `archived_at = now()`, and every read path filters
  `archived_at IS NULL`. A voided bill 404'd on detail and vanished from the
  list — the opposite of what void means in an audit context.
* The AP journal entry balanced only because `tax_total` was hard-coded to
  zero. Nothing asserted the balance before insert.

Tests are in two groups. The first needs nothing but the source tree and always
runs. The second needs the local Postgres harness via `clean_database`, which
skips with a reason when the harness cannot be built.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import date
from decimal import Decimal
import inspect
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
from amoeba_api.core.errors import ApplicationError
from amoeba_api.main import create_app
from amoeba_api.schemas.vendor_bills import VendorBillReversal, VendorBillTransition
from amoeba_api.services import vendor_bills as service
from amoeba_api.services.accounting_types import LedgerAccountType, normal_balance_for


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
OTHER_BUSINESS_ID = UUID("20000000-0000-0000-0000-000000000002")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")
VENDOR_ID = UUID("30000000-0000-0000-0000-000000000001")

AP_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000001")
EXPENSE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000002")
CASH_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000003")
PURCHASE_JOURNAL_ID = UUID("70000000-0000-0000-0000-000000000001")

PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="operator@uat.test",
    display_name="UAT Operator",
)


# ---------------------------------------------------------------------------
# Group 1 — structural guarantees. No database required.
# ---------------------------------------------------------------------------


def test_no_code_path_updates_a_posted_journal_entry() -> None:
    """The core invariant: a posted entry is never edited, only reversed."""
    source = inspect.getsource(service)
    normalised = " ".join(source.split()).lower()
    assert "update amoeba.journal_entries" not in normalised, (
        "vendor_bills must never UPDATE a journal entry; post a reversal instead"
    )


def test_reset_to_draft_and_void_share_one_reversal_helper() -> None:
    """`void_bill` reversed correctly and `reset_to_draft` did not. Both paths
    must now call the same helper so they cannot drift again."""
    for handler in (service.reset_to_draft, service.void_bill):
        assert "_post_reversing_entry" in inspect.getsource(handler)


def test_void_does_not_archive_the_bill() -> None:
    source = inspect.getsource(service.void_bill)
    assert "archived_at = now()" not in source
    assert "status = 'void'" in source


def test_void_builds_its_response_with_the_shared_detail_reader() -> None:
    """The duplicate re-fetch existed only to work around the archive filter."""
    source = inspect.getsource(service.void_bill)
    assert "_build_detail" in source
    assert "VendorBillDetail(" not in source


def test_reversal_is_never_dated_to_the_bill_date() -> None:
    source = inspect.getsource(service._post_reversing_entry)
    assert "reversal_date or date.today()" in source
    assert 'bill.get("bill_date")' not in source
    assert 'bill["bill_date"]' not in source


def test_expense_account_lookup_has_no_dead_fallback() -> None:
    """The old fallback queried a strict subset of the first query and could
    never return a row the first one missed."""
    source = inspect.getsource(service._get_expense_account)
    assert source.count("SELECT id FROM amoeba.ledger_accounts") == 1


def test_every_journal_entry_writer_asserts_balance_first() -> None:
    for writer in (service.post_bill, service._post_reversing_entry, service.record_bill_payment):
        assert "_assert_balanced" in inspect.getsource(writer)


def test_assert_balanced_rejects_an_unbalanced_entry() -> None:
    lines = [
        {"debit": Decimal("100"), "credit": Decimal("0")},
        {"debit": Decimal("0"), "credit": Decimal("90")},
    ]
    with pytest.raises(ApplicationError) as raised:
        service._assert_balanced(lines, context="Posting vendor bill BILL-1")

    assert raised.value.problem_type == "unbalanced-journal-entry"
    assert raised.value.status_code == 500


def test_assert_balanced_accepts_a_balanced_entry() -> None:
    lines = [
        {"debit": Decimal("100.00"), "credit": Decimal("0")},
        {"debit": Decimal("0"), "credit": Decimal("40.00")},
        {"debit": Decimal("0"), "credit": Decimal("60.00")},
    ]
    service._assert_balanced(lines, context="Posting vendor bill BILL-1")


def test_the_tax_rejection_guard_is_gone() -> None:
    """AP tax is implemented, so refusing it outright is no longer correct.

    Behaviour moved to `test_vendor_bill_tax.py`: tax is computed from the
    line's tax code, and anything unresolvable holds the bill for review
    rather than failing the request.
    """
    assert not hasattr(service, "_reject_tax")


def test_reversal_payload_carries_an_optional_reversal_date() -> None:
    assert issubclass(VendorBillReversal, VendorBillTransition)
    assert VendorBillReversal(expected_version=1).reversal_date is None
    assert VendorBillReversal(
        expected_version=1, reversal_date=date(2026, 8, 17)
    ).reversal_date == date(2026, 8, 17)


def test_void_status_clears_every_capability_flag() -> None:
    """`can_*` are derived from the transition sets; void is in none of them."""
    for allowed in (service._POSTABLE, service._VOIDABLE, service._PAYABLE,
                    service._EDITABLE, service._RESETTABLE):
        assert "void" not in allowed


# ---------------------------------------------------------------------------
# Group 2 — behaviour against a real ledger.
# ---------------------------------------------------------------------------


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed_vendor_bill_fixture(connection) -> None:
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
            for business_id, name, slug in (
                (UAT_ID, "Amoeba UAT", "amoeba-uat"),
                (OTHER_BUSINESS_ID, "Other Business", "other-business"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.businesses (
                        id, legal_name, display_name, slug, status, base_currency
                    ) VALUES (%s, %s, %s, %s, 'active', 'USD')
                    """,
                    (business_id, name, name, slug),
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
                ) VALUES ('vendor_bills.write', 'accounting', 'Manage vendor bills', 'medium')
                """
            )
            membership_id = uuid4()
            role_id = uuid4()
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
                ) VALUES (%s, %s, 'uat_operator', 'UAT Operator', 'medium')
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
                WHERE permission_key = 'vendor_bills.write'
                """,
                (UAT_ID, role_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                VALUES (%s, %s, 'organization', 'Acme Supplies')
                """,
                (VENDOR_ID, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                VALUES (%s, %s, 'vendor')
                """,
                (UAT_ID, VENDOR_ID),
            )
            for account_id, code, name, account_type in (
                (AP_ACCOUNT_ID, "2000", "Accounts Payable", LedgerAccountType.LIABILITY_PAYABLE),
                (EXPENSE_ACCOUNT_ID, "6000", "Operating Expenses", LedgerAccountType.EXPENSE),
                (CASH_ACCOUNT_ID, "1000", "Cash", LedgerAccountType.ASSET_CASH),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.ledger_accounts (
                        id, business_id, account_code, name, account_type, normal_balance
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        account_id, UAT_ID, code, name,
                        str(account_type), normal_balance_for(account_type),
                    ),
                )
            cursor.execute(
                """
                INSERT INTO amoeba.accounting_journals (
                    id, business_id, journal_code, name, journal_type
                ) VALUES (%s, %s, 'PUR', 'Purchases', 'purchase')
                """,
                (PURCHASE_JOURNAL_ID, UAT_ID),
            )


@pytest.fixture()
def client(clean_database) -> Iterator[TestClient]:
    _seed_vendor_bill_fixture(clean_database)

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


def _create_bill(client: TestClient, *, amount: str = "100", bill_date: str = "2026-01-15") -> dict:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills",
        json={
            "vendor_id": str(VENDOR_ID),
            "bill_date": bill_date,
            "currency": "USD",
            "lines": [
                {"description": "Consulting", "quantity": "1", "unit_price": amount}
            ],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _post_bill(client: TestClient, bill: dict) -> dict:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/post",
        json={"expected_version": bill["version"]},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _entries(connection, *, source_type: str | None = None) -> list[tuple]:
    with connection.cursor() as cursor:
        if source_type is None:
            cursor.execute(
                """
                SELECT id, status, entry_date, source_type, reversal_of_entry_id
                FROM amoeba.journal_entries WHERE business_id = %s
                ORDER BY created_at, entry_number
                """,
                (UAT_ID,),
            )
        else:
            cursor.execute(
                """
                SELECT id, status, entry_date, source_type, reversal_of_entry_id
                FROM amoeba.journal_entries
                WHERE business_id = %s AND source_type = %s
                ORDER BY created_at, entry_number
                """,
                (UAT_ID, source_type),
            )
        return cursor.fetchall()


def _entry_totals(connection, entry_id) -> tuple[Decimal, Decimal]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT COALESCE(SUM(debit), 0), COALESCE(SUM(credit), 0)
            FROM amoeba.journal_lines
            WHERE business_id = %s AND journal_entry_id = %s
            """,
            (UAT_ID, entry_id),
        )
        return cursor.fetchone()


def test_reset_to_draft_posts_a_reversal_not_a_status_edit(client) -> None:
    bill = _post_bill(client, _create_bill(client))
    original_entry_id = bill["journal_entry_id"]

    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/reset-to-draft",
        json={"expected_version": bill["version"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "draft"

    reversals = _entries(client.app.state.test_database, source_type="vendor_bill_reset")
    assert len(reversals) == 1
    assert reversals[0][1] == "posted"
    assert str(reversals[0][4]) == str(original_entry_id)

    debits, credits = _entry_totals(client.app.state.test_database, reversals[0][0])
    assert debits == credits


def test_reset_to_draft_leaves_original_entry_posted(client) -> None:
    bill = _post_bill(client, _create_bill(client))
    original_entry_id = bill["journal_entry_id"]

    client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/reset-to-draft",
        json={"expected_version": bill["version"]},
    )

    with client.app.state.test_database.cursor() as cursor:
        cursor.execute(
            "SELECT status FROM amoeba.journal_entries WHERE id = %s",
            (original_entry_id,),
        )
        assert cursor.fetchone() == ("posted",)


def test_voided_bill_remains_readable(client) -> None:
    bill = _post_bill(client, _create_bill(client))

    voided = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/void",
        json={"expected_version": bill["version"]},
    )
    assert voided.status_code == 200, voided.text

    detail = client.get(f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}")
    assert detail.status_code == 200, detail.text
    data = detail.json()["data"]
    assert data["status"] == "void"
    for flag in ("can_post", "can_void", "can_pay", "can_edit", "can_reset_to_draft"):
        assert data.get(flag, False) is False, flag


def test_voided_bill_excluded_from_default_list_included_with_flag(client) -> None:
    kept = _create_bill(client, amount="50")
    doomed = _post_bill(client, _create_bill(client, amount="75"))
    client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{doomed['id']}/void",
        json={"expected_version": doomed["version"]},
    )

    default = client.get(f"/v1/businesses/{UAT_ID}/vendor-bills")
    assert default.status_code == 200, default.text
    default_ids = {row["id"] for row in default.json()["data"]}
    assert kept["id"] in default_ids
    assert doomed["id"] not in default_ids

    expanded = client.get(
        f"/v1/businesses/{UAT_ID}/vendor-bills", params={"include_void": True}
    )
    assert expanded.status_code == 200, expanded.text
    expanded_ids = {row["id"] for row in expanded.json()["data"]}
    assert doomed["id"] in expanded_ids


def test_void_reversal_is_dated_today_not_bill_date(client) -> None:
    bill = _post_bill(client, _create_bill(client, bill_date="2026-01-15"))
    client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/void",
        json={"expected_version": bill["version"]},
    )

    reversals = _entries(client.app.state.test_database, source_type="vendor_bill_void")
    assert len(reversals) == 1
    assert reversals[0][2] == date.today()
    assert reversals[0][2] != date(2026, 1, 15)


def test_void_reversal_honours_an_explicit_reversal_date(client) -> None:
    bill = _post_bill(client, _create_bill(client, bill_date="2026-01-15"))
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/void",
        json={"expected_version": bill["version"], "reversal_date": "2026-07-01"},
    )
    assert response.status_code == 200, response.text

    reversals = _entries(client.app.state.test_database, source_type="vendor_bill_void")
    assert reversals[0][2] == date(2026, 7, 1)


def test_post_bill_journal_entry_balances(client) -> None:
    bill = _post_bill(client, _create_bill(client, amount="250"))
    debits, credits = _entry_totals(client.app.state.test_database, bill["journal_entry_id"])
    assert debits == credits == Decimal("250.000000")


def test_post_bill_rejects_unbalanced_lines(client) -> None:
    """Corrupt the stored total so lines and total disagree, then post.

    This is the shape a populated `tax_total` would produce. Nothing may be
    written: no journal entry, and the bill stays draft.
    """
    bill = _create_bill(client, amount="100")
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.vendor_bills SET total = 175 WHERE id = %s",
                (bill["id"],),
            )
    # `set_updated_at` bumps `version` on that write, so re-read it rather than
    # tripping the optimistic-concurrency guard before reaching the assertion.
    current = client.get(f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}").json()["data"]
    assert Decimal(current["total"]) == Decimal("175")

    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/post",
        json={"expected_version": current["version"]},
    )
    assert response.status_code == 500, response.text
    assert response.json()["type"].endswith("/unbalanced-journal-entry")

    assert _entries(client.app.state.test_database) == []
    detail = client.get(f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}")
    assert detail.json()["data"]["status"] == "draft"


def test_create_bill_refuses_a_caller_supplied_tax_total(client) -> None:
    """Tax is derived from the line's tax code, so a supplied total conflicts."""
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills",
        json={
            "vendor_id": str(VENDOR_ID),
            "currency": "USD",
            "tax_total": "8.25",
            "lines": [{"description": "Consulting", "quantity": "1", "unit_price": "100"}],
        },
    )
    assert response.status_code == 422, response.text


def test_create_bill_refuses_a_caller_supplied_line_tax(client) -> None:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills",
        json={
            "vendor_id": str(VENDOR_ID),
            "currency": "USD",
            "lines": [
                {
                    "description": "Consulting",
                    "quantity": "1",
                    "unit_price": "100",
                    "tax_amount": "8.25",
                }
            ],
        },
    )
    assert response.status_code == 422, response.text


def test_reset_then_repost_produces_three_balanced_entries(client) -> None:
    """The full round trip: post, reverse, post again. Every entry balances and
    the ledger nets to the reposted amount."""
    bill = _post_bill(client, _create_bill(client, amount="120"))
    reset = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/reset-to-draft",
        json={"expected_version": bill["version"]},
    )
    assert reset.status_code == 200, reset.text
    _post_bill(client, reset.json()["data"])

    entries = _entries(client.app.state.test_database)
    assert len(entries) == 3
    assert {row[1] for row in entries} == {"posted"}
    for row in entries:
        debits, credits = _entry_totals(client.app.state.test_database, row[0])
        assert debits == credits


def test_bill_creation_writes_an_audit_event(client) -> None:
    """`create_bill_from_inbox_item` must route through this service to inherit
    the audit event; this test pins the behaviour it needs to inherit."""
    bill = _create_bill(client)
    with client.app.state.test_database.cursor() as cursor:
        cursor.execute(
            """
            SELECT action_key FROM amoeba.audit_events
            WHERE business_id = %s AND resource_type = 'vendor_bill' AND resource_id = %s
            """,
            (UAT_ID, bill["id"]),
        )
        assert [row[0] for row in cursor.fetchall()] == ["vendor_bill.created"]


def test_create_bill_rejects_unknown_vendor(client) -> None:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills",
        json={
            "vendor_id": str(uuid4()),
            "currency": "USD",
            "lines": [{"description": "Consulting", "quantity": "1", "unit_price": "10"}],
        },
    )
    assert response.status_code == 404, response.text
    assert response.json()["type"].endswith("/vendor-not-found")
