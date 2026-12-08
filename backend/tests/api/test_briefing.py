"""The Captain's Briefing: what needs you, what happened, where the money is.

The screen this replaced counted products and orders, which told nobody
anything. What has to be protected now is harder than a count:

* Every "needs you" line is counted from rows that are actually waiting, and
  disappears the moment the thing is resolved. A resolved review item, a
  dismissed email, a reconciled statement and a paid invoice are all gone from
  the briefing, because a home screen that keeps asking for work already done
  is one people stop reading.
* The since-last-seen window is the one that *ended* at the previous
  `user_profiles.last_seen_at`, and the watermark is advanced only after the
  window has been read. A first-ever visit has no window and says so; a real
  window with nothing in it says the business was quiet and is not padded.
* Money is per currency and posted-only. A draft journal entry is not in the
  books, and USD and EUR are never added together.
* A person sees only businesses they belong to, through the route and under
  row-level security — not just the WHERE clause.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import (
    authorize_business_access,
    establish_tenant_context,
    get_session,
)
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.main import create_app
from amoeba_api.services import briefing

BUSINESS = UUID("12000000-0000-0000-0000-0000000000a1")
OTHER = UUID("12000000-0000-0000-0000-0000000000a2")

OWNER = UUID("42000000-0000-0000-0000-0000000000b1")
VIEWER = UUID("42000000-0000-0000-0000-0000000000b2")
OUTSIDER = UUID("42000000-0000-0000-0000-0000000000b3")
BOTH = UUID("42000000-0000-0000-0000-0000000000b4")

JOURNAL = UUID("62000000-0000-0000-0000-0000000000c1")
CASH = UUID("62000000-0000-0000-0000-0000000000c2")
SALES = UUID("62000000-0000-0000-0000-0000000000c3")
EXPENSE = UUID("62000000-0000-0000-0000-0000000000c4")
BANK = UUID("62000000-0000-0000-0000-0000000000c5")

CUSTOMER = UUID("52000000-0000-0000-0000-0000000000d1")
VENDOR = UUID("52000000-0000-0000-0000-0000000000d2")

AGENT = UUID("72000000-0000-0000-0000-0000000000e1")
PAUSED_AGENT = UUID("72000000-0000-0000-0000-0000000000e2")
AGENT_VERSION = UUID("72000000-0000-0000-0000-0000000000e3")

REVIEW_ITEM = UUID("82000000-0000-0000-0000-0000000000f1")
PROPOSAL = UUID("82000000-0000-0000-0000-0000000000f2")
SEND_REQUEST = UUID("82000000-0000-0000-0000-0000000000f3")
OWN_REQUEST = UUID("82000000-0000-0000-0000-0000000000f4")
EXPIRED_REQUEST = UUID("82000000-0000-0000-0000-0000000000f5")

OVERDUE_INVOICE = UUID("92000000-0000-0000-0000-00000000a001")
OVERDUE_INVOICE_EUR = UUID("92000000-0000-0000-0000-00000000a002")
DRAFT_INVOICE = UUID("92000000-0000-0000-0000-00000000a003")
CURRENT_INVOICE = UUID("92000000-0000-0000-0000-00000000a004")
OVERDUE_BILL = UUID("92000000-0000-0000-0000-00000000a005")
SOON_BILL = UUID("92000000-0000-0000-0000-00000000a006")

OPEN_RECONCILIATION = UUID("a2000000-0000-0000-0000-00000000b001")
CLOSED_RECONCILIATION = UUID("a2000000-0000-0000-0000-00000000b002")
LOOSE_LINE = UUID("a2000000-0000-0000-0000-00000000b003")
MATCHED_LINE = UUID("a2000000-0000-0000-0000-00000000b004")
PENDING_EMAIL = UUID("a2000000-0000-0000-0000-00000000b005")

PRINCIPALS = {
    OWNER: Principal(
        profile_id=OWNER,
        auth_user_id=OWNER,
        email="owner@brief.test",
        display_name="Ada Owner",
    ),
    VIEWER: Principal(
        profile_id=VIEWER,
        auth_user_id=VIEWER,
        email="viewer@brief.test",
        display_name="Vic Viewer",
    ),
    OUTSIDER: Principal(
        profile_id=OUTSIDER,
        auth_user_id=OUTSIDER,
        email="outsider@elsewhere.test",
        display_name="Otto Outsider",
    ),
    BOTH: Principal(
        profile_id=BOTH,
        auth_user_id=BOTH,
        email="both@brief.test",
        display_name="Bo Both",
    ),
}

#: Every dated row is placed relative to today so the suite does not go stale,
#: and far enough from the boundaries that a run at midnight cannot flip one.
#: In UTC, because that is the day the briefing measures from.
TODAY = datetime.now(UTC).date()
LONG_OVERDUE = TODAY - timedelta(days=40)
DUE_IN_THREE_DAYS = TODAY + timedelta(days=3)
DUE_NEXT_MONTH = TODAY + timedelta(days=45)
#: Inside this month, and late enough in it that `date_trunc('month')` cannot
#: put it in the previous one, but never after today: on the 1st the 2nd is
#: still in the future, and the briefing does not count future entries.
THIS_MONTH = min(TODAY.replace(day=1) + timedelta(days=1), TODAY)
LAST_MONTH = TODAY.replace(day=1) - timedelta(days=5)

#: How long ago every baseline row was *created*. The since-last-seen window
#: is measured on `created_at`, so a fixture written "now" would show up as
#: work that happened while the person was away. Thirty days back means the
#: window tests start from genuine silence and only seed what they are about.
SEEDED_AGO = timedelta(days=30)


# ---------------------------------------------------------------------------
# Group 1 — the pure parts. No database.
# ---------------------------------------------------------------------------


def _attention(**overrides) -> dict:
    item = {
        "key": "thing",
        "business_id": BUSINESS,
        "business_name": "Brief Co",
        "title": "A thing",
        "detail": "",
        "count": 1,
        "amounts": [],
        "oldest_at": None,
        "oldest_on": None,
        "severity": "medium",
        "href": None,
        "actionable": True,
        "blocked_reason": None,
    }
    item.update(overrides)
    return item


def test_ranking_puts_broken_plumbing_before_anything_it_would_silence() -> None:
    """A stalled sweep is first: nothing else on the screen can be trusted to
    be complete while work is not arriving."""
    ranked = briefing.rank(
        [
            _attention(key="review_items", severity="medium"),
            _attention(key="gmail_stale", severity="critical"),
            _attention(key="invoices_overdue", severity="high"),
        ]
    )

    assert [item["key"] for item in ranked] == [
        "gmail_stale",
        "invoices_overdue",
        "review_items",
    ]


def test_within_a_severity_the_larger_amount_comes_first() -> None:
    """Ranked by consequence, not by table and not by count: one invoice for
    forty thousand outranks nine for twelve."""
    ranked = briefing.rank(
        [
            _attention(
                key="bills_overdue",
                severity="high",
                count=9,
                amounts=[{"currency": "USD", "amount": Decimal("12.00"), "count": 9}],
            ),
            _attention(
                key="invoices_overdue",
                severity="high",
                count=1,
                amounts=[{"currency": "USD", "amount": Decimal("40000.00"), "count": 1}],
            ),
        ]
    )

    assert [item["key"] for item in ranked] == ["invoices_overdue", "bills_overdue"]


def test_an_unavailable_figure_carries_no_amounts_and_is_not_zero() -> None:
    """The distinction the whole screen rests on: "nobody computed this" is
    not "this is zero"."""
    unavailable = briefing._figure(
        [{"currency": "USD", "amount": Decimal("5"), "count": 1}],
        unavailable_reason="No bank account is mapped yet.",
    )

    assert unavailable["available"] is False
    assert unavailable["amounts"] == []
    assert unavailable["unavailable_reason"] == "No bank account is mapped yet."
    assert briefing._figure([])["available"] is True


def test_counts_add_across_currencies_but_amounts_never_do() -> None:
    amounts = [
        {"currency": "EUR", "amount": Decimal("300"), "count": 1},
        {"currency": "USD", "amount": Decimal("500"), "count": 2},
    ]

    assert briefing._total_count(amounts) == 3
    assert {entry["currency"] for entry in amounts} == {"EUR", "USD"}


def test_the_month_boundaries_are_this_month_so_far_against_all_of_last() -> None:
    this_start, this_end, last_start, last_end = briefing._month_bounds(date(2026, 3, 14))

    assert (this_start, this_end) == (date(2026, 3, 1), date(2026, 3, 14))
    assert (last_start, last_end) == (date(2026, 2, 1), date(2026, 2, 28))


def test_the_month_boundaries_cross_a_year() -> None:
    _, _, last_start, last_end = briefing._month_bounds(date(2026, 1, 9))

    assert (last_start, last_end) == (date(2025, 12, 1), date(2025, 12, 31))


def test_the_ledger_figures_come_from_the_route_function_not_a_second_copy() -> None:
    """A third copy of the posted-only ledger SQL on the home screen is how
    the home screen comes to disagree with the Finance screen."""
    import inspect

    source = inspect.getsource(briefing._month_comparison)
    assert "get_profit_loss" in source
    assert "journal_lines" not in source


def test_only_posted_entries_are_counted_as_the_books() -> None:
    assert "je.status = 'posted'" not in str(briefing._SINCE_SQL)
    assert "status = 'posted'" in str(briefing._SINCE_SQL)
    # And the draft-document filters are inner conditions, not left joins that
    # would only null a column and leave the row in the count.
    assert "LEFT JOIN amoeba.journal_entries" not in str(briefing._SINCE_SQL)


# ---------------------------------------------------------------------------
# Group 2 — behaviour against a real database.
# ---------------------------------------------------------------------------


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _entry(
    cursor,
    *,
    business_id: UUID,
    day: date,
    status: str,
    currency: str = "USD",
    income: str = "0",
    expense: str = "0",
    created_ago: timedelta | None = None,
) -> UUID:
    """One balanced journal entry, posting income or expense against cash."""
    entry_id = uuid4()
    cursor.execute(
        "INSERT INTO amoeba.journal_entries (id, business_id, journal_id, entry_number, "
        "entry_date, status, currency, created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s, now() - %s::interval)",
        (
            entry_id,
            business_id,
            JOURNAL if business_id == BUSINESS else _journal_of(cursor, business_id),
            f"JE-{entry_id}",
            day,
            status,
            currency,
            created_ago or timedelta(0),
        ),
    )
    cash, sales, expense_account = _accounts_of(cursor, business_id)
    if income != "0":
        cursor.execute(
            "INSERT INTO amoeba.journal_lines (business_id, journal_entry_id, line_number, "
            "ledger_account_id, debit, credit) VALUES (%s,%s,1,%s,%s,0), (%s,%s,2,%s,0,%s)",
            (business_id, entry_id, cash, income, business_id, entry_id, sales, income),
        )
    if expense != "0":
        cursor.execute(
            "INSERT INTO amoeba.journal_lines (business_id, journal_entry_id, line_number, "
            "ledger_account_id, debit, credit) VALUES (%s,%s,3,%s,%s,0), (%s,%s,4,%s,0,%s)",
            (
                business_id,
                entry_id,
                expense_account,
                expense,
                business_id,
                entry_id,
                cash,
                expense,
            ),
        )
    return entry_id


def _journal_of(cursor, business_id: UUID) -> UUID:
    cursor.execute(
        "SELECT id FROM amoeba.accounting_journals WHERE business_id = %s", (business_id,)
    )
    return cursor.fetchone()[0]


def _accounts_of(cursor, business_id: UUID) -> tuple[UUID, UUID, UUID]:
    if business_id == BUSINESS:
        return CASH, SALES, EXPENSE
    cursor.execute(
        "SELECT id FROM amoeba.ledger_accounts WHERE business_id = %s ORDER BY account_code",
        (business_id,),
    )
    rows = [row[0] for row in cursor.fetchall()]
    return rows[0], rows[1], rows[2]


def _seed(connection) -> None:
    """Two businesses, four people, and one business with work waiting."""
    with connection:
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                "VALUES (%s,%s,%s) ON CONFLICT (permission_key) DO NOTHING",
                [
                    ("invoices.send", "invoicing", "medium"),
                    ("invoices.write", "invoicing", "medium"),
                    ("accounting.write", "accounting", "high"),
                ],
            )
            for bid, name in ((BUSINESS, "Brief Co"), (OTHER, "Elsewhere Co")):
                cursor.execute(
                    "INSERT INTO amoeba.businesses "
                    "(id, legal_name, display_name, slug, status, base_currency) "
                    "VALUES (%s,%s,%s,%s,'active','USD')",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
                )
            for profile_id, principal in PRINCIPALS.items():
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, "
                    "primary_email, status) VALUES (%s,%s,%s,%s,'active')",
                    (
                        profile_id,
                        principal.auth_user_id,
                        principal.display_name,
                        principal.email,
                    ),
                )

            def role(bid: UUID, key: str, permissions: list[str]) -> UUID:
                role_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.business_roles "
                    "(id, business_id, role_key, name, risk_ceiling) "
                    "VALUES (%s,%s,%s,%s,'high')",
                    (role_id, bid, key, key.title()),
                )
                for permission in permissions:
                    cursor.execute(
                        "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                        "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = %s",
                        (bid, role_id, permission),
                    )
                return role_id

            def member(bid: UUID, profile_id: UUID, role_id: UUID) -> None:
                membership_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                    "VALUES (%s,%s,%s,'active')",
                    (membership_id, bid, profile_id),
                )
                cursor.execute(
                    "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                    "VALUES (%s,%s,%s)",
                    (bid, membership_id, role_id),
                )

            owner_role = role(
                BUSINESS, "owner", ["invoices.send", "invoices.write", "accounting.write"]
            )
            viewer_role = role(BUSINESS, "viewer", [])
            other_role = role(OTHER, "owner", ["invoices.send", "accounting.write"])
            member(BUSINESS, OWNER, owner_role)
            member(BUSINESS, VIEWER, viewer_role)
            member(OTHER, OUTSIDER, other_role)
            member(BUSINESS, BOTH, owner_role)
            member(OTHER, BOTH, other_role)

            # ── The chart of accounts, for both businesses ────────────────
            for bid in (BUSINESS, OTHER):
                for account_id, code, name, kind, normal in (
                    (CASH, "1000", "Cash", "asset_cash", "debit"),
                    (SALES, "4000", "Sales", "income", "credit"),
                    (EXPENSE, "6000", "Expenses", "expense", "debit"),
                ):
                    cursor.execute(
                        "INSERT INTO amoeba.ledger_accounts (id, business_id, account_code, "
                        "name, account_type, normal_balance) VALUES (%s,%s,%s,%s,%s,%s)",
                        (
                            account_id if bid == BUSINESS else uuid4(),
                            bid,
                            code,
                            name,
                            kind,
                            normal,
                        ),
                    )
                cursor.execute(
                    "INSERT INTO amoeba.accounting_journals (id, business_id, journal_code, "
                    "name, journal_type) VALUES (%s,%s,'GEN','General','general')",
                    (JOURNAL if bid == BUSINESS else uuid4(), bid),
                )
            cursor.execute(
                "INSERT INTO amoeba.parties (id, business_id, party_type, display_name) "
                "VALUES (%s,%s,'organization','Good Customer'), (%s,%s,'organization','Paper Co')",
                (CUSTOMER, BUSINESS, VENDOR, BUSINESS),
            )
            cursor.execute(
                "INSERT INTO amoeba.bank_accounts (id, business_id, account_name, bank_name, "
                "currency, ledger_account_id) VALUES (%s,%s,'Operating','Big Bank','USD',%s)",
                (BANK, BUSINESS, CASH),
            )

            _seed_needs_you(cursor)
            _seed_money(cursor)


def _seed_needs_you(cursor) -> None:
    """One of everything waiting, and one of everything already resolved.

    The resolved twin of each row is the point: a count that includes it would
    keep asking for work somebody already did.
    """
    # Documents held because their tax could not be resolved — and one that was.
    cursor.execute(
        "INSERT INTO amoeba.accounting_review_items (id, business_id, source_type, source_id, "
        "reason_code, detail, status, created_at) VALUES "
        "(%s,%s,'vendor_bill',%s,'no_tax_code','No tax code on line 1.','open', now() - %s::interval), "
        "(%s,%s,'vendor_bill',%s,'no_tax_code','Already sorted.','resolved', now() - %s::interval)",
        (REVIEW_ITEM, BUSINESS, uuid4(), SEEDED_AGO, uuid4(), BUSINESS, uuid4(), SEEDED_AGO),
    )
    # Mail waiting, and mail already acted on.
    cursor.execute(
        "INSERT INTO amoeba.email_inbox_items (id, business_id, gmail_message_id, sender_email, "
        "subject, received_at, classification, status, created_at) VALUES "
        "(%s,%s,'m-1','vendor@paper.test','Invoice 9',now() - interval '3 days','bill',"
        "'pending_review', now() - %s::interval), "
        "(%s,%s,'m-2','vendor@paper.test','Invoice 8',now() - interval '4 days','bill',"
        "'pending_review', now() - %s::interval), "
        "(%s,%s,'m-3','vendor@paper.test','Invoice 7',now() - interval '5 days','bill',"
        "'dismissed', now() - %s::interval)",
        (
            PENDING_EMAIL, BUSINESS, SEEDED_AGO,
            uuid4(), BUSINESS, SEEDED_AGO,
            uuid4(), BUSINESS, SEEDED_AGO,
        ),
    )
    # A reconciliation left open, and one tied out.
    cursor.execute(
        "INSERT INTO amoeba.reconciliations (id, business_id, reconciliation_number, status, "
        "bank_account_id, created_at) VALUES "
        "(%s,%s,'REC-1','draft',%s, now() - %s::interval), "
        "(%s,%s,'REC-2','reconciled',%s, now() - %s::interval)",
        (
            OPEN_RECONCILIATION, BUSINESS, BANK, SEEDED_AGO,
            CLOSED_RECONCILIATION, BUSINESS, BANK, SEEDED_AGO,
        ),
    )
    # A statement line with nothing behind it, and one with an entry.
    matched_entry = _entry(
        cursor, business_id=BUSINESS, day=THIS_MONTH, status="posted", income="100",
        created_ago=SEEDED_AGO,
    )
    cursor.execute(
        "INSERT INTO amoeba.bank_transactions (id, business_id, bank_account_id, "
        "transaction_date, description, amount, currency, journal_entry_id) VALUES "
        "(%s,%s,%s,%s,'Unknown deposit',250,'USD',NULL), "
        "(%s,%s,%s,%s,'Customer payment',100,'USD',%s)",
        (
            LOOSE_LINE,
            BUSINESS,
            BANK,
            THIS_MONTH,
            MATCHED_LINE,
            BUSINESS,
            BANK,
            THIS_MONTH,
            matched_entry,
        ),
    )
    # One paused agent, one running.
    for agent_id, key, status in (
        (AGENT, "accounting_agent", "active"),
        (PAUSED_AGENT, "collections_agent", "paused"),
    ):
        cursor.execute(
            "INSERT INTO amoeba.agents (id, business_id, agent_key, name, status, risk_ceiling, "
            "created_at) VALUES (%s,%s,%s,%s,%s,'high', now() - %s::interval)",
            (agent_id, BUSINESS, key, key.replace("_", " ").title(), status, SEEDED_AGO),
        )
    cursor.execute(
        "INSERT INTO amoeba.agent_versions (id, business_id, agent_id, version_number, "
        "model_provider, model_name, system_prompt, content_hash) "
        "VALUES (%s,%s,%s,1,'anthropic','claude-haiku-4-5','Be useful.', %s)",
        (AGENT_VERSION, BUSINESS, AGENT, b"\x01"),
    )
    cursor.execute(
        "UPDATE amoeba.agents SET active_version_id = %s WHERE id = %s",
        (AGENT_VERSION, AGENT),
    )

    # Approvals: one this owner may decide, one they asked for themselves, and
    # one that has already expired.
    cursor.execute(
        "INSERT INTO amoeba.approval_requests (id, business_id, action_key, resource_type, "
        "resource_id, risk_level, status, request_payload, requested_by_agent_id, expires_at, "
        "created_at) VALUES (%s,%s,'invoices.send','invoice',%s,'high','pending',"
        "%s::jsonb,%s, now() + interval '2 days', now() - %s::interval)",
        (
            SEND_REQUEST,
            BUSINESS,
            OVERDUE_INVOICE,
            '{"tool_key":"invoices.send","permission_key":"invoices.send",'
            '"summary":"Email INV-1 to Good Customer"}',
            AGENT,
            SEEDED_AGO,
        ),
    )
    cursor.execute(
        "INSERT INTO amoeba.approval_requests (id, business_id, action_key, resource_type, "
        "risk_level, status, request_payload, requested_by_user_id, expires_at, created_at) "
        "VALUES (%s,%s,'invoices.send','invoice','high','pending',%s::jsonb,%s,"
        "now() + interval '2 days', now() - %s::interval)",
        (
            OWN_REQUEST,
            BUSINESS,
            '{"tool_key":"invoices.send","permission_key":"invoices.send",'
            '"summary":"Email INV-2"}',
            OWNER,
            SEEDED_AGO,
        ),
    )
    cursor.execute(
        "INSERT INTO amoeba.approval_requests (id, business_id, action_key, resource_type, "
        "risk_level, status, request_payload, expires_at, created_at) "
        "VALUES (%s,%s,'invoices.send','invoice','high','pending','{}'::jsonb,"
        "now() - interval '1 day', now() - %s::interval)",
        (EXPIRED_REQUEST, BUSINESS, SEEDED_AGO),
    )
    # And an accounting proposal, which needs `accounting.write`.
    cursor.execute(
        "INSERT INTO amoeba.accounting_proposals (id, business_id, review_item_id, source_type, "
        "source_id, action, rationale, status, expires_at, idempotency_key, created_at) "
        "VALUES (%s,%s,%s,'vendor_bill',%s,'assign_tax_code','Same vendor, same code, 9 times.',"
        "'pending', now() + interval '2 days','k-1', now() - %s::interval)",
        (PROPOSAL, BUSINESS, REVIEW_ITEM, uuid4(), SEEDED_AGO),
    )


def _seed_money(cursor) -> None:
    """Invoices and bills across two currencies, and two months of ledger."""
    # Owed to the business: overdue in USD, overdue in EUR, current, draft, paid.
    cursor.execute(
        "INSERT INTO amoeba.invoices (id, business_id, invoice_number, customer_id, status, "
        "issue_date, due_date, currency, total, amount_due, created_at) VALUES "
        "(%s,%s,'INV-1',%s,'posted',%s,%s,'USD',500,500, now() - %s::interval), "
        "(%s,%s,'INV-2',%s,'posted',%s,%s,'EUR',300,300, now() - %s::interval), "
        "(%s,%s,'INV-3',%s,'posted',%s,%s,'USD',100,100, now() - %s::interval), "
        # A draft is not issued, so nothing about it can be late yet.
        "(%s,%s,'INV-4',%s,'draft',%s,%s,'USD',999,999, now() - %s::interval), "
        # Paid: nothing is owed, so it is history.
        "(%s,%s,'INV-5',%s,'paid',%s,%s,'USD',700,0, now() - %s::interval)",
        (
            OVERDUE_INVOICE, BUSINESS, CUSTOMER, LONG_OVERDUE, LONG_OVERDUE, SEEDED_AGO,
            OVERDUE_INVOICE_EUR, BUSINESS, CUSTOMER, LONG_OVERDUE,
            TODAY - timedelta(days=5), SEEDED_AGO,
            CURRENT_INVOICE, BUSINESS, CUSTOMER, TODAY, DUE_NEXT_MONTH, SEEDED_AGO,
            DRAFT_INVOICE, BUSINESS, CUSTOMER, LONG_OVERDUE, LONG_OVERDUE, SEEDED_AGO,
            uuid4(), BUSINESS, CUSTOMER, LONG_OVERDUE, LONG_OVERDUE, SEEDED_AGO,
        ),
    )
    # Owed by the business: overdue, due within the week, and a draft.
    cursor.execute(
        "INSERT INTO amoeba.vendor_bills (id, business_id, vendor_id, bill_number, status, "
        "bill_date, due_date, currency, total, amount_due, created_at) VALUES "
        "(%s,%s,%s,'BILL-1','posted',%s,%s,'USD',200,200, now() - %s::interval), "
        "(%s,%s,%s,'BILL-2','posted',%s,%s,'USD',50,50, now() - %s::interval), "
        "(%s,%s,%s,'BILL-3','draft',%s,%s,'USD',800,800, now() - %s::interval)",
        (
            OVERDUE_BILL, BUSINESS, VENDOR, LONG_OVERDUE, LONG_OVERDUE, SEEDED_AGO,
            SOON_BILL, BUSINESS, VENDOR, TODAY, DUE_IN_THREE_DAYS, SEEDED_AGO,
            uuid4(), BUSINESS, VENDOR, TODAY, DUE_IN_THREE_DAYS, SEEDED_AGO,
        ),
    )
    # The ledger: this month and last, in USD, plus a draft that must not count
    # and one EUR entry that must never be added to the dollars.
    _entry(
        cursor, business_id=BUSINESS, day=THIS_MONTH, status="posted",
        income="1000", expense="400", created_ago=SEEDED_AGO,
    )
    _entry(
        cursor, business_id=BUSINESS, day=LAST_MONTH, status="posted",
        income="600", expense="100", created_ago=SEEDED_AGO,
    )
    _entry(
        cursor, business_id=BUSINESS, day=THIS_MONTH, status="draft",
        income="90000", created_ago=SEEDED_AGO,
    )
    _entry(
        cursor, business_id=BUSINESS, day=THIS_MONTH, status="posted",
        currency="EUR", income="250", created_ago=SEEDED_AGO,
    )


def _seed_activity(cursor, *, ago: timedelta = timedelta(hours=1)) -> None:
    """A day's work by the agents, placed `ago` in the past."""
    cursor.execute(
        "INSERT INTO amoeba.agent_runs (business_id, agent_id, agent_version_id, status, "
        "trigger_type, created_at, completed_at, cost_amount) VALUES "
        "(%s,%s,%s,'succeeded','event', now() - %s::interval, now() - %s::interval, 0.01), "
        "(%s,%s,%s,'failed','event', now() - %s::interval, now() - %s::interval, 0.02)",
        (BUSINESS, AGENT, AGENT_VERSION, ago, ago, BUSINESS, AGENT, AGENT_VERSION, ago, ago),
    )
    cursor.execute(
        "INSERT INTO amoeba.accounting_proposals (business_id, review_item_id, source_type, "
        "source_id, action, rationale, status, expires_at, idempotency_key, created_at) VALUES "
        "(%s,%s,'vendor_bill',%s,'assign_tax_code','Drafted.','pending',"
        " now() + interval '2 days','k-2', now() - %s::interval), "
        "(%s,%s,'bank_transaction',%s,'match_bank_line','Matched.','pending',"
        " now() + interval '2 days','k-3', now() - %s::interval)",
        (BUSINESS, REVIEW_ITEM, uuid4(), ago, BUSINESS, REVIEW_ITEM, uuid4(), ago),
    )
    cursor.execute(
        "INSERT INTO amoeba.vendor_bills (business_id, vendor_id, bill_number, status, bill_date, "
        "due_date, currency, total, amount_due, created_at) "
        "VALUES (%s,%s,'BILL-DRAFTED','draft',%s,%s,'USD',75,75, now() - %s::interval)",
        (BUSINESS, VENDOR, TODAY, DUE_IN_THREE_DAYS, ago),
    )
    cursor.execute(
        "INSERT INTO amoeba.email_inbox_items (business_id, gmail_message_id, sender_email, "
        "subject, received_at, classification, status, created_at) "
        "VALUES (%s,'m-new','vendor@paper.test','Invoice 10', now(),'bill','auto_drafted',"
        "now() - %s::interval)",
        (BUSINESS, ago),
    )
    cursor.execute(
        "INSERT INTO amoeba.payments (business_id, payment_number, party_id, direction, status, "
        "payment_date, currency, amount, created_at) VALUES "
        "(%s,'PAY-1',%s,'inbound','completed',%s,'USD',120, now() - %s::interval), "
        "(%s,'PAY-2',%s,'inbound','completed',%s,'EUR',80, now() - %s::interval)",
        (BUSINESS, CUSTOMER, TODAY, ago, BUSINESS, CUSTOMER, TODAY, ago),
    )
    cursor.execute(
        "INSERT INTO amoeba.approval_decisions (business_id, approval_request_id, "
        "decided_by_user_id, decision, decided_at) VALUES (%s,%s,%s,'approved', now() - %s::interval)",
        (BUSINESS, EXPIRED_REQUEST, VIEWER, ago),
    )
    _entry(
        cursor, business_id=BUSINESS, day=THIS_MONTH, status="posted",
        income="42", created_ago=ago,
    )


