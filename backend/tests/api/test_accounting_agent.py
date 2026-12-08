"""The accounting agent proposes; people decide; rules earn autonomy.

The invariant under test is the one the handoff records as a standing rule:
agents prepare and explain, humans approve. Every posting must trace to a
person — either they approved the item, or they promoted the rule that handled
it. Nothing here lets the agent act on its own authority.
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
from amoeba_api.services import accounting_agent
from amoeba_api.services.accounting_types import LedgerAccountType, normal_balance_for


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
PROFILE_ID = UUID("40000000-0000-0000-0000-000000000004")
AUTH_USER_ID = UUID("50000000-0000-0000-0000-000000000005")
VENDOR_ID = UUID("30000000-0000-0000-0000-000000000001")
OTHER_VENDOR_ID = UUID("30000000-0000-0000-0000-000000000009")

AP_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000001")
EXPENSE_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000002")
INPUT_TAX_ACCOUNT_ID = UUID("60000000-0000-0000-0000-000000000021")
PURCHASE_JOURNAL_ID = UUID("70000000-0000-0000-0000-000000000001")
CODE_FULL = UUID("90000000-0000-0000-0000-000000000001")

BILL_DATE = "2026-03-10"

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
            for key in ("vendor_bills.write", "accounting.write"):
                cursor.execute(
                    """
                    INSERT INTO amoeba.permissions (
                        permission_key, module_key, description, risk_level
                    ) VALUES (%s, 'accounting', %s, 'medium')
                    """,
                    (key, f"Manage {key}"),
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
                """,
                (UAT_ID, role_id),
            )
            for party_id, name in (
                (VENDOR_ID, "Acme Supplies"),
                (OTHER_VENDOR_ID, "Untouched Vendor"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                    VALUES (%s, %s, 'organization', %s)
                    """,
                    (party_id, UAT_ID, name),
                )
                cursor.execute(
                    """
                    INSERT INTO amoeba.party_roles (business_id, party_id, role_key)
                    VALUES (%s, %s, 'vendor')
                    """,
                    (UAT_ID, party_id),
                )
            for account_id, code, name, account_type in (
                (AP_ACCOUNT_ID, "2000", "Accounts Payable", LedgerAccountType.LIABILITY_PAYABLE),
                (EXPENSE_ACCOUNT_ID, "6000", "Operating Expenses", LedgerAccountType.EXPENSE),
                (INPUT_TAX_ACCOUNT_ID, "1300", "Input Tax", LedgerAccountType.ASSET_CURRENT),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.ledger_accounts (
                        id, business_id, account_code, name, account_type, normal_balance
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (account_id, UAT_ID, code, name, str(account_type), normal_balance_for(account_type)),
                )
            cursor.execute(
                """
                INSERT INTO amoeba.accounting_journals (
                    id, business_id, journal_code, name, journal_type
                ) VALUES (%s, %s, 'PUR', 'Purchases', 'purchase')
                """,
                (PURCHASE_JOURNAL_ID, UAT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.tax_codes (
                    id, business_id, tax_code, name, tax_type, direction,
                    recoverability_percent, input_tax_account_id
                ) VALUES (%s, %s, 'VAT-20', 'VAT-20', 'purchase', 'input', 100, %s)
                """,
                (CODE_FULL, UAT_ID, INPUT_TAX_ACCOUNT_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.tax_rates (
                    business_id, tax_code_id, name, rate, price_included, effective_from
                ) VALUES (%s, %s, 'standard', 0.20, false, '2026-01-01')
                """,
                (UAT_ID, CODE_FULL),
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
# Helpers
# ---------------------------------------------------------------------------


def _bill(client, *, tax_code_id: UUID | None, vendor_id: UUID = VENDOR_ID, amount="100") -> dict:
    line = {
        "description": "Widgets",
        "quantity": "1",
        "unit_price": amount,
        "expense_account_id": str(EXPENSE_ACCOUNT_ID),
    }
    if tax_code_id:
        line["tax_code_id"] = str(tax_code_id)
    r = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills",
        json={"vendor_id": str(vendor_id), "bill_date": BILL_DATE, "lines": [line]},
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _post(client, bill: dict) -> dict:
    r = client.post(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}/post",
        json={"expected_version": bill["version"]},
    )
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _hold_a_bill(client) -> dict:
    """A bill held because its line has no tax code, with history to learn from."""
    coded = _bill(client, tax_code_id=CODE_FULL)
    _post(client, coded)
    untaxed = _bill(client, tax_code_id=None)
    # A line with no tax code posts fine; force a hold by locking the period.
    return untaxed


def _run_agent(client) -> list[dict]:
    r = client.post(f"/v1/businesses/{UAT_ID}/accounting/agent/run", json={})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _make_no_tax_code_hold(client, clean_database, *, vendor_id=VENDOR_ID) -> dict:
    """Hold a bill on `no_tax_code` directly.

    Posting an untaxed line is legitimate, so the hold is seeded rather than
    provoked — the agent's behaviour is what is under test here, not the
    posting path that produces holds (covered in test_vendor_bill_tax.py).
    """
    bill = _bill(client, tax_code_id=None, vendor_id=vendor_id)
    with clean_database.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO amoeba.accounting_review_items (
                business_id, source_type, source_id, reason_code, detail
            ) VALUES (%s, 'vendor_bill', %s, 'no_tax_code', 'No tax code on this line.')
            """,
            (UAT_ID, bill["id"]),
        )
    clean_database.commit()
    return bill


def _history(client, *, times: int) -> None:
    """Give the vendor a coded, posted history for the agent to learn from."""
    for _ in range(times):
        _post(client, _bill(client, tax_code_id=CODE_FULL))


# ---------------------------------------------------------------------------
# The agent proposes
# ---------------------------------------------------------------------------


def test_the_agent_proposes_a_tax_code_from_the_vendors_history(client, clean_database) -> None:
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)

    proposals = _run_agent(client)

    assert len(proposals) == 1
    proposal = proposals[0]
    assert proposal["action"] == "assign_tax_code"
    assert proposal["status"] == "pending"
    assert proposal["parameters"]["tax_code_id"] == str(CODE_FULL)


def test_a_proposal_carries_a_preview_of_what_it_would_post(client, clean_database) -> None:
    """A person approves an outcome, not an intention."""
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)

    proposal = _run_agent(client)[0]

    preview = proposal["preview"]
    assert preview["tax_code"] == "VAT-20"
    assert preview["tax_amount"] == "20.00"
    assert preview["journal_lines"][0]["debit"] == "20.00"
    assert preview["tax_transaction"]["direction"] == "input"


