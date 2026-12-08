"""Reconciling a statement against the books, from draft to closed.

Phase 1 could say *that* an account disagreed with its statement. This is the
work of explaining the disagreement line by line and then attesting to it.

Two rules drive most of what is asserted here.

The first is that a wrong automatic match is worse than no match. It hides a
real discrepancy behind a screen that looks finished, and nobody re-checks a
finished screen — so anything that could plausibly pair with more than one
counterpart is left alone for a person.

The second is that closing is the one operation in this codebase that refuses
rather than holds. A reconciliation closed with an unexplained difference is
not a reconciliation; it is a signature on a number nobody checked.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import date, timedelta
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

BANK_LEDGER = UUID("60000000-0000-0000-0000-000000000001")
REVENUE_LEDGER = UUID("60000000-0000-0000-0000-000000000002")
JOURNAL = UUID("70000000-0000-0000-0000-000000000001")
CHECKING = UUID("a0000000-0000-0000-0000-000000000001")

PERIOD_START = date(2026, 3, 1)
PERIOD_END = date(2026, 3, 31)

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
                (BANK_LEDGER, "1100", "Checking", "asset_cash", "debit"),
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
            cursor.execute(
                """
                INSERT INTO amoeba.accounting_journals (
                    id, business_id, journal_code, name, journal_type
                ) VALUES (%s, %s, 'BANK', 'Bank', 'bank')
                """,
                (JOURNAL, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.bank_accounts (
                    id, business_id, account_name, currency, ledger_account_id
                ) VALUES (%s, %s, 'Checking', 'USD', %s)
                """,
                (CHECKING, UAT_ID, BANK_LEDGER),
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


# ---------------------------------------------------------------------------
# Seeding the two sides
# ---------------------------------------------------------------------------


def _book_line(
    connection,
    *,
    amount: Decimal | str,
    on: date,
    description: str = "Deposit",
    status: str = "posted",
) -> str:
    """A posted entry hitting the bank ledger account, returning its bank line.

    A positive amount is money in, which is a debit on an asset account — the
    same sign convention a statement line uses.
    """
    amount = Decimal(str(amount))
    entry_id = uuid4()
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.journal_entries (
                    id, business_id, journal_id, entry_number, entry_date,
                    status, description, currency, posted_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'USD', now())
                """,
                (
                    entry_id, UAT_ID, JOURNAL, f"JE-{uuid4().hex[:10]}", on,
                    status, description,
                ),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.journal_lines (
                    business_id, journal_entry_id, line_number,
                    ledger_account_id, description, debit, credit
                ) VALUES (%s, %s, 1, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    UAT_ID, entry_id, BANK_LEDGER, description,
                    amount if amount > 0 else 0,
                    -amount if amount < 0 else 0,
                ),
            )
            line_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO amoeba.journal_lines (
                    business_id, journal_entry_id, line_number,
                    ledger_account_id, description, debit, credit
                ) VALUES (%s, %s, 2, %s, %s, %s, %s)
                """,
                (
                    UAT_ID, entry_id, REVENUE_LEDGER, description,
                    -amount if amount < 0 else 0,
                    amount if amount > 0 else 0,
                ),
            )
    return str(line_id)