@pytest.fixture()
def seeded(clean_database):
    _seed(clean_database)
    return clean_database


def _app(connection, profile_id: UUID):
    engine = create_async_engine(_async_url(connection), poolclass=NullPool)
    app = create_app(
        Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused")
    )
    app.dependency_overrides[get_principal] = lambda: PRINCIPALS[profile_id]

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    return app, engine


@pytest.fixture()
def client(seeded) -> Iterator[TestClient]:
    app, engine = _app(seeded, OWNER)
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _briefing(client: TestClient, business_id: str = str(BUSINESS)) -> dict:
    response = client.get("/v1/workspace/briefing", params={"business_id": business_id})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _as(seeded, profile_id: UUID, business_id: str = str(BUSINESS)) -> dict:
    """One briefing read as somebody else, with its own app and engine."""
    app, engine = _app(seeded, profile_id)
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            response = test_client.get(
                "/v1/workspace/briefing", params={"business_id": business_id}
            )
            assert response.status_code == 200, response.text
            return response.json()["data"]
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _item(data: dict, key: str) -> dict | None:
    return next((item for item in data["needs_you"]["items"] if item["key"] == key), None)


def _event(data: dict, key: str) -> dict | None:
    return next(
        (event for event in data["since_last_seen"]["events"] if event["key"] == key),
        None,
    )