def test_the_rationale_cites_the_evidence(client, clean_database) -> None:
    _history(client, times=3)
    _make_no_tax_code_hold(client, clean_database)

    proposal = _run_agent(client)[0]

    assert "VAT-20" in proposal["rationale"]
    assert "3" in proposal["rationale"]


def test_the_agent_stays_silent_when_it_has_no_evidence(client, clean_database) -> None:
    """A vendor with no coded history gets no guess."""
    _make_no_tax_code_hold(client, clean_database, vendor_id=OTHER_VENDOR_ID)

    assert _run_agent(client) == []


def test_the_agent_proposes_nothing_for_a_tax_configuration_defect(client, clean_database) -> None:
    """Agents may not change tax configuration, so there is nothing to propose."""
    bill = _bill(client, tax_code_id=None)
    with clean_database.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO amoeba.accounting_review_items (
                business_id, source_type, source_id, reason_code, detail
            ) VALUES (%s, 'vendor_bill', %s, 'ambiguous_rate', 'Two rates claim this date.')
            """,
            (UAT_ID, bill["id"]),
        )
    clean_database.commit()

    assert _run_agent(client) == []


def test_running_the_agent_twice_does_not_duplicate_a_proposal(client, clean_database) -> None:
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)

    _run_agent(client)
    second = _run_agent(client)

    assert len(second) == 1


# ---------------------------------------------------------------------------
# The agent never acts alone
# ---------------------------------------------------------------------------


def test_running_the_agent_changes_nothing_on_its_own(client, clean_database) -> None:
    """Proposing must not touch the document or the ledger."""
    _history(client, times=2)
    bill = _make_no_tax_code_hold(client, clean_database)

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM amoeba.journal_entries")
        entries_before = cursor.fetchone()[0]

    _run_agent(client)

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM amoeba.journal_entries")
        assert cursor.fetchone()[0] == entries_before
        cursor.execute(
            "SELECT tax_code_id FROM amoeba.vendor_bill_lines WHERE vendor_bill_id = %s",
            (bill["id"],),
        )
        assert cursor.fetchone()[0] is None, "the agent must not edit the bill"


def test_approving_applies_the_fix_and_clears_the_hold(client, clean_database) -> None:
    _history(client, times=2)
    bill = _make_no_tax_code_hold(client, clean_database)
    proposal = _run_agent(client)[0]

    r = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve",
        json={"note": "Looks right"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "applied"

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT tax_code_id FROM amoeba.vendor_bill_lines WHERE vendor_bill_id = %s",
            (bill["id"],),
        )
        assert cursor.fetchone()[0] == CODE_FULL
        cursor.execute(
            "SELECT status FROM amoeba.accounting_review_items WHERE source_id = %s",
            (bill["id"],),
        )
        assert cursor.fetchone()[0] == "resolved"


def test_an_approval_records_who_made_it(client, clean_database) -> None:
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)
    proposal = _run_agent(client)[0]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve", json={}
    )

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT decided_by_user_id FROM amoeba.accounting_proposals WHERE id = %s",
            (proposal["id"],),
        )
        assert cursor.fetchone()[0] == PROFILE_ID


def test_rejecting_leaves_the_document_untouched(client, clean_database) -> None:
    _history(client, times=2)
    bill = _make_no_tax_code_hold(client, clean_database)
    proposal = _run_agent(client)[0]

    r = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/reject",
        json={"note": "Wrong code for this one"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "rejected"

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT tax_code_id FROM amoeba.vendor_bill_lines WHERE vendor_bill_id = %s",
            (bill["id"],),
        )
        assert cursor.fetchone()[0] is None
        cursor.execute(
            "SELECT status FROM amoeba.accounting_review_items WHERE source_id = %s",
            (bill["id"],),
        )
        assert cursor.fetchone()[0] == "open", "a rejection leaves the hold standing"


def test_a_decided_proposal_cannot_be_decided_again(client, clean_database) -> None:
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)
    proposal = _run_agent(client)[0]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve", json={}
    )

    again = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve", json={}
    )
    assert again.status_code == 409, again.text
    assert again.json()["type"].endswith("/proposal-already-decided")


def test_a_proposal_is_immutable_at_the_database(client, clean_database) -> None:
    """Correcting a proposal means superseding it, never rewriting it."""
    import psycopg2

    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)
    proposal = _run_agent(client)[0]

    with clean_database.cursor() as cursor:
        with pytest.raises(psycopg2.errors.RaiseException):
            cursor.execute(
                "UPDATE amoeba.accounting_proposals SET rationale = 'rewritten' WHERE id = %s",
                (proposal["id"],),
            )
    clean_database.rollback()


def test_an_expired_proposal_cannot_be_approved(client, clean_database) -> None:
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)
    proposal = _run_agent(client)[0]

    with clean_database.cursor() as cursor:
        cursor.execute(
            "UPDATE amoeba.accounting_proposals SET expires_at = now() - interval '1 day' "
            "WHERE id = %s",
            (proposal["id"],),
        )
    clean_database.commit()

    r = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve", json={}
    )
    assert r.status_code == 409, r.text
    assert r.json()["type"].endswith("/proposal-expired")


def test_a_proposal_goes_stale_when_the_document_changes(client, clean_database) -> None:
    """The agent reasoned about a version that no longer exists."""
    _history(client, times=2)
    bill = _make_no_tax_code_hold(client, clean_database)
    proposal = _run_agent(client)[0]

    edit = client.patch(
        f"/v1/businesses/{UAT_ID}/vendor-bills/{bill['id']}",
        json={"expected_version": bill["version"], "vendor_reference": "changed"},
    )
    assert edit.status_code == 200, edit.text

    r = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve", json={}
    )
    assert r.status_code == 409, r.text
    assert r.json()["type"].endswith("/proposal-stale")


# ---------------------------------------------------------------------------
# Earning autonomy
# ---------------------------------------------------------------------------


def _approve_n_times(client, clean_database, *, times: int) -> None:
    for _ in range(times):
        _make_no_tax_code_hold(client, clean_database)
        pending = _run_agent(client)
        for proposal in pending:
            client.post(
                f"/v1/businesses/{UAT_ID}/accounting/proposals/{proposal['id']}/approve",
                json={},
            )


def test_no_promotion_is_offered_before_the_threshold(client, clean_database) -> None:
    _history(client, times=2)
    _approve_n_times(client, clean_database, times=2)

    r = client.get(f"/v1/businesses/{UAT_ID}/accounting/rules/candidates")
    assert r.status_code == 200, r.text
    assert r.json()["data"] == []


def test_a_repeatedly_approved_pattern_becomes_a_candidate(client, clean_database) -> None:
    _history(client, times=2)
    _approve_n_times(client, clean_database, times=accounting_agent.PROMOTION_THRESHOLD)

    candidates = client.get(f"/v1/businesses/{UAT_ID}/accounting/rules/candidates").json()["data"]

    assert len(candidates) == 1
    assert candidates[0]["approvals"] >= accounting_agent.PROMOTION_THRESHOLD
    assert candidates[0]["action"] == "assign_tax_code"


def test_a_candidate_is_not_a_rule_until_a_person_promotes_it(client, clean_database) -> None:
    """Reaching the threshold is the agent asking, not the agent deciding."""
    _history(client, times=2)
    _approve_n_times(client, clean_database, times=accounting_agent.PROMOTION_THRESHOLD)

    rules = client.get(f"/v1/businesses/{UAT_ID}/accounting/rules").json()["data"]
    assert rules == []


def test_promoting_records_who_authorised_the_delegation(client, clean_database) -> None:
    _history(client, times=2)
    _approve_n_times(client, clean_database, times=accounting_agent.PROMOTION_THRESHOLD)
    candidate = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/rules/candidates"
    ).json()["data"][0]

    r = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/rules",
        json={"pattern_key": candidate["pattern_key"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["active"] is True

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT promoted_by_user_id FROM amoeba.accounting_rules")
        assert cursor.fetchone()[0] == PROFILE_ID


def test_a_promoted_rule_resolves_the_next_one_automatically(client, clean_database) -> None:
    _history(client, times=2)
    _approve_n_times(client, clean_database, times=accounting_agent.PROMOTION_THRESHOLD)
    candidate = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/rules/candidates"
    ).json()["data"][0]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/rules",
        json={"pattern_key": candidate["pattern_key"]},
    )

    bill = _make_no_tax_code_hold(client, clean_database)
    _run_agent(client)

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT tax_code_id FROM amoeba.vendor_bill_lines WHERE vendor_bill_id = %s",
            (bill["id"],),
        )
        assert cursor.fetchone()[0] == CODE_FULL, "the rule should have handled it"
        cursor.execute(
            "SELECT status FROM amoeba.accounting_review_items WHERE source_id = %s",
            (bill["id"],),
        )
        assert cursor.fetchone()[0] == "resolved"


def test_an_auto_applied_fix_still_names_the_person_who_authorised_it(client, clean_database) -> None:
    """Autonomy is delegated, never self-granted. The audit trail must show that."""
    _history(client, times=2)
    _approve_n_times(client, clean_database, times=accounting_agent.PROMOTION_THRESHOLD)
    candidate = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/rules/candidates"
    ).json()["data"][0]
    client.post(
        f"/v1/businesses/{UAT_ID}/accounting/rules",
        json={"pattern_key": candidate["pattern_key"]},
    )

    _make_no_tax_code_hold(client, clean_database)
    _run_agent(client)

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT origin, decided_by_user_id, rule_id FROM amoeba.accounting_proposals "
            "WHERE origin = 'rule' ORDER BY created_at DESC LIMIT 1"
        )
        origin, decided_by, rule_id = cursor.fetchone()
    assert origin == "rule"
    assert decided_by == PROFILE_ID
    assert rule_id is not None


def test_revoking_a_rule_stops_the_automation(client, clean_database) -> None:
    _history(client, times=2)
    _approve_n_times(client, clean_database, times=accounting_agent.PROMOTION_THRESHOLD)
    candidate = client.get(
        f"/v1/businesses/{UAT_ID}/accounting/rules/candidates"
    ).json()["data"][0]
    rule = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/rules",
        json={"pattern_key": candidate["pattern_key"]},
    ).json()["data"]

    revoked = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/rules/{rule['id']}/revoke", json={}
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["data"]["active"] is False

    bill = _make_no_tax_code_hold(client, clean_database)
    _run_agent(client)

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT tax_code_id FROM amoeba.vendor_bill_lines WHERE vendor_bill_id = %s",
            (bill["id"],),
        )
        assert cursor.fetchone()[0] is None, "a revoked rule must not act"


def test_a_pattern_cannot_be_promoted_without_the_evidence(client) -> None:
    r = client.post(
        f"/v1/businesses/{UAT_ID}/accounting/rules",
        json={"pattern_key": "no_tax_code:vendor_bill:made-up"},
    )
    assert r.status_code == 422, r.text
    assert r.json()["type"].endswith("/pattern-not-promotable")


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def test_the_idempotency_key_changes_with_the_document_version() -> None:
    """Re-diagnosing an edited document is a genuinely new question."""
    common = dict(
        source_type="vendor_bill",
        source_id=UUID("11111111-1111-1111-1111-111111111111"),
        reason_code="no_tax_code",
        action="assign_tax_code",
    )
    assert accounting_agent.build_idempotency_key(
        **common, source_version=1
    ) != accounting_agent.build_idempotency_key(**common, source_version=2)


def test_a_pattern_key_is_scoped_to_its_discriminator() -> None:
    """A rule for one vendor must not answer for another."""
    a = accounting_agent.pattern_key_for(
        reason_code="no_tax_code", source_type="vendor_bill", discriminator="vendor-a"
    )
    b = accounting_agent.pattern_key_for(
        reason_code="no_tax_code", source_type="vendor_bill", discriminator="vendor-b"
    )
    assert a != b


# ---------------------------------------------------------------------------
# The preview is read by a person, so it has to read like money
# ---------------------------------------------------------------------------


def test_the_preview_shows_currency_not_ledger_precision(client, clean_database) -> None:
    """Ledger columns are numeric(20,6); "320.000000" reads as unfinished."""
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)

    preview = _run_agent(client)[0]["preview"]

    assert preview["taxable_amount"] == "100.00"
    assert preview["tax_amount"] == "20.00"
    assert preview["tax_transaction"]["recoverable_amount"] == "20.00"
    for line in preview["journal_lines"]:
        assert line["debit"].count(".") == 1
        assert len(line["debit"].split(".")[1]) == 2


def test_the_preview_names_the_account_rather_than_its_uuid(client, clean_database) -> None:
    """A truncated uuid tells an approver nothing about where this posts."""
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)

    line = _run_agent(client)[0]["preview"]["journal_lines"][0]

    assert line["account_code"] == "1300"
    assert line["account_name"] == "Input Tax"


def test_the_rationale_quotes_the_same_figures_as_the_preview(client, clean_database) -> None:
    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)

    proposal = _run_agent(client)[0]

    assert proposal["preview"]["tax_amount"] in proposal["rationale"]
    assert proposal["preview"]["taxable_amount"] in proposal["rationale"]


def test_the_preview_omits_a_zero_recoverable_line(client, clean_database) -> None:
    """US sales tax reclaims nothing, so there is no recoverable line to show.

    Emitting it anyway produced a row reading "Unassigned / Input tax
    recoverable / 0.00" — an account that does not exist, holding no money.
    """
    with clean_database.cursor() as cursor:
        cursor.execute(
            "UPDATE amoeba.tax_codes SET recoverability_percent = 0, "
            "input_tax_account_id = NULL WHERE business_id = %s",
            (UAT_ID,),
        )
    clean_database.commit()

    _history(client, times=2)
    _make_no_tax_code_hold(client, clean_database)

    lines = _run_agent(client)[0]["preview"]["journal_lines"]

    assert all(line["debit"] != "0.00" for line in lines), lines
    assert all(line["account_id"] is not None for line in lines), lines
    assert len(lines) == 1
    assert lines[0]["debit"] == "20.00", "the whole tax is a cost"
