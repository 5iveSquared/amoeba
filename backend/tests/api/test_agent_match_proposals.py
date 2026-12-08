"""The agent proposing a match that auto-matching refused to guess at.

Auto-matching pairs only where exactly one reading of the evidence exists. Two
book lines of the same amount near the same date are left alone, deliberately —
picking one would be right half the time, and the wrong half hides a real
discrepancy behind a screen that looks finished.

That leaves a gap a person has to close by hand, one line at a time. This is
where the agent earns its keep: it can weigh evidence auto-matching does not
look at — what the descriptions say, how far apart the dates are — put the two
candidates side by side, and say which it thinks and why. A human still decides.

It proposes through the machinery that already exists: an
`accounting_proposals` row and a review-queue hold, so a match proposal is
immutable, expires, is idempotent, needs approval, and can be promoted to a
standing rule without any of that being written again.
"""

from collections.abc import AsyncIterator, Iterator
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
EXPENSE_LEDGER = UUID("60000000-0000-0000-0000-000000000002")
BANK_ACCOUNT = UUID("a0000000-0000-0000-0000-000000000001")
JOURNAL = UUID("70000000-0000-0000-0000-000000000001")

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
                (EXPENSE_LEDGER, "6000", "Operating Expenses", "expense", "debit"),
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
                (BANK_ACCOUNT, UAT_ID, BANK_LEDGER),
            )


def _book_line(connection, *, number: str, on: str, amount: str, description: str) -> None:
    """A posted payment out of the bank account."""
    entry_id = uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO amoeba.journal_entries (
                id, business_id, journal_id, entry_number, entry_date,
                status, description, currency, posted_at
            ) VALUES (%s, %s, %s, %s, %s, 'posted', %s, 'USD', now())
            """,
            (entry_id, UAT_ID, JOURNAL, number, on, description),
        )
        cursor.execute(
            """
            INSERT INTO amoeba.journal_lines (
                business_id, journal_entry_id, line_number,
                ledger_account_id, description, debit, credit
            ) VALUES (%s, %s, 1, %s, %s, 0, %s)
            """,
            (UAT_ID, entry_id, BANK_LEDGER, description, amount),
        )
        cursor.execute(
            """
            INSERT INTO amoeba.journal_lines (
                business_id, journal_entry_id, line_number,
                ledger_account_id, description, debit, credit
            ) VALUES (%s, %s, 2, %s, %s, %s, 0)
            """,
            (UAT_ID, entry_id, EXPENSE_LEDGER, description, amount),
        )


def _bank_line(connection, *, on: str, amount: str, description: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO amoeba.bank_transactions (
                business_id, bank_account_id, transaction_date,
                description, amount, currency, status
            ) VALUES (%s, %s, %s, %s, %s, 'USD', 'posted')
            """,
            (UAT_ID, BANK_ACCOUNT, on, description, amount),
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


def _reconciliation(client: TestClient, closing: str = "-200.00") -> dict:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/bank-accounts/{BANK_ACCOUNT}/reconciliations",
        json={
            "statement_starts_on": "2026-04-01",
            "statement_ends_on": "2026-04-30",
            "statement_opening_balance": "0.00",
            "statement_closing_balance": closing,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _ambiguous_pair(connection) -> None:
    """One statement line, two book lines of the same amount days apart.

    Auto-matching refuses this by design. Only the descriptions distinguish
    them, which is exactly the evidence a person would use.
    """
    _bank_line(connection, on="2026-04-10", amount="-100.00", description="AWS CLOUD SERVICES")
    _book_line(connection, number="JE-A", on="2026-04-09", amount="100.00",
               description="Amazon Web Services hosting")
    _book_line(connection, number="JE-B", on="2026-04-11", amount="100.00",
               description="Office milk and biscuits")
    connection.commit()


def _run_agent(client: TestClient, reconciliation_id: str) -> list[dict]:
    response = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/reconciliations/{reconciliation_id}/propose-matches",
        json={},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


# ---------------------------------------------------------------------------
# Proposing
# ---------------------------------------------------------------------------


def test_the_agent_proposes_for_what_auto_matching_refused(client, clean_database) -> None:
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)

    auto = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/reconciliations/{reconciliation['id']}/auto-match",
        json={},
    )
    assert auto.status_code == 200, auto.text
    assert auto.json()["data"]["matched_count"] == 0, "ambiguous, so nothing auto-matched"

    proposals = _run_agent(client, reconciliation["id"])
    assert len(proposals) == 1
    assert proposals[0]["action"] == "match_bank_line"


def test_the_description_decides_between_the_candidates(client, clean_database) -> None:
    """The agent weighs evidence auto-matching does not look at."""
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)

    proposal = _run_agent(client, reconciliation["id"])[0]

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT id FROM amoeba.journal_entries WHERE entry_number = 'JE-A'"
        )
        aws_entry = cursor.fetchone()[0]
        cursor.execute(
            "SELECT id FROM amoeba.journal_lines "
            "WHERE journal_entry_id = %s AND ledger_account_id = %s",
            (aws_entry, BANK_LEDGER),
        )
        aws_line = str(cursor.fetchone()[0])

    assert proposal["parameters"]["journal_line_id"] == aws_line, (
        "AWS CLOUD SERVICES should pair with Amazon Web Services, not with milk"
    )