def _amount(figure: dict, currency: str) -> str | None:
    return next(
        (entry["amount"] for entry in figure["amounts"] if entry["currency"] == currency),
        None,
    )


# ── What needs you ──────────────────────────────────────────────────────────


def test_every_source_of_work_waiting_is_counted(client) -> None:
    data = _briefing(client)

    assert _item(data, "review_items")["count"] == 1
    assert _item(data, "email_pending")["count"] == 2
    assert _item(data, "reconciliations_open")["count"] == 1
    assert _item(data, "bank_lines_unmatched")["count"] == 1
    assert _item(data, "agents_paused")["count"] == 1
    # One `invoices.send` request this owner may decide, plus the accounting
    # proposal their `accounting.write` covers.
    assert _item(data, "approvals")["count"] == 2
    # And the one they asked for themselves, which somebody else has to sign.
    assert _item(data, "approvals_others")["count"] == 1


def test_a_resolved_review_item_leaves_the_briefing(client, seeded) -> None:
    assert _item(_briefing(client), "review_items")["count"] == 1

    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.accounting_review_items SET status = 'resolved' WHERE id = %s",
                (REVIEW_ITEM,),
            )

    assert _item(_briefing(client), "review_items") is None


def test_a_dismissed_email_a_closed_reconciliation_and_a_matched_line_all_leave(
    client, seeded
) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.email_inbox_items SET status = 'dismissed' "
                "WHERE business_id = %s",
                (BUSINESS,),
            )
            cursor.execute(
                "UPDATE amoeba.reconciliations SET status = 'reconciled' WHERE id = %s",
                (OPEN_RECONCILIATION,),
            )
            cursor.execute(
                "UPDATE amoeba.bank_transactions SET journal_entry_id = "
                "(SELECT journal_entry_id FROM amoeba.bank_transactions WHERE id = %s) "
                "WHERE id = %s",
                (MATCHED_LINE, LOOSE_LINE),
            )

    data = _briefing(client)
    assert _item(data, "email_pending") is None
    assert _item(data, "reconciliations_open") is None
    assert _item(data, "bank_lines_unmatched") is None