def _bank_line(
    connection, *, amount: Decimal | str, on: date, description: str = "Deposit"
) -> str:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.bank_transactions (
                    business_id, bank_account_id, transaction_date,
                    description, amount, currency
                ) VALUES (%s, %s, %s, %s, %s, 'USD')
                RETURNING id
                """,
                (UAT_ID, CHECKING, on, description, Decimal(str(amount))),
            )
            return str(cursor.fetchone()[0])


# ---------------------------------------------------------------------------
# Calling the API
# ---------------------------------------------------------------------------

BASE = f"/v1/businesses/{UAT_ID}/accounting"


def _create(client: TestClient, **overrides) -> dict:
    payload = {
        "statement_starts_on": PERIOD_START.isoformat(),
        "statement_ends_on": PERIOD_END.isoformat(),
        "statement_opening_balance": "0.00",
        "statement_closing_balance": "1200.00",
    }
    payload.update(overrides)
    response = client.post(f"{BASE}/bank-accounts/{CHECKING}/reconciliations", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _view(client: TestClient, reconciliation_id: str) -> dict:
    response = client.get(f"{BASE}/reconciliations/{reconciliation_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _auto_match(client: TestClient, reconciliation_id: str, **body) -> dict:
    response = client.post(
        f"{BASE}/reconciliations/{reconciliation_id}/auto-match", json=body
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


# ---------------------------------------------------------------------------
# Creating a draft
# ---------------------------------------------------------------------------


def test_a_draft_reconciliation_is_created(client) -> None:
    reconciliation = _create(client)

    assert reconciliation["status"] == "draft"
    assert reconciliation["reconciliation_number"] == "REC-000001"
    assert reconciliation["bank_account_id"] == str(CHECKING)


def test_the_difference_is_the_whole_statement_until_anything_matches(client) -> None:
    """Nothing cleared means nothing explained, and the view should say so."""
    view = _view(client, _create(client)["id"])

    assert Decimal(view["cleared_balance"]) == Decimal("0")
    assert Decimal(view["difference"]) == Decimal("1200.00")
    assert view["can_close"] is False


def test_the_working_view_lists_both_sides(client, clean_database) -> None:
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    view = _view(client, _create(client)["id"])

    assert len(view["unmatched_bank_lines"]) == 1
    assert len(view["unmatched_book_lines"]) == 1
    assert view["matched"] == []


def test_lines_outside_the_statement_period_are_not_this_reconciliation_s(client, clean_database) -> None:
    _bank_line(clean_database, amount="500.00", on=date(2026, 2, 20))
    _book_line(clean_database, amount="500.00", on=date(2026, 4, 2))
    view = _view(client, _create(client)["id"])

    assert view["unmatched_bank_lines"] == []
    assert view["unmatched_book_lines"] == []


def test_a_reconciliation_needs_a_bank_account_in_this_business(client) -> None:
    response = client.post(
        f"{BASE}/bank-accounts/{uuid4()}/reconciliations",
        json={
            "statement_starts_on": PERIOD_START.isoformat(),
            "statement_ends_on": PERIOD_END.isoformat(),
            "statement_opening_balance": "0",
            "statement_closing_balance": "0",
        },
    )
    assert response.status_code == 404, response.text


def test_a_statement_period_cannot_end_before_it_starts(client) -> None:
    response = client.post(
        f"{BASE}/bank-accounts/{CHECKING}/reconciliations",
        json={
            "statement_starts_on": "2026-03-31",
            "statement_ends_on": "2026-03-01",
            "statement_opening_balance": "0",
            "statement_closing_balance": "0",
        },
    )
    assert response.status_code == 422, response.text


# ---------------------------------------------------------------------------
# Auto-matching
# ---------------------------------------------------------------------------


def test_an_exact_date_and_amount_pair_is_auto_matched(client, clean_database) -> None:
    bank_id = _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    line_id = _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)

    result = _auto_match(client, reconciliation["id"])

    assert result["matched_count"] == 1
    pair = result["matched"][0]
    assert pair["bank_transaction_id"] == bank_id
    assert pair["journal_line_id"] == line_id
    assert pair["tier"] == 1


def test_a_matched_pair_clears_the_balance(client, clean_database) -> None:
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)
    _auto_match(client, reconciliation["id"])

    view = _view(client, reconciliation["id"])
    assert Decimal(view["cleared_balance"]) == Decimal("1200.00")
    assert Decimal(view["difference"]) == Decimal("0")
    assert view["can_close"] is True
    assert view["unmatched_bank_lines"] == []
    assert view["unmatched_book_lines"] == []


def test_a_matched_item_carries_both_sides_in_full(client, clean_database) -> None:
    """The screen has to show what was paired without a second round-trip."""
    _bank_line(clean_database, amount="-89.50", on=date(2026, 3, 4), description="AWS")
    _book_line(clean_database, amount="-89.50", on=date(2026, 3, 4), description="AWS")
    reconciliation = _create(client, statement_closing_balance="-89.50")
    _auto_match(client, reconciliation["id"])

    item = _view(client, reconciliation["id"])["matched"][0]
    assert item["bank_transaction"]["description"] == "AWS"
    assert Decimal(item["bank_transaction"]["amount"]) == Decimal("-89.50")
    assert Decimal(item["journal_line"]["amount"]) == Decimal("-89.50")
    assert item["journal_line"]["entry_number"] is not None


def test_a_five_day_gap_is_auto_matched_at_the_default_window(client, clean_database) -> None:
    """A cheque clears days after it is written. That is not a discrepancy."""
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 15))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)

    result = _auto_match(client, reconciliation["id"])

    assert result["matched_count"] == 1
    assert result["matched"][0]["tier"] == 2


def test_a_ten_day_gap_is_left_for_a_person(client, clean_database) -> None:
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 20))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)

    result = _auto_match(client, reconciliation["id"])

    assert result["matched_count"] == 0
    view = _view(client, reconciliation["id"])
    assert len(view["unmatched_bank_lines"]) == 1
    assert len(view["unmatched_book_lines"]) == 1


def test_the_window_can_be_widened_deliberately(client, clean_database) -> None:
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 20))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)

    result = _auto_match(client, reconciliation["id"], window_days=14)

    assert result["matched_count"] == 1


def test_two_candidates_with_the_same_amount_are_not_auto_matched(client, clean_database) -> None:
    """The rule that matters most.

    Two identical amounts and no way to tell which book line belongs to which
    statement line. Guessing produces a screen that looks reconciled while a
    real discrepancy sits underneath it, so both sides stay untouched.
    """
    _bank_line(clean_database, amount="600.00", on=date(2026, 3, 10), description="One")
    _bank_line(clean_database, amount="600.00", on=date(2026, 3, 10), description="Two")
    _book_line(clean_database, amount="600.00", on=date(2026, 3, 10), description="One")
    _book_line(clean_database, amount="600.00", on=date(2026, 3, 10), description="Two")
    reconciliation = _create(client)

    result = _auto_match(client, reconciliation["id"])

    assert result["matched_count"] == 0
    assert result["ambiguous"], "ambiguity should be reported, not silently skipped"
    view = _view(client, reconciliation["id"])
    assert len(view["unmatched_bank_lines"]) == 2
    assert len(view["unmatched_book_lines"]) == 2


def test_one_statement_line_against_two_dated_candidates_is_ambiguous(client, clean_database) -> None:
    """Neither book line clears on the day, and nothing separates them."""
    _bank_line(clean_database, amount="600.00", on=date(2026, 3, 13))
    _book_line(clean_database, amount="600.00", on=date(2026, 3, 11))
    _book_line(clean_database, amount="600.00", on=date(2026, 3, 15))
    reconciliation = _create(client)

    result = _auto_match(client, reconciliation["id"])

    assert result["matched_count"] == 0
    assert result["ambiguous"]


def test_an_exact_date_separates_what_the_window_would_blur(client, clean_database) -> None:
    """Tier 1 is judged among same-day candidates only.

    Four 600s across two days are all within each other's tier 2 window, but
    the day itself is evidence: each statement line has exactly one same-day
    book line, and that is a pairing rather than a guess.
    """
    _bank_line(clean_database, amount="600.00", on=date(2026, 3, 10))
    _bank_line(clean_database, amount="600.00", on=date(2026, 3, 11))
    _book_line(clean_database, amount="600.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="600.00", on=date(2026, 3, 11))
    reconciliation = _create(client, statement_closing_balance="1200.00")

    result = _auto_match(client, reconciliation["id"])

    assert result["matched_count"] == 2
    assert {pair["tier"] for pair in result["matched"]} == {1}


def test_an_unambiguous_pair_beside_an_ambiguous_one_still_matches(client, clean_database) -> None:
    """Ambiguity is per candidate. It should not stall the whole run."""
    _bank_line(clean_database, amount="600.00", on=date(2026, 3, 10), description="One")
    _bank_line(clean_database, amount="600.00", on=date(2026, 3, 10), description="Two")
    _book_line(clean_database, amount="600.00", on=date(2026, 3, 10), description="One")
    _book_line(clean_database, amount="600.00", on=date(2026, 3, 10), description="Two")
    _bank_line(clean_database, amount="17.25", on=date(2026, 3, 12), description="Fee")
    _book_line(clean_database, amount="17.25", on=date(2026, 3, 12), description="Fee")
    reconciliation = _create(client, statement_closing_balance="1217.25")

    result = _auto_match(client, reconciliation["id"])

    assert result["matched_count"] == 1
    assert Decimal(result["matched"][0]["amount"]) == Decimal("17.25")


def test_auto_matching_twice_does_not_rematch(client, clean_database) -> None:
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)
    _auto_match(client, reconciliation["id"])

    again = _auto_match(client, reconciliation["id"])

    assert again["matched_count"] == 0
    assert len(_view(client, reconciliation["id"])["matched"]) == 1


def test_a_cancelled_entry_is_never_a_book_line(client, clean_database) -> None:
    """Counting cancelled entries once reported 811.78 against a true 61.98.

    The lines of a cancelled entry are still in the table. They are not part of
    the books, so they are neither shown nor matchable.
    """
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10), status="cancelled")
    reconciliation = _create(client)

    view = _view(client, reconciliation["id"])
    assert view["unmatched_book_lines"] == []

    result = _auto_match(client, reconciliation["id"])
    assert result["matched_count"] == 0


# ---------------------------------------------------------------------------
# Matching by hand
# ---------------------------------------------------------------------------


def test_a_manual_match_then_unmatch_restores_both_sides(client, clean_database) -> None:
    """Undoing a match has to be complete, or the next run cannot see the pair."""
    bank_id = _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 2))
    line_id = _book_line(clean_database, amount="1200.00", on=date(2026, 3, 28))
    reconciliation = _create(client)

    matched = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": bank_id, "journal_line_id": line_id},
    )
    assert matched.status_code == 200, matched.text
    view = matched.json()["data"]
    assert len(view["matched"]) == 1
    assert view["unmatched_bank_lines"] == []
    assert view["unmatched_book_lines"] == []
    item_id = view["matched"][0]["item_id"]

    unmatched = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/unmatch", json={"item_id": item_id}
    )
    assert unmatched.status_code == 200, unmatched.text
    view = unmatched.json()["data"]
    assert view["matched"] == []
    assert len(view["unmatched_bank_lines"]) == 1
    assert len(view["unmatched_book_lines"]) == 1
    assert Decimal(view["cleared_balance"]) == Decimal("0")


def test_a_statement_line_with_no_counterpart_can_still_be_cleared(client, clean_database) -> None:
    """A bank fee the books have not caught up with is one-sided, not invalid."""
    bank_id = _bank_line(clean_database, amount="-12.00", on=date(2026, 3, 9), description="Fee")
    reconciliation = _create(client, statement_closing_balance="-12.00")

    response = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": bank_id, "journal_line_id": None},
    )
    assert response.status_code == 200, response.text
    view = response.json()["data"]
    assert view["matched"] == [], "one side resolved is not a matched pair"
    assert len(view["one_sided"]) == 1
    assert Decimal(view["difference"]) == Decimal("0")


def test_a_match_needs_at_least_one_side(client) -> None:
    reconciliation = _create(client)
    response = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": None, "journal_line_id": None},
    )
    assert response.status_code == 422, response.text


def test_a_statement_line_cannot_be_matched_twice(client, clean_database) -> None:
    bank_id = _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 2))
    line_one = _book_line(clean_database, amount="1200.00", on=date(2026, 3, 2))
    line_two = _book_line(clean_database, amount="1200.00", on=date(2026, 3, 3))
    reconciliation = _create(client)

    first = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": bank_id, "journal_line_id": line_one},
    )
    assert first.status_code == 200, first.text

    second = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": bank_id, "journal_line_id": line_two},
    )
    assert second.status_code == 409, second.text


def test_a_statement_line_from_another_bank_account_cannot_be_matched(client, clean_database) -> None:
    reconciliation = _create(client)
    response = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": str(uuid4()), "journal_line_id": None},
    )
    assert response.status_code == 404, response.text


def test_unmatching_an_item_from_another_reconciliation_is_not_found(client, clean_database) -> None:
    bank_id = _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 2))
    first = _create(client)
    second = _create(client)
    matched = client.post(
        f"{BASE}/reconciliations/{first['id']}/match",
        json={"bank_transaction_id": bank_id, "journal_line_id": None},
    )
    item_id = matched.json()["data"]["one_sided"][0]["item_id"]

    response = client.post(
        f"{BASE}/reconciliations/{second['id']}/unmatch", json={"item_id": item_id}
    )
    assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# Closing, and refusing to
# ---------------------------------------------------------------------------


def _close(client: TestClient, reconciliation_id: str):
    return client.post(f"{BASE}/reconciliations/{reconciliation_id}/close", json={})


def test_closing_with_a_difference_is_refused(client, clean_database) -> None:
    """The one place this codebase rejects rather than holds."""
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)

    response = _close(client, reconciliation["id"])

    assert response.status_code == 409, response.text
    problem = response.json()
    assert problem["type"].endswith("/reconciliation-out-of-balance")
    assert "1200" in problem["detail"], "the refusal has to name the gap"
    assert _view(client, reconciliation["id"])["status"] == "draft"


def test_closing_at_zero_records_who_closed_it(client, clean_database) -> None:
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)
    _auto_match(client, reconciliation["id"])

    response = _close(client, reconciliation["id"])

    assert response.status_code == 200, response.text
    closed = response.json()["data"]
    assert closed["status"] == "reconciled"
    assert closed["reconciled_at"] is not None
    assert closed["reconciled_by_user_id"] == str(PROFILE_ID)


def test_closing_twice_is_refused(client, clean_database) -> None:
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)
    _auto_match(client, reconciliation["id"])
    assert _close(client, reconciliation["id"]).status_code == 200

    again = _close(client, reconciliation["id"])

    assert again.status_code == 409, again.text
    assert again.json()["type"].endswith("/reconciliation-already-closed")


def test_a_closed_reconciliation_cannot_be_matched_into(client, clean_database) -> None:
    """Changing what was attested to without reopening it is a quiet rewrite."""
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    stray = _bank_line(clean_database, amount="5.00", on=date(2026, 3, 11), description="Stray")
    reconciliation = _create(client)
    _auto_match(client, reconciliation["id"])
    _close(client, reconciliation["id"])

    response = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": stray, "journal_line_id": None},
    )
    assert response.status_code == 409, response.text


# ---------------------------------------------------------------------------
# Reopening
# ---------------------------------------------------------------------------


def test_reopening_is_allowed_and_attributed(client, clean_database) -> None:
    """A re-imported statement or a wrong match is an honest mistake.

    Trapping it pushes people into posting fake adjusting entries instead, so
    reopening is recorded rather than forbidden.
    """
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)
    _auto_match(client, reconciliation["id"])
    _close(client, reconciliation["id"])

    response = client.post(f"{BASE}/reconciliations/{reconciliation['id']}/reopen", json={})

    assert response.status_code == 200, response.text
    reopened = response.json()["data"]
    assert reopened["status"] == "reopened"
    assert reopened["reopened_at"] is not None
    assert reopened["reopened_by_user_id"] == str(PROFILE_ID)


def test_a_reopened_reconciliation_can_be_worked_on_again(client, clean_database) -> None:
    bank_id = _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _book_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    reconciliation = _create(client)
    _auto_match(client, reconciliation["id"])
    _close(client, reconciliation["id"])
    client.post(f"{BASE}/reconciliations/{reconciliation['id']}/reopen", json={})

    view = _view(client, reconciliation["id"])
    item_id = view["matched"][0]["item_id"]
    response = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/unmatch", json={"item_id": item_id}
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["unmatched_bank_lines"][0]["id"] == bank_id


def test_a_draft_cannot_be_reopened(client) -> None:
    """There is nothing to undo, and pretending otherwise loses the audit trail."""
    reconciliation = _create(client)
    response = client.post(f"{BASE}/reconciliations/{reconciliation['id']}/reopen", json={})
    assert response.status_code == 409, response.text


# ---------------------------------------------------------------------------
# Listing and tenancy
# ---------------------------------------------------------------------------


def test_reconciliations_are_listed_newest_first(client) -> None:
    first = _create(client)
    second = _create(client, statement_starts_on="2026-04-01", statement_ends_on="2026-04-30")

    response = client.get(f"{BASE}/bank-accounts/{CHECKING}/reconciliations")

    assert response.status_code == 200, response.text
    listed = [row["id"] for row in response.json()["data"]]
    assert listed == [second["id"], first["id"]]


def test_a_listed_reconciliation_states_where_it_stands(client, clean_database) -> None:
    """A list nobody can act on is a list nobody opens."""
    _bank_line(clean_database, amount="1200.00", on=date(2026, 3, 10))
    _create(client)

    row = client.get(f"{BASE}/bank-accounts/{CHECKING}/reconciliations").json()["data"][0]
    assert Decimal(row["difference"]) == Decimal("1200.00")
    assert row["can_close"] is False


def test_a_reconciliation_from_another_business_is_not_found(client) -> None:
    response = client.get(f"{BASE}/reconciliations/{uuid4()}")
    assert response.status_code == 404, response.text


def test_closing_something_that_does_not_exist_is_not_found(client) -> None:
    assert _close(client, str(uuid4())).status_code == 404


def test_the_period_boundaries_are_inclusive(client, clean_database) -> None:
    _bank_line(clean_database, amount="600.00", on=PERIOD_START)
    _bank_line(clean_database, amount="600.00", on=PERIOD_END)
    _bank_line(clean_database, amount="600.00", on=PERIOD_END + timedelta(days=1))

    view = _view(client, _create(client)["id"])
    assert len(view["unmatched_bank_lines"]) == 2



def test_a_statement_line_from_another_period_cannot_be_matched_here(client, clean_database) -> None:
    """It belongs to a different statement, with a different closing balance."""
    bank_id = _bank_line(clean_database, amount="600.00", on=date(2026, 2, 20))
    reconciliation = _create(client)

    response = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": bank_id, "journal_line_id": None},
    )

    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("/bank-transaction-outside-period")


def test_a_book_line_from_before_the_period_can_be_matched(client, clean_database) -> None:
    """A cheque written last month and clearing this month is the ordinary case.

    Restricting the book side to the statement period would make the one thing
    reconciliation exists for impossible to record.
    """
    bank_id = _bank_line(clean_database, amount="600.00", on=date(2026, 3, 4))
    line_id = _book_line(clean_database, amount="600.00", on=date(2026, 2, 25))
    reconciliation = _create(client, statement_closing_balance="600.00")

    response = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": bank_id, "journal_line_id": line_id},
    )

    assert response.status_code == 200, response.text
    view = response.json()["data"]
    assert len(view["matched"]) == 1
    assert Decimal(view["difference"]) == Decimal("0")
    assert view["can_close"] is True



# ---------------------------------------------------------------------------
# Reaching a book line from outside the statement period
# ---------------------------------------------------------------------------
#
# A cheque written last month and cleared this month is the ordinary reason
# reconciliation exists. Matching accepts such a line, but `unmatched_book_lines`
# is period-scoped, so the workbench had no way to reach one — the operation was
# supported and unreachable.


def _search(client: TestClient, reconciliation_id: str, query: str) -> list[dict]:
    response = client.get(
        f"{BASE}/reconciliations/{reconciliation_id}/candidate-book-lines?{query}"
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_candidate_search_finds_a_book_line_from_before_the_period(client, clean_database) -> None:
    reconciliation = _create(client)
    _book_line(clean_database, amount="250.00", on=date(2026, 2, 20),
               description="Cheque 1041")

    view = _view(client, reconciliation["id"])
    assert all(
        "1041" not in (line.get("description") or "")
        for line in view["unmatched_book_lines"]
    ), "out of period, so correctly absent from the period-scoped list"

    found = _search(client, reconciliation["id"], "query=1041")
    assert len(found) == 1
    assert found[0]["description"] == "Cheque 1041"


def test_candidate_search_can_look_by_amount(client, clean_database) -> None:
    reconciliation = _create(client)
    _book_line(clean_database, amount="250.00", on=date(2026, 2, 20),
               description="Cheque 1041")

    found = _search(client, reconciliation["id"], "amount=250.00")
    assert [line["description"] for line in found] == ["Cheque 1041"]


def test_candidate_search_excludes_lines_already_matched(client, clean_database) -> None:
    """A line claimed by any reconciliation must not be offered again."""
    reconciliation = _create(client)
    line_id = _book_line(clean_database, amount="250.00", on=date(2026, 2, 20),
                         description="Cheque 1041")

    matched = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": None, "journal_line_id": line_id},
    )
    assert matched.status_code == 200, matched.text

    assert _search(client, reconciliation["id"], "query=1041") == []


def test_candidate_search_never_offers_a_cancelled_entry(client, clean_database) -> None:
    reconciliation = _create(client)
    _book_line(clean_database, amount="250.00", on=date(2026, 2, 20),
               description="Cheque 1041 cancelled", status="cancelled")

    assert _search(client, reconciliation["id"], "query=1041") == []


def test_candidate_search_stays_inside_this_business(client, clean_database) -> None:
    reconciliation = _create(client)
    _book_line(clean_database, amount="250.00", on=date(2026, 2, 20),
               description="Cheque 1041")

    response = client.get(
        f"/v1/businesses/{uuid4()}/accounting/reconciliations/{reconciliation['id']}"
        f"/candidate-book-lines?query=1041"
    )
    assert response.status_code in (403, 404), response.text


# ---------------------------------------------------------------------------
# Excluding statement lines and correcting the statement balances
# ---------------------------------------------------------------------------


def _exclude(client: TestClient, line_id: str, reason: str = "Imported twice"):
    return client.post(f"{BASE}/bank-transactions/{line_id}/exclude", json={"reason": reason})


def _audit_actions(connection, resource_id: str) -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT action_key FROM amoeba.audit_events WHERE resource_id = %s "
            "ORDER BY occurred_at",
            (resource_id,),
        )
        return [row[0] for row in cursor.fetchall()]


def test_an_excluded_line_leaves_the_statement(client, clean_database) -> None:
    keep = _bank_line(clean_database, amount="100.00", on=date(2026, 3, 5))
    duplicate = _bank_line(clean_database, amount="100.00", on=date(2026, 3, 6))
    reconciliation = _create(client, statement_closing_balance="100.00")

    response = _exclude(client, duplicate)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["excluded_reason"] == "Imported twice"

    view = _view(client, reconciliation["id"])
    assert [line["id"] for line in view["unmatched_bank_lines"]] == [keep]
    assert [line["id"] for line in view["excluded_bank_lines"]] == [duplicate]
    assert view["excluded_bank_lines"][0]["excluded_reason"] == "Imported twice"
    assert _audit_actions(clean_database, duplicate) == ["bank_transaction.excluded"]


def test_excluding_needs_a_reason(client, clean_database) -> None:
    line = _bank_line(clean_database, amount="100.00", on=date(2026, 3, 5))
    assert _exclude(client, line, reason="").status_code == 422


def test_a_matched_line_cannot_be_excluded(client, clean_database) -> None:
    line = _bank_line(clean_database, amount="100.00", on=date(2026, 3, 5))
    reconciliation = _create(client)
    matched = client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": line},
    )
    assert matched.status_code == 200, matched.text

    response = _exclude(client, line)
    assert response.status_code == 409
    assert response.json()["type"].endswith("bank-transaction-matched")
    assert reconciliation["reconciliation_number"] in response.json()["detail"]


def test_an_excluded_line_cannot_be_excluded_again(client, clean_database) -> None:
    line = _bank_line(clean_database, amount="100.00", on=date(2026, 3, 5))
    assert _exclude(client, line).status_code == 200
    assert _exclude(client, line).status_code == 409


def test_a_restored_line_is_back_on_the_statement(client, clean_database) -> None:
    line = _bank_line(clean_database, amount="100.00", on=date(2026, 3, 5))
    reconciliation = _create(client)
    assert _exclude(client, line).status_code == 200

    response = client.post(f"{BASE}/bank-transactions/{line}/restore")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["excluded_at"] is None

    view = _view(client, reconciliation["id"])
    assert [row["id"] for row in view["unmatched_bank_lines"]] == [line]
    assert view["excluded_bank_lines"] == []
    assert _audit_actions(clean_database, line) == [
        "bank_transaction.excluded", "bank_transaction.restored",
    ]
    assert client.post(f"{BASE}/bank-transactions/{line}/restore").status_code == 409


def test_re_importing_does_not_bring_an_excluded_line_back(client, clean_database) -> None:
    rows = {"rows": [{
        "transaction_date": "2026-03-05", "amount": "-18.00",
        "description": "650 INDUSTRIES", "external_id": "bank-1",
    }]}
    url = f"{BASE}/bank-accounts/{CHECKING}/statement-import"
    assert client.post(url, json=rows).json()["data"]["imported"] == 1
    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT id FROM amoeba.bank_transactions WHERE external_id = 'bank-1'"
        )
        line = str(cursor.fetchone()[0])
    assert _exclude(client, line).status_code == 200

    again = client.post(url, json=rows).json()["data"]
    assert again["imported"] == 0
    assert len(again["duplicates"]) == 1


def test_an_unknown_line_is_not_found(client) -> None:
    assert _exclude(client, str(uuid4())).status_code == 404


def test_the_statement_balances_can_be_corrected(client, clean_database) -> None:
    _book_line(clean_database, amount="80.94", on=date(2026, 3, 5))
    line = _bank_line(clean_database, amount="80.94", on=date(2026, 3, 5))
    reconciliation = _create(client, statement_closing_balance="42.06")
    client.post(
        f"{BASE}/reconciliations/{reconciliation['id']}/match",
        json={"bank_transaction_id": line},
    )

    response = client.patch(
        f"{BASE}/reconciliations/{reconciliation['id']}",
        json={"statement_closing_balance": "80.94", "reason": "Typed from the wrong export"},
    )
    assert response.status_code == 200, response.text
    view = response.json()["data"]
    assert Decimal(view["statement_closing_balance"]) == Decimal("80.94")
    assert Decimal(view["statement_opening_balance"]) == Decimal("0")
    assert Decimal(view["difference"]) == 0
    assert view["can_close"] is True
    assert _audit_actions(clean_database, reconciliation["id"]) == [
        "reconciliation.balances_changed",
    ]


def test_correcting_balances_needs_a_figure(client) -> None:
    reconciliation = _create(client)
    response = client.patch(f"{BASE}/reconciliations/{reconciliation['id']}", json={})
    assert response.status_code == 422


def test_a_closed_reconciliation_s_balances_cannot_be_changed(client, clean_database) -> None:
    reconciliation = _create(client, statement_closing_balance="0.00")
    assert client.post(f"{BASE}/reconciliations/{reconciliation['id']}/close").status_code == 200

    response = client.patch(
        f"{BASE}/reconciliations/{reconciliation['id']}",
        json={"statement_closing_balance": "10.00"},
    )
    assert response.status_code == 409