def test_the_rationale_says_what_it_weighed(client, clean_database) -> None:
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)

    rationale = _run_agent(client, reconciliation["id"])[0]["rationale"]
    assert "100.00" in rationale
    assert any(word in rationale.lower() for word in ("descrip", "wording", "amazon"))


def test_the_preview_shows_both_lines_being_paired(client, clean_database) -> None:
    """A person approves a concrete pairing, not an intention."""
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)

    preview = _run_agent(client, reconciliation["id"])[0]["preview"]
    assert preview["bank_line"]["description"] == "AWS CLOUD SERVICES"
    assert preview["book_line"]["entry_number"] == "JE-A"
    assert preview["bank_line"]["amount"] == "-100.00"


def test_the_agent_stays_silent_when_nothing_distinguishes_the_candidates(
    client, clean_database
) -> None:
    """Two identical descriptions are a coin toss, and a coin toss is not advice."""
    reconciliation = _reconciliation(client)
    _bank_line(clean_database, on="2026-04-10", amount="-100.00", description="Transfer")
    _book_line(clean_database, number="JE-A", on="2026-04-09", amount="100.00",
               description="Transfer")
    _book_line(clean_database, number="JE-B", on="2026-04-11", amount="100.00",
               description="Transfer")
    clean_database.commit()

    assert _run_agent(client, reconciliation["id"]) == []


def test_nothing_is_proposed_when_auto_matching_already_settled_it(client, clean_database) -> None:
    reconciliation = _reconciliation(client, closing="-100.00")
    _bank_line(clean_database, on="2026-04-10", amount="-100.00", description="AWS")
    _book_line(clean_database, number="JE-A", on="2026-04-10", amount="100.00",
               description="AWS")
    clean_database.commit()

    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/reconciliations/{reconciliation['id']}/auto-match",
        json={},
    )
    assert _run_agent(client, reconciliation["id"]) == []


def test_running_twice_does_not_duplicate_a_proposal(client, clean_database) -> None:
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)

    _run_agent(client, reconciliation["id"])
    assert len(_run_agent(client, reconciliation["id"])) == 1


def test_proposing_changes_nothing_on_its_own(client, clean_database) -> None:
    """The agent prepares and explains. It does not reconcile."""
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)
    _run_agent(client, reconciliation["id"])

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM amoeba.reconciliation_items")
        assert cursor.fetchone()[0] == 0


# ---------------------------------------------------------------------------
# Deciding
# ---------------------------------------------------------------------------


def test_approving_writes_the_match(client, clean_database) -> None:
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)
    proposal = _run_agent(client, reconciliation["id"])[0]

    approved = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve",
        json={},
    )
    assert approved.status_code == 200, approved.text

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM amoeba.reconciliation_items "
            "WHERE bank_transaction_id IS NOT NULL AND journal_line_id IS NOT NULL"
        )
        assert cursor.fetchone()[0] == 1


def test_approving_names_the_person_who_did_it(client, clean_database) -> None:
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)
    proposal = _run_agent(client, reconciliation["id"])[0]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve", json={}
    )

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT decided_by_user_id FROM amoeba.accounting_proposals WHERE id = %s",
            (proposal["id"],),
        )
        assert cursor.fetchone()[0] == PROFILE_ID


def test_rejecting_leaves_the_lines_unmatched(client, clean_database) -> None:
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)
    proposal = _run_agent(client, reconciliation["id"])[0]

    rejected = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/reject",
        json={"note": "That is the milk, not AWS"},
    )
    assert rejected.status_code == 200, rejected.text

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM amoeba.reconciliation_items")
        assert cursor.fetchone()[0] == 0


def test_a_match_proposal_is_immutable(client, clean_database) -> None:
    import psycopg2

    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)
    proposal = _run_agent(client, reconciliation["id"])[0]

    with clean_database.cursor() as cursor:
        with pytest.raises(psycopg2.errors.RaiseException):
            cursor.execute(
                "UPDATE amoeba.accounting_proposals SET rationale = 'rewritten' WHERE id = %s",
                (proposal["id"],),
            )
    clean_database.rollback()


def test_the_hold_is_resolved_once_the_match_is_made(client, clean_database) -> None:
    reconciliation = _reconciliation(client)
    _ambiguous_pair(clean_database)
    proposal = _run_agent(client, reconciliation["id"])[0]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve", json={}
    )

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT status FROM amoeba.accounting_review_items "
            "WHERE reason_code = 'unmatched_bank_line'"
        )
        assert cursor.fetchone()[0] == "resolved"


def test_a_closed_reconciliation_is_not_proposed_against(client, clean_database) -> None:
    """Nothing may change what has been attested to without an explicit reopen."""
    reconciliation = _reconciliation(client, closing="0.00")
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/reconciliations/{reconciliation['id']}/close",
        json={},
    )
    _ambiguous_pair(clean_database)

    response = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/reconciliations/{reconciliation['id']}/propose-matches",
        json={},
    )
    assert response.status_code == 409, response.text