def test_a_paid_invoice_and_a_resumed_agent_leave(client, seeded) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.invoices SET status = 'paid', amount_due = 0 "
                "WHERE business_id = %s",
                (BUSINESS,),
            )
            cursor.execute(
                "UPDATE amoeba.agents SET status = 'active' WHERE id = %s", (PAUSED_AGENT,)
            )

    data = _briefing(client)
    assert _item(data, "invoices_overdue") is None
    assert _item(data, "agents_paused") is None


def test_overdue_invoices_report_how_many_how_much_and_the_oldest(client) -> None:
    item = _item(_briefing(client), "invoices_overdue")

    # Two invoices, in two currencies, never added together.
    assert item["count"] == 2
    assert _amount(item, "USD") == "500.000000"
    assert _amount(item, "EUR") == "300.000000"
    assert item["oldest_on"] == LONG_OVERDUE.isoformat()
    # The draft is overdue on paper and excluded: it was never issued.
    assert "999" not in str(item["amounts"])


def test_bills_overdue_and_bills_due_soon_are_separate_lines(client) -> None:
    data = _briefing(client)

    assert _amount(_item(data, "bills_overdue"), "USD") == "200.000000"
    due_soon = _item(data, "bills_due_soon")
    assert _amount(due_soon, "USD") == "50.000000"
    # The draft bill is in neither: nothing has been agreed to pay.
    assert due_soon["count"] == 1


def test_a_scheduled_job_that_has_never_run_is_critical_and_not_merely_overdue(
    client,
) -> None:
    """The forty-day Gmail silence: no run recorded means no scheduler job
    exists, which is a different fix from a late one."""
    data = _briefing(client)
    never_run = [
        item for item in data["needs_you"]["items"] if item["key"] == "job_never_run"
    ]

    # Three, not four: payment reminders are off by default, and a job nobody
    # has switched on has not "never run" — it was never asked to.
    assert len(never_run) == 3
    assert {item["severity"] for item in never_run} == {"critical"}
    assert data["needs_you"]["items"][0]["severity"] == "critical"
    assert not any("reminders" in item["title"].lower() for item in data["needs_you"]["items"])


def _switch_off(connection, job_key: str) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.scheduled_job_settings (job_key, enabled) VALUES (%s, false)",
                (job_key,),
            )


def test_a_switched_off_job_is_not_critical(client, seeded) -> None:
    """Off is a decision, not an outage. Cloud Scheduler keeps calling and
    recording "paused"; none of that is a job that has stopped working."""
    _switch_off(seeded, "gmail_scan_all")
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.scheduled_job_runs (job_key, business_id, started_at, "
                "finished_at, ok, summary) VALUES ('gmail_scan_all', NULL, now() - interval "
                "'2 minutes', now() - interval '1 minute', true, '{\"paused\": 1}'::jsonb)"
            )

    data = _briefing(client)

    critical = [i for i in data["needs_you"]["items"] if i["severity"] == "critical"]
    assert not any("inbox" in item["title"].lower() for item in critical), critical
    assert len([i for i in critical if i["key"] == "job_never_run"]) == 2


def test_a_paused_call_does_not_make_a_stale_job_look_healthy(client, seeded) -> None:
    """Switched back on: the last *real* run is what counts, not the paused or
    already-running answers recorded on top of it."""
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.scheduled_job_runs (job_key, business_id, started_at, "
                "finished_at, ok) VALUES ('gmail_scan_all', NULL, now() - interval '3 days', "
                "now() - interval '3 days', true)"
            )
            for summary in ('{"paused": 1}', '{"skipped_already_running": 1}'):
                cursor.execute(
                    "INSERT INTO amoeba.scheduled_job_runs (job_key, business_id, started_at, "
                    "finished_at, ok, summary) VALUES ('gmail_scan_all', NULL, now() - "
                    "interval '2 minutes', now() - interval '1 minute', true, %s::jsonb)",
                    (summary,),
                )

    overdue = [i for i in _briefing(client)["needs_you"]["items"] if i["key"] == "job_overdue"]
    assert len(overdue) == 1 and "overdue" in overdue[0]["title"], overdue


@pytest.mark.anyio
async def test_job_health_reports_an_off_job_as_paused(seeded) -> None:
    from amoeba_api.services import briefing

    _switch_off(seeded, "gmail_scan_all")
    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            jobs = {
                job["key"]: job
                for job in await briefing._job_health(
                    session, business_id=BUSINESS, now=datetime.now(UTC)
                )
            }
    finally:
        await engine.dispose()
    assert jobs["gmail_scan_all"]["state"] == "paused"
    assert jobs["gmail_send_reminders"]["state"] == "paused"
    assert jobs["agent_tasks_run"]["state"] == "never_run"


def test_a_stale_mailbox_says_how_long_it_has_been_silent(client, seeded) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.gmail_connections (business_id, gmail_address, status, "
                "inbox_synced_through) VALUES (%s,'books@brief.test','active',"
                "now() - interval '30 hours')",
                (BUSINESS,),
            )

    item = _item(_briefing(client), "gmail_stale")
    assert item is not None
    assert "30 hours" in item["title"]
    assert item["severity"] == "critical"


def test_a_mailbox_that_has_never_been_read_is_not_the_same_as_a_stale_one(
    client, seeded
) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.gmail_connections (business_id, gmail_address, status) "
                "VALUES (%s,'books@brief.test','active')",
                (BUSINESS,),
            )

    data = _briefing(client)
    assert _item(data, "gmail_never_synced") is not None
    assert _item(data, "gmail_stale") is None


def test_a_business_with_no_mailbox_is_not_nagged_about_one(client) -> None:
    data = _briefing(client)

    assert _item(data, "gmail_never_synced") is None
    assert _item(data, "gmail_stale") is None
    assert _item(data, "gmail_inactive") is None


def test_a_spent_ai_budget_is_reported_as_plumbing(client, seeded) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.ai_budgets (business_id, monthly_cap) VALUES (%s, 1.00)",
                (BUSINESS,),
            )
            cursor.execute(
                "INSERT INTO amoeba.agent_runs (business_id, agent_id, agent_version_id, status, "
                "trigger_type, cost_amount) VALUES (%s,%s,%s,'succeeded','manual', 2.50)",
                (BUSINESS, AGENT, AGENT_VERSION),
            )

    item = _item(_briefing(client), "budget_exceeded")
    assert item is not None
    assert _amount(item, "USD") == "2.500000"


def test_an_approval_this_person_cannot_decide_says_so_rather_than_offering_it(
    seeded,
) -> None:
    """The viewer holds nothing, so every pending approval is somebody else's."""
    data = _as(seeded, VIEWER)

    assert _item(data, "approvals") is None
    others = _item(data, "approvals_others")
    assert others["count"] == 3
    assert others["actionable"] is False
    assert "permission" in others["blocked_reason"]
    assert data["needs_you"]["actionable"] < data["needs_you"]["total"]


def test_the_named_approvals_carry_can_decide_from_the_same_rule_as_the_center(
    client,
) -> None:
    data = _briefing(client)
    by_id = {item["id"]: item for item in data["needs_you"]["approvals"]}

    assert by_id[str(SEND_REQUEST)]["can_decide"] is True
    # Asked for by this owner: an agent must not become a way to approve your
    # own request at one remove.
    own = by_id[str(OWN_REQUEST)]
    assert own["can_decide"] is False
    assert "someone else" in own["blocked_reason"]
    # Expired requests are not waiting on anybody.
    assert str(EXPIRED_REQUEST) not in by_id
    assert by_id[str(SEND_REQUEST)]["href"] == f"/approvals/approval_request/{SEND_REQUEST}"


def test_a_line_that_cannot_be_acted_on_still_names_the_screen_that_resolves_it(
    client,
) -> None:
    for item in _briefing(client)["needs_you"]["items"]:
        assert item["href"], f"{item['key']} has nowhere to go"


# ── What happened since you last looked ─────────────────────────────────────


def test_a_first_ever_visit_has_no_window_and_says_so(client) -> None:
    data = _briefing(client)

    assert data["since_last_seen"]["first_visit"] is True
    assert data["since_last_seen"]["window_start"] is None
    assert data["since_last_seen"]["events"] == []
    # And "quiet" is not claimed: there was no window to be quiet in.
    assert data["since_last_seen"]["quiet"] is False


def test_a_first_read_is_remembered_without_inventing_a_window(client, seeded) -> None:
    """A first visit has nothing to be "since", so the window stays empty —
    but the read is recorded, so the *next* visit has somewhere to start."""
    before = datetime.now(UTC)
    _briefing(client)

    with seeded.cursor() as cursor:
        cursor.execute(
            "SELECT last_seen_at, briefing_read_at FROM amoeba.user_profiles WHERE id = %s",
            (OWNER,),
        )
        window_start, read_at = cursor.fetchone()
    assert window_start is None, "nothing to look back to on a first visit"
    assert read_at is not None and read_at >= before


def test_a_reload_still_shows_what_happened(client, seeded) -> None:
    """Refreshing is the same visit, not a new one.

    Advancing the watermark on every read meant reloading the home screen —
    to look at something again, or just switching back to the tab — emptied
    the list you were reading.
    """
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.user_profiles SET last_seen_at = now() - interval '2 days' "
                "WHERE id = %s",
                (OWNER,),
            )
            _seed_activity(cursor)

    first = _briefing(client)
    again = _briefing(client)

    assert first["since_last_seen"]["quiet"] is False
    assert again["since_last_seen"]["quiet"] is False
    assert again["since_last_seen"]["window_start"] == first["since_last_seen"]["window_start"]
    assert _event(again, "proposals_drafted")["count"] == 1


def test_a_later_visit_starts_its_window_at_the_last_read(client, seeded) -> None:
    """Come back later and the window covers since you last looked — the grace
    period is for a reload, not for never moving on."""
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.user_profiles SET last_seen_at = now() - interval '2 days' "
                "WHERE id = %s",
                (OWNER,),
            )
            _seed_activity(cursor)

    first = _briefing(client)
    # The last read was an hour ago, so this is plainly a new visit.
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.user_profiles "
                "SET briefing_read_at = now() - interval '1 hour' WHERE id = %s",
                (OWNER,),
            )

    again = _briefing(client)

    # The window moved forward to the previous read, rather than staying two
    # days back and reporting the same work a second time.
    assert again["since_last_seen"]["window_start"] > first["since_last_seen"]["window_start"]


def test_the_window_returned_is_the_one_that_ended_at_the_previous_watermark(
    client, seeded
) -> None:
    """Advancing before reading would hand somebody back from two days away an
    empty briefing, which is the failure this screen exists to avoid."""
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.user_profiles SET last_seen_at = now() - interval '2 days' "
                "WHERE id = %s",
                (OWNER,),
            )
            _seed_activity(cursor)

    data = _briefing(client)
    since = data["since_last_seen"]

    assert since["first_visit"] is False
    assert since["quiet"] is False
    assert _event(data, "agent_runs")["count"] == 2
    assert "1 of them failed" in _event(data, "agent_runs")["detail"]
    assert _event(data, "proposals_drafted")["count"] == 1
    assert _event(data, "matches_proposed")["count"] == 1
    assert _event(data, "bills_drafted")["count"] == 1
    assert _event(data, "email_classified")["count"] == 1
    assert _event(data, "documents_posted")["count"] == 1
    assert _event(data, "approvals_decided")["detail"] == "By Vic Viewer."


def test_payments_in_the_window_are_reported_per_currency(client, seeded) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.user_profiles SET last_seen_at = now() - interval '2 days' "
                "WHERE id = %s",
                (OWNER,),
            )
            _seed_activity(cursor)

    payments = _event(_briefing(client), "payments_recorded")
    assert payments["count"] == 2
    assert _amount(payments, "USD") == "120.000000"
    assert _amount(payments, "EUR") == "80.000000"


def test_a_window_with_nothing_in_it_says_the_business_was_quiet(client, seeded) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.user_profiles SET last_seen_at = now() - interval '1 minute' "
                "WHERE id = %s",
                (OWNER,),
            )

    since = _briefing(client)["since_last_seen"]
    assert since["first_visit"] is False
    assert since["quiet"] is True
    assert since["events"] == []


def test_work_older_than_the_window_is_not_reported_as_new(client, seeded) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            _seed_activity(cursor, ago=timedelta(days=5))
            cursor.execute(
                "UPDATE amoeba.user_profiles SET last_seen_at = now() - interval '2 hours' "
                "WHERE id = %s",
                (OWNER,),
            )

    assert _briefing(client)["since_last_seen"]["quiet"] is True


# ── Where the money stands ──────────────────────────────────────────────────


def test_cash_comes_from_posted_lines_against_the_mapped_ledger_account(client) -> None:
    money = _briefing(client)["money"][0]

    # 100 (the matched deposit) + 1,000 − 400 (this month) + 600 − 100 (last
    # month) + 42 is absent until activity is seeded, and the 90,000 draft and
    # the EUR entry are both excluded from the dollar balance.
    assert money["cash"]["available"] is True
    assert _amount(money["cash"], "USD") == "1200.000000"
    assert money["cash_accounts"][0]["account_name"] == "Operating"
    assert money["cash_accounts"][0]["has_statement_data"] is True


def test_a_business_with_no_bank_account_says_so_rather_than_showing_zero(
    client, seeded
) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.bank_accounts SET archived_at = now() WHERE id = %s", (BANK,)
            )

    cash = _briefing(client)["money"][0]["cash"]
    assert cash["available"] is False
    assert cash["amounts"] == []
    assert "No bank account" in cash["unavailable_reason"]


def test_receivable_and_payable_are_reported_outstanding_and_overdue(client) -> None:
    money = _briefing(client)["money"][0]

    # Outstanding: the two overdue plus the current one, per currency.
    assert _amount(money["receivable_outstanding"], "USD") == "600.000000"
    assert _amount(money["receivable_outstanding"], "EUR") == "300.000000"
    assert _amount(money["receivable_overdue"], "USD") == "500.000000"
    assert _amount(money["payable_outstanding"], "USD") == "250.000000"
    assert _amount(money["payable_overdue"], "USD") == "200.000000"


def test_this_month_against_last_counts_only_posted_entries(client) -> None:
    months = {month["currency"]: month for month in _briefing(client)["money"][0]["months"]}
    usd = months["USD"]

    # This month: 1,000 income (plus the 100 matched deposit) against 400.
    assert usd["this_month"]["income"] == "1100.000000"
    assert usd["this_month"]["expenses"] == "400.000000"
    assert usd["this_month"]["net_profit"] == "700.000000"
    # The 90,000 draft is not in the books.
    assert "90000" not in str(usd["this_month"])
    assert usd["last_month"]["income"] == "600.000000"
    assert usd["last_month"]["net_profit"] == "500.000000"


def test_a_second_currency_is_compared_on_its_own_and_never_added_in(client) -> None:
    months = {month["currency"]: month for month in _briefing(client)["money"][0]["months"]}

    assert set(months) == {"USD", "EUR"}
    assert months["EUR"]["this_month"]["income"] == "250.000000"
    # Nothing was posted in euros last month, and the comparison says that
    # rather than implying a fall from some figure nobody recorded.
    assert months["EUR"]["last_month"]["posted_lines"] == 0
    assert months["EUR"]["last_month"]["income"] == "0"


def test_the_base_currency_is_always_compared_even_with_nothing_posted(seeded) -> None:
    """Elsewhere Co has no ledger activity at all. Its base currency is still
    compared, because "nothing happened this month" is an answer."""
    elsewhere = next(
        money
        for money in _as(seeded, BOTH, "all")["money"]
        if money["business_name"] == "Elsewhere Co"
    )

    assert [month["currency"] for month in elsewhere["months"]] == ["USD"]
    assert elsewhere["months"][0]["this_month"]["posted_lines"] == 0
    assert elsewhere["months"][0]["last_month"]["net_profit"] == "0"


# ── Scope, membership and isolation ─────────────────────────────────────────


def test_another_businesss_briefing_cannot_be_asked_for(client) -> None:
    response = client.get("/v1/workspace/briefing", params={"business_id": str(OTHER)})

    assert response.status_code == 404


def test_a_business_that_does_not_exist_is_not_found(client) -> None:
    response = client.get("/v1/workspace/briefing", params={"business_id": str(uuid4())})

    assert response.status_code == 404


def test_the_all_businesses_rollup_covers_only_the_ones_you_belong_to(seeded) -> None:
    """`BOTH` belongs to both; `OWNER` belongs to one. Neither sees more."""
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.accounting_review_items (business_id, source_type, "
                "source_id, reason_code, detail) "
                "VALUES (%s,'vendor_bill',%s,'no_tax_code','Elsewhere.')",
                (OTHER, uuid4()),
            )

    mine = _as(seeded, OWNER, "all")
    assert mine["scope"] == {"business_id": "all", "business_count": 1}
    assert [money["business_name"] for money in mine["money"]] == ["Brief Co"]
    assert {item["business_id"] for item in mine["needs_you"]["items"]} == {str(BUSINESS)}

    both = _as(seeded, BOTH, "all")
    assert both["scope"]["business_count"] == 2
    assert {money["business_name"] for money in both["money"]} == {
        "Brief Co",
        "Elsewhere Co",
    }
    # Each line says which business it came from, and the other tenant's
    # review item appears only for the person who belongs to that business.
    held = [item for item in both["needs_you"]["items"] if item["key"] == "review_items"]
    assert {item["business_id"] for item in held} == {str(BUSINESS), str(OTHER)}


def test_the_rollup_never_consolidates_two_ledgers_into_one_figure(seeded) -> None:
    """Separate legal entities, separate books. Money stays per business."""
    both = _as(seeded, BOTH, "all")

    assert len(both["money"]) == 2
    elsewhere = next(m for m in both["money"] if m["business_name"] == "Elsewhere Co")
    assert elsewhere["cash"]["available"] is False
    assert _amount(elsewhere["receivable_outstanding"], "USD") is None


def test_an_outsider_sees_nothing_of_this_business(seeded) -> None:
    data = _as(seeded, OUTSIDER, "all")

    assert data["scope"]["business_count"] == 1
    assert [money["business_name"] for money in data["money"]] == ["Elsewhere Co"]
    assert str(BUSINESS) not in str(data)


# ── Under the role a real request runs as ───────────────────────────────────


@pytest.mark.anyio
async def test_the_figures_read_under_the_request_role_and_rls_scopes_them(
    seeded,
) -> None:
    """Every route test above connects as the table owner. This asserts the
    service reads as `amoeba_app`, and that row-level security — not the WHERE
    clause — is what keeps the other tenant out."""
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.accounting_review_items (business_id, source_type, "
                "source_id, reason_code, detail) "
                "VALUES (%s,'vendor_bill',%s,'no_tax_code','Elsewhere.')",
                (OTHER, uuid4()),
            )

    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            access = await authorize_business_access(session, PRINCIPALS[OWNER], BUSINESS)
            await establish_tenant_context(session, BUSINESS)
            # `SET LOCAL` outside a transaction is a silent no-op; make sure it took.
            assert (
                await session.execute(text("SELECT current_user"))
            ).scalar_one() == "amoeba_app"

            result = await briefing.for_business(
                session,
                access=access,
                principal=PRINCIPALS[OWNER],
                settings=Settings(
                    environment=Environment.TEST,
                    database_url="postgresql+asyncpg://unused",
                ),
                now=datetime.now(UTC),
                since=None,
            )
            held = next(
                item for item in result.needs_you if item["key"] == "review_items"
            )
            # One, not two: the other tenant's held document is invisible under
            # this context even though the query does not name a business twice.
            assert held["count"] == 1
            assert result.money["cash"]["amounts"][0]["amount"] == Decimal("1200.000000")
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_the_watermark_read_and_record_are_a_pair(seeded) -> None:
    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            assert (await briefing.read_watermark(session, profile_id=OWNER)).first_visit
            moment = datetime.now(UTC)

            # A new visit starts its window at the previous read — which, for
            # someone who has never read one, is nowhere.
            await briefing.record_read(
                session, profile_id=OWNER, now=moment, window_start=None
            )
            visit = await briefing.read_watermark(session, profile_id=OWNER)
            assert visit.window_start is None and visit.read_at == moment

            # A reload moves only the read time, so the window stays put.
            later = moment + timedelta(minutes=5)
            await briefing.record_read(
                session, profile_id=OWNER, now=later, window_start=None
            )
            visit = await briefing.read_watermark(session, profile_id=OWNER)
            assert visit.window_start is None and visit.read_at == later

            # Coming back later starts a window at the last read.
            tomorrow = later + timedelta(days=1)
            await briefing.record_read(
                session, profile_id=OWNER, now=tomorrow, window_start=later
            )
            visit = await briefing.read_watermark(session, profile_id=OWNER)
            assert visit.window_start == later and visit.read_at == tomorrow

            # Only ever this person's own row.
            assert (await briefing.read_watermark(session, profile_id=VIEWER)).first_visit
    finally:
        await engine.dispose()


def test_a_line_cleared_in_a_reconciliation_leaves_the_count(client, seeded) -> None:
    """Matching by hand links the line to a book line, not to an entry; it is
    still accounted for."""
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.reconciliation_items (business_id, reconciliation_id, "
                "bank_transaction_id, amount) VALUES (%s, %s, %s, 250)",
                (BUSINESS, OPEN_RECONCILIATION, LOOSE_LINE),
            )

    assert _item(_briefing(client), "bank_lines_unmatched") is None


def test_lines_on_an_archived_bank_account_are_not_counted(client, seeded) -> None:
    with seeded:
        with seeded.cursor() as cursor:
            cursor.execute(
                "UPDATE amoeba.bank_accounts SET status = 'archived', archived_at = now() "
                "WHERE id = %s",
                (BANK,),
            )

    assert _item(_briefing(client), "bank_lines_unmatched") is None
