"""The Captain's Briefing: the read model behind Amoeba's home screen.

The screen it replaces reported inventory — how many products, how many
orders — which told nobody anything. A home screen has to answer three
questions, in this order:

1. **What needs you.** Everything waiting on a human decision or a human fix,
   ranked by consequence rather than by which table it came out of. Approvals,
   documents held because their tax could not be resolved, money owed and
   owing, bank lines nobody matched, mail waiting to be classified — and the
   plumbing that stops any of it arriving: a Gmail sweep that stalled, a
   scheduled job that has never run, an agent somebody paused, an AI budget
   spent.
2. **What happened since you last looked.** `user_profiles.last_seen_at` is
   the watermark. The briefing returns the window that *ended* at the previous
   value and then advances it, so somebody coming back after two days sees two
   days of work rather than the nothing that a watermark advanced before
   reading would produce.
3. **Where the money stands.** Cash, AR, AP, and this month against last.

Three rules run through all of it, and the tests are mostly about them:

* **Nothing is invented.** A figure that cannot be computed is reported as
  unavailable, with the reason, rather than as `0`. "No bank account is mapped
  to a ledger account" and "the balance is zero" are different facts and they
  are fixed in different places. A first-ever visit has no window, and says so.
* **Only `status = 'posted'` journal entries are the books**, and the ledger
  figures come from the same route functions the Finance screen and the
  `accounting.profit_and_loss` tool call, not from a second copy of the SQL.
* **Currencies are never added together.** Amoeba does not convert, so every
  money figure is a list of per-currency amounts, and the month-over-month
  comparison is run once per currency that has posted entries.

Everything reads under the caller's own membership and tenant context. A
person who belongs to one business cannot see a number drawn from another, and
a line they are not entitled to act on says so rather than offering a button
the API would then refuse.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess
from amoeba_api.auth.claims import Principal
from amoeba_api.core.config import Settings
from amoeba_api.services import reconciliation, scheduled_job_settings, scheduled_jobs
from amoeba_api.services.agent_runtime import store as agent_store
from amoeba_api.services.approvals import ACCOUNTING_PROPOSAL_PERMISSION
#: Borrowed rather than re-chosen, so the home screen and the Automations
#: screen somebody is sent to cannot disagree about whether a sync is healthy.
from amoeba_api.services.automations import CONNECTION_STALE_AFTER

#: A bill inside this window is "due soon" rather than merely outstanding.
#: A week is the shortest horizon on which a payment run is still a choice.
DUE_SOON = timedelta(days=7)

#: How many bank-statement currencies the month-over-month comparison will
#: run. Each one costs two ledger reads, and this is the home screen: a
#: business trading in more currencies than this gets its base currency and
#: the Finance screen for the rest.
MAX_COMPARED_CURRENCIES = 3

#: How many pending approvals the briefing carries detail for. The count is
#: always the true count; this caps only the named rows.
APPROVALS_SHOWN = 5

#: Severity, in the order the screen reads them. `critical` is reserved for
#: things that stop work arriving at all — nothing else on the screen can be
#: acted on if mail is not being fetched.
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _money(value: Any) -> Decimal:
    """A numeric column as a Decimal. Never float: these are money."""
    return Decimal(str(value if value is not None else 0))


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _amounts(rows: Any) -> list[dict[str, Any]]:
    """A `jsonb_agg` of per-currency groups as money figures.

    Every sum inside those aggregates is cast to text in SQL, because a JSON
    number arrives here as a float and a float is never money. `Decimal(str)`
    then reads the digits exactly as Postgres wrote them.

    Postgres hands back `None` for an empty aggregate; an empty list is the
    right answer for "nothing in any currency", and the caller decides whether
    that is worth a line on the screen.
    """
    return [
        {"currency": row["currency"], "amount": _money(row["amount"]), "count": int(row["count"])}
        for row in (rows or [])
    ]


def _total_count(amounts: list[dict[str, Any]]) -> int:
    """How many documents, across currencies. Counts add; amounts do not."""
    return sum(int(entry["count"]) for entry in amounts)


def _figure(
    amounts: list[dict[str, Any]],
    *,
    unavailable_reason: str | None = None,
) -> dict[str, Any]:
    """One money figure, or the reason there is no figure to give.

    `available=False` is not "zero". A business with no bank account mapped to
    a ledger account has no cash balance that anyone computed, and printing
    `$0.00` there would be Amoeba asserting something it does not know.
    """
    return {
        "amounts": [] if unavailable_reason else amounts,
        "available": unavailable_reason is None,
        "unavailable_reason": unavailable_reason,
    }


# ---------------------------------------------------------------------------
# The watermark
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Visit:
    """Where the window starts, and when the briefing was last read.

    Two timestamps rather than one: `window_start` only moves when a visit
    ends, so a reload shows the same window instead of an empty one.
    """

    window_start: datetime | None
    read_at: datetime | None

    @property
    def first_visit(self) -> bool:
        return self.window_start is None


async def read_watermark(session: AsyncSession, *, profile_id: UUID) -> Visit:
    """When this person's window starts, and when they last read a briefing."""
    row = (
        await session.execute(
            text(
                "SELECT last_seen_at, briefing_read_at "
                "FROM amoeba.user_profiles WHERE id = :id"
            ),
            {"id": profile_id},
        )
    ).one_or_none()
    if row is None:
        return Visit(window_start=None, read_at=None)
    return Visit(
        window_start=_aware(row[0]) if row[0] is not None else None,
        read_at=_aware(row[1]) if row[1] is not None else None,
    )


#: How soon a second read counts as the same visit.
#:
#: Advancing on every read means refreshing the home screen empties "since you
#: last looked" — you reload to check something and the list you were reading
#: is gone. Within this window the watermark stays where it was, so a reload,
#: a second tab, or coming back from another screen all show the same window.
RETURNING_VISIT_WINDOW = timedelta(minutes=15)


def window_start_for(visit: Visit, *, same_visit: bool) -> datetime | None:
    """Where the window this read should display begins.

    A new visit covers everything since the last briefing was *read* — that is
    what "since you last looked" means. A read continuing a visit shows the
    window that visit has been showing all along, so a reload does not empty it.
    """
    if same_visit:
        return visit.window_start
    return visit.read_at or visit.window_start


def is_the_same_visit(visit: Visit, *, now: datetime) -> bool:
    """Whether this read continues the last one rather than starting a visit.

    Measured from when the briefing was last *read*, not from where the window
    starts — otherwise someone away for two days would be told their two-day
    window had only just begun.
    """
    return visit.read_at is not None and now - visit.read_at < RETURNING_VISIT_WINDOW


async def record_read(
    session: AsyncSession,
    *,
    profile_id: UUID,
    now: datetime,
    window_start: datetime | None,
) -> None:
    """Note that the briefing was read, ending the visit unless it continues it.

    `briefing_read_at` always moves, so the next visit knows where to start.
    `last_seen_at` holds the window this visit is showing, so every reload
    within the visit shows the same one rather than an empty one.

    Only ever this person's own row: the profile comes from the token, never
    from the request.
    """
    await session.execute(
        text(
            """
            UPDATE amoeba.user_profiles
            SET briefing_read_at = :now,
                last_seen_at = :window_start,
                updated_at = now()
            WHERE id = :id
            """
        ),
        {"id": profile_id, "now": now, "window_start": window_start},
    )


# ---------------------------------------------------------------------------
# What this person may act on
# ---------------------------------------------------------------------------


_AUTHORITY_SQL = text(
    """
    SELECT 'permission'::text AS kind, permission.permission_key AS key
    FROM amoeba.business_memberships AS membership
    JOIN amoeba.membership_roles AS membership_role
      ON membership_role.business_id = membership.business_id
     AND membership_role.membership_id = membership.id
    JOIN amoeba.business_roles AS role
      ON role.business_id = membership_role.business_id
     AND role.id = membership_role.role_id
    JOIN amoeba.role_permissions AS role_permission
      ON role_permission.business_id = membership_role.business_id
     AND role_permission.role_id = membership_role.role_id
    JOIN amoeba.permissions AS permission
      ON permission.id = role_permission.permission_id
    WHERE membership.id = :membership_id
      AND membership.business_id = :bid
      AND membership.status = 'active'
      AND membership.archived_at IS NULL
      AND role.archived_at IS NULL

    UNION ALL

    SELECT 'role'::text AS kind, role.role_key AS key
    FROM amoeba.business_memberships AS membership
    JOIN amoeba.membership_roles AS membership_role
      ON membership_role.business_id = membership.business_id
     AND membership_role.membership_id = membership.id
    JOIN amoeba.business_roles AS role
      ON role.business_id = membership_role.business_id
     AND role.id = membership_role.role_id
    WHERE membership.id = :membership_id
      AND membership.business_id = :bid
      AND membership.status = 'active'
      AND membership.archived_at IS NULL
      AND role.archived_at IS NULL
    """
)


@dataclass(frozen=True)
class Authority:
    """Everything this membership holds, fetched once.

    The Approval Center decides `can_decide` one item at a time, which is
    right for a detail screen and wrong for a home screen: five approvals
    would be five permission round trips before anything rendered. The same
    decision is made here from one read of what the membership holds, so the
    answer is the Approval Center's answer and the cost is one query.
    """

    permissions: frozenset[str]
    roles: frozenset[str]

    def holds(self, permission_key: str) -> bool:
        return permission_key in self.permissions

    def holds_role(self, role_key: str) -> bool:
        return role_key in self.roles


async def read_authority(
    session: AsyncSession, *, business_id: UUID, membership_id: UUID
) -> Authority:
    rows = (
        await session.execute(
            _AUTHORITY_SQL, {"bid": business_id, "membership_id": membership_id}
        )
    ).mappings().all()
    return Authority(
        permissions=frozenset(row["key"] for row in rows if row["kind"] == "permission"),
        roles=frozenset(row["key"] for row in rows if row["kind"] == "role"),
    )


# ---------------------------------------------------------------------------
# One business, counted
# ---------------------------------------------------------------------------

#: Everything countable about one business in a single round trip.
#:
#: Each figure is its own scalar or `jsonb` subquery rather than a join: the
#: sources have nothing to do with one another, and joining them would
#: multiply rows and inflate the counts. Money is grouped by currency inside
#: the query, because the one thing that must never happen is two currencies
#: arriving already added together.
_SNAPSHOT_SQL = text(
    """
    SELECT
        -- Documents the books are holding because their tax could not be
        -- resolved. `resolved` and `dismissed` rows are no longer waiting.
        (SELECT count(*) FROM amoeba.accounting_review_items
          WHERE business_id = :bid AND status = 'open') AS review_open,

        -- Mail that has been classified but not yet acted on.
        (SELECT count(*) FROM amoeba.email_inbox_items
          WHERE business_id = :bid AND status = 'pending_review') AS email_pending,
        (SELECT max(received_at) FROM amoeba.email_inbox_items
          WHERE business_id = :bid AND status = 'pending_review') AS email_oldest,

        -- A reconciliation left open: started and never tied out.
        (SELECT count(*) FROM amoeba.reconciliations
          WHERE business_id = :bid AND status IN ('draft', 'reopened')) AS reconciliations_open,
        -- A statement line with nothing behind it: no journal entry booked
        -- from it and no reconciliation that has matched or cleared it. Lines
        -- on an archived account are not on any statement anyone is working.
        (SELECT count(*) FROM amoeba.bank_transactions bt
          JOIN amoeba.bank_accounts ba
            ON ba.id = bt.bank_account_id AND ba.business_id = bt.business_id
          WHERE bt.business_id = :bid AND bt.archived_at IS NULL
            AND ba.archived_at IS NULL
            AND bt.journal_entry_id IS NULL
            AND NOT EXISTS (
              SELECT 1 FROM amoeba.reconciliation_items ri
              WHERE ri.business_id = bt.business_id
                AND ri.bank_transaction_id = bt.id
            )) AS bank_lines_unmatched,

        -- Agents somebody paused. A paused agent does not refuse work
        -- loudly; it simply never does any.
        (SELECT count(*) FROM amoeba.agents
          WHERE business_id = :bid AND archived_at IS NULL
            AND status = 'paused') AS agents_paused,

        -- Invoices this business is owed: issued, still owed, and how much of
        -- that is already late. `draft` has not been sent, so nothing about it
        -- can be late yet.
        (SELECT jsonb_agg(row) FROM (
            SELECT currency, count(*) AS count, sum(amount_due)::text AS amount
            FROM amoeba.invoices
            WHERE business_id = :bid AND archived_at IS NULL
              AND status = 'posted' AND amount_due > 0
            GROUP BY currency ORDER BY currency
        ) row) AS receivable,
        (SELECT jsonb_agg(row) FROM (
            SELECT currency, count(*) AS count, sum(amount_due)::text AS amount
            FROM amoeba.invoices
            WHERE business_id = :bid AND archived_at IS NULL
              AND status = 'posted' AND amount_due > 0
              AND due_date IS NOT NULL AND due_date < :today
            GROUP BY currency ORDER BY currency
        ) row) AS receivable_overdue,
        (SELECT min(due_date) FROM amoeba.invoices
          WHERE business_id = :bid AND archived_at IS NULL
            AND status = 'posted' AND amount_due > 0
            AND due_date IS NOT NULL AND due_date < :today) AS receivable_oldest_due,

        -- Bills this business owes, on the same footing.
        (SELECT jsonb_agg(row) FROM (
            SELECT currency, count(*) AS count, sum(amount_due)::text AS amount
            FROM amoeba.vendor_bills
            WHERE business_id = :bid AND archived_at IS NULL
              AND status = 'posted' AND amount_due > 0
            GROUP BY currency ORDER BY currency
        ) row) AS payable,
        (SELECT jsonb_agg(row) FROM (
            SELECT currency, count(*) AS count, sum(amount_due)::text AS amount
            FROM amoeba.vendor_bills
            WHERE business_id = :bid AND archived_at IS NULL
              AND status = 'posted' AND amount_due > 0
              AND due_date IS NOT NULL AND due_date < :today
            GROUP BY currency ORDER BY currency
        ) row) AS payable_overdue,
        (SELECT jsonb_agg(row) FROM (
            SELECT currency, count(*) AS count, sum(amount_due)::text AS amount
            FROM amoeba.vendor_bills
            WHERE business_id = :bid AND archived_at IS NULL
              AND status = 'posted' AND amount_due > 0
              AND due_date IS NOT NULL AND due_date >= :today AND due_date <= :soon
            GROUP BY currency ORDER BY currency
        ) row) AS payable_due_soon,
        (SELECT min(due_date) FROM amoeba.vendor_bills
          WHERE business_id = :bid AND archived_at IS NULL
            AND status = 'posted' AND amount_due > 0
            AND due_date IS NOT NULL AND due_date < :today) AS payable_oldest_due,

        -- The mailbox watermark, read off the columns the way the Automations
        -- screen reads them, so the two cannot disagree about what stale
        -- means. A business with no connection row at all is a different fact
        -- from one whose connection is switched off, hence the EXISTS.
        (SELECT EXISTS (SELECT 1 FROM amoeba.gmail_connections
                         WHERE business_id = :bid)) AS gmail_connected,
        (SELECT gmail_address FROM amoeba.gmail_connections
          WHERE business_id = :bid) AS gmail_address,
        (SELECT is_active FROM amoeba.gmail_connections
          WHERE business_id = :bid) AS gmail_is_active,
        (SELECT inbox_synced_through FROM amoeba.gmail_connections
          WHERE business_id = :bid) AS gmail_synced_through,

        -- The AI budget. A business over its cap runs no agents at all, so
        -- this is plumbing, not accounting. The month boundary is the one
        -- `agent_runtime/store.month_to_date_spend` uses, because the cap that
        -- stops a run and the cap this screen reports must be the same cap.
        (SELECT monthly_cap FROM amoeba.ai_budgets WHERE business_id = :bid) AS budget_cap,
        (SELECT currency FROM amoeba.ai_budgets WHERE business_id = :bid) AS budget_currency,
        (SELECT COALESCE(sum(cost_amount), 0) FROM amoeba.agent_runs
          WHERE business_id = :bid
            AND created_at >= date_trunc('month', now() AT TIME ZONE 'UTC')
                              AT TIME ZONE 'UTC') AS budget_spent,

        -- Which currencies the ledger actually holds posted entries in over
        -- the two months the money section compares. Asked here so the
        -- comparison does not need its own round trip to find out.
        (SELECT array_agg(DISTINCT currency ORDER BY currency)
           FROM amoeba.journal_entries
          WHERE business_id = :bid AND status = 'posted'
            AND entry_date >= :last_month_start AND entry_date <= :today) AS ledger_currencies
    """
)


#: Pending approvals from both sources, with everything `can_decide` needs.
#:
#: The projection matches `services/approvals.py`'s unified queue — the same
#: two tables, the same expiry rule, the same titles — because a count here
#: that disagreed with the Approval Center would send people to a screen that
#: shows something else.
_PENDING_APPROVALS_SQL = text(
    """
    SELECT
        'approval_request'::text AS kind,
        r.id,
        r.action_key,
        r.risk_level,
        r.created_at,
        r.expires_at,
        coalesce(tool.name, r.action_key) AS title,
        r.request_payload ->> 'summary' AS summary,
        coalesce(
            r.request_payload ->> 'permission_key',
            r.request_payload ->> 'required_permission',
            r.action_key
        ) AS permission_key,
        step.required_role_key,
        r.requested_by_user_id,
        r.request_payload ->> 'requested_for_user_id' AS requested_for_user_id,
        EXISTS (
            SELECT 1 FROM amoeba.approval_decisions d
            WHERE d.business_id = r.business_id
              AND d.approval_request_id = r.id
              AND d.decided_by_user_id = :profile_id
        ) AS already_decided
    FROM amoeba.approval_requests r
    LEFT JOIN LATERAL (
        SELECT t.name FROM amoeba.tools t
        WHERE t.tool_key = r.request_payload ->> 'tool_key'
          AND (t.business_id = r.business_id OR t.business_id IS NULL)
        ORDER BY t.business_id NULLS LAST
        LIMIT 1
    ) tool ON true
    LEFT JOIN LATERAL (
        SELECT s.required_role_key FROM amoeba.approval_steps s
        WHERE s.business_id = r.business_id
          AND s.approval_request_id = r.id
          AND s.status = 'pending'
        ORDER BY s.step_number
        LIMIT 1
    ) step ON true
    WHERE r.business_id = :bid
      AND r.archived_at IS NULL
      AND r.status = 'pending'
      AND (r.expires_at IS NULL OR r.expires_at > now())

    UNION ALL

    SELECT
        'accounting_proposal'::text AS kind,
        p.id,
        p.action AS action_key,
        'high'::text AS risk_level,
        p.created_at,
        p.expires_at,
        p.action AS title,
        p.rationale AS summary,
        CAST(:proposal_permission AS text) AS permission_key,
        NULL::text AS required_role_key,
        NULL::uuid AS requested_by_user_id,
        NULL::text AS requested_for_user_id,
        false AS already_decided
    FROM amoeba.accounting_proposals p
    WHERE p.business_id = :bid
      AND p.status = 'pending'
      AND p.expires_at > now()

    ORDER BY created_at DESC
    """
)


#: What happened in one business between two instants.
#:
#: Window boundaries are half-open — `> since AND <= until` — so an event is
#: reported exactly once however often the briefing is read.
_SINCE_SQL = text(
    """
    SELECT
        (SELECT count(*) FROM amoeba.agent_runs
          WHERE business_id = :bid
            AND created_at > :since AND created_at <= :until) AS agent_runs,
        (SELECT count(*) FROM amoeba.agent_runs
          WHERE business_id = :bid
            AND created_at > :since AND created_at <= :until
            AND status IN ('failed', 'budget_exceeded')) AS agent_runs_failed,
        (SELECT max(created_at) FROM amoeba.agent_runs
          WHERE business_id = :bid
            AND created_at > :since AND created_at <= :until) AS agent_runs_at,

        -- What the agents produced. A match proposal is an accounting
        -- proposal with a matching action, so the two are counted apart.
        (SELECT count(*) FROM amoeba.accounting_proposals
          WHERE business_id = :bid AND action <> 'match_bank_line'
            AND created_at > :since AND created_at <= :until) AS proposals_drafted,
        (SELECT count(*) FROM amoeba.accounting_proposals
          WHERE business_id = :bid AND action = 'match_bank_line'
            AND created_at > :since AND created_at <= :until) AS matches_proposed,
        (SELECT count(*) FROM amoeba.vendor_bills
          WHERE business_id = :bid AND archived_at IS NULL AND status = 'draft'
            AND created_at > :since AND created_at <= :until) AS bills_drafted,

        -- Mail the classifier gave a classification to.
        (SELECT count(*) FROM amoeba.email_inbox_items
          WHERE business_id = :bid AND classification IS NOT NULL
            AND created_at > :since AND created_at <= :until) AS email_classified,

        -- Documents posted: only `posted` entries are the books, which is the
        -- same filter every ledger figure on this screen uses.
        (SELECT count(*) FROM amoeba.journal_entries
          WHERE business_id = :bid AND status = 'posted'
            AND created_at > :since AND created_at <= :until) AS documents_posted,
        (SELECT max(created_at) FROM amoeba.journal_entries
          WHERE business_id = :bid AND status = 'posted'
            AND created_at > :since AND created_at <= :until) AS documents_posted_at,

        -- Payments recorded, per currency.
        (SELECT jsonb_agg(row) FROM (
            SELECT currency, count(*) AS count, sum(amount)::text AS amount
            FROM amoeba.payments
            WHERE business_id = :bid AND archived_at IS NULL
              AND created_at > :since AND created_at <= :until
            GROUP BY currency ORDER BY currency
        ) row) AS payments,

        -- Approvals decided, and by whom. Both sources, named: "approved" with
        -- nobody attached is the one thing an approval record may never say.
        (SELECT jsonb_agg(row) FROM (
            SELECT decision, name, count(*) AS count FROM (
                SELECT d.decision,
                       coalesce(decider.display_name, 'Someone') AS name
                FROM amoeba.approval_decisions d
                LEFT JOIN amoeba.user_profiles decider
                       ON decider.id = d.decided_by_user_id
                WHERE d.business_id = :bid
                  AND d.decided_at > :since AND d.decided_at <= :until
                UNION ALL
                SELECT CASE WHEN p.status = 'rejected' THEN 'rejected' ELSE 'approved' END,
                       coalesce(decider.display_name, 'Someone')
                FROM amoeba.accounting_proposals p
                LEFT JOIN amoeba.user_profiles decider
                       ON decider.id = p.decided_by_user_id
                WHERE p.business_id = :bid
                  AND p.status IN ('approved', 'applied', 'rejected')
                  AND p.decided_at > :since AND p.decided_at <= :until
            ) decided
            GROUP BY decision, name ORDER BY decision, name
        ) row) AS approvals_decided
    """
)


#: The heartbeat for scheduled work, narrowed to the latest run per job.
#: `0057`'s policy admits the deployment-wide rows (`business_id IS NULL`) to
#: every business, which is why both are selected. Paused and "already
#: running" answers are not runs: a job that is off is still called every
#: fifteen minutes by Cloud Scheduler, and its newest row would otherwise
#: make it look healthy forever.
_JOB_RUNS_SQL = text(
    f"""
    SELECT DISTINCT ON (job_key)
        job_key, started_at, finished_at, ok, summary, error, request_id
    FROM amoeba.scheduled_job_runs
    WHERE (business_id IS NULL OR business_id = :bid)
      AND {scheduled_jobs.IS_A_RUN_SQL}
    ORDER BY job_key, started_at DESC, id DESC
    """
)


# ---------------------------------------------------------------------------
# Needs you
# ---------------------------------------------------------------------------


def _item(
    *,
    key: str,
    access: BusinessAccess,
    title: str,
    detail: str,
    severity: str,
    href: str | None,
    count: int | None = None,
    amounts: list[dict[str, Any]] | None = None,
    oldest_at: datetime | None = None,
    oldest_on: date | None = None,
    actionable: bool = True,
    blocked_reason: str | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "business_id": access.business.id,
        "business_name": access.business.display_name,
        "title": title,
        "detail": detail,
        "count": count,
        "amounts": amounts or [],
        "oldest_at": oldest_at,
        "oldest_on": oldest_on,
        "severity": severity,
        "href": href,
        "actionable": actionable,
        "blocked_reason": blocked_reason,
    }


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return singular if count == 1 else (plural or f"{singular}s")


def _approval_items(
    rows: list[dict[str, Any]],
    *,
    access: BusinessAccess,
    principal: Principal,
    authority: Authority,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The approvals line, plus the named rows behind it.

    The split between what this person may decide and what they may not is the
    whole point. An approval somebody else has to sign is still worth knowing
    about — it is why an invoice has not gone out — but offering it as an
    action would be a lie the API would then have to correct.
    """
    mine: list[dict[str, Any]] = []
    others: list[tuple[dict[str, Any], str]] = []
    detail_rows: list[dict[str, Any]] = []
    for row in rows:
        requesters = {row["requested_by_user_id"]}
        if row["requested_for_user_id"]:
            try:
                requesters.add(UUID(str(row["requested_for_user_id"])))
            except ValueError:
                pass
        if principal.profile_id in requesters:
            blocked: str | None = "You asked for this, so someone else has to approve it."
        elif row["already_decided"]:
            blocked = "You have already decided this request."
        elif row["required_role_key"]:
            blocked = (
                None
                if authority.holds_role(row["required_role_key"])
                else f"This step needs someone holding the '{row['required_role_key']}' role."
            )
        elif authority.holds(row["permission_key"]):
            blocked = None
        else:
            blocked = f"Deciding this needs the '{row['permission_key']}' permission."
        if blocked is None:
            mine.append(row)
        else:
            others.append((row, blocked))
        if len(detail_rows) < APPROVALS_SHOWN:
            detail_rows.append(
                {
                    "kind": row["kind"],
                    "id": row["id"],
                    "business_id": access.business.id,
                    "business_name": access.business.display_name,
                    "title": _humanize(row["title"]),
                    "summary": row["summary"] or "",
                    "risk_level": row["risk_level"],
                    "created_at": row["created_at"],
                    "expires_at": row["expires_at"],
                    "can_decide": blocked is None,
                    "blocked_reason": blocked,
                    "href": f"/approvals/{row['kind']}/{row['id']}",
                }
            )
    items: list[dict[str, Any]] = []
    if mine:
        items.append(
            _item(
                key="approvals",
                access=access,
                title=f"{len(mine)} {_plural(len(mine), 'approval')} waiting on you",
                detail="Each one is an action an agent or the accounting agent cannot take until somebody decides.",
                severity="high",
                href="/approvals",
                count=len(mine),
            )
        )
    if others:
        items.append(
            _item(
                key="approvals_others",
                access=access,
                title=f"{len(others)} {_plural(len(others), 'approval')} waiting on someone else",
                detail="You cannot decide these — they are here because they are holding work up.",
                severity="low",
                href="/approvals",
                count=len(others),
                actionable=False,
                blocked_reason=others[0][1],
            )
        )
    return items, detail_rows


def _humanize(key: str | None) -> str:
    if not key:
        return "Approval request"
    words = str(key).replace(".", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def _money_items(
    snapshot: Any, *, access: BusinessAccess, authority: Authority
) -> list[dict[str, Any]]:
    """Overdue invoices, overdue bills, bills due soon."""
    items: list[dict[str, Any]] = []
    overdue_in = _amounts(snapshot["receivable_overdue"])
    if overdue_in:
        count = _total_count(overdue_in)
        items.append(
            _item(
                key="invoices_overdue",
                access=access,
                title=f"{count} overdue {_plural(count, 'invoice')}",
                detail="Issued, past its due date, and still owed to you.",
                severity="high",
                href="/invoices",
                count=count,
                amounts=overdue_in,
                oldest_on=snapshot["receivable_oldest_due"],
                actionable=authority.holds("invoices.write"),
                blocked_reason=None
                if authority.holds("invoices.write")
                else "Chasing an invoice needs the 'invoices.write' permission.",
            )
        )
    overdue_out = _amounts(snapshot["payable_overdue"])
    if overdue_out:
        count = _total_count(overdue_out)
        items.append(
            _item(
                key="bills_overdue",
                access=access,
                title=f"{count} overdue {_plural(count, 'bill')}",
                detail="Past the date you agreed to pay it.",
                severity="high",
                href="/bills",
                count=count,
                amounts=overdue_out,
                oldest_on=snapshot["payable_oldest_due"],
            )
        )
    due_soon = _amounts(snapshot["payable_due_soon"])
    if due_soon:
        count = _total_count(due_soon)
        items.append(
            _item(
                key="bills_due_soon",
                access=access,
                title=f"{count} {_plural(count, 'bill')} due within {DUE_SOON.days} days",
                detail="Still payable on time, if it is paid now.",
                severity="medium",
                href="/bills",
                count=count,
                amounts=due_soon,
            )
        )
    return items


def _book_items(snapshot: Any, *, access: BusinessAccess) -> list[dict[str, Any]]:
    """Documents held, bank lines unmatched, reconciliations left open."""
    items: list[dict[str, Any]] = []
    held = int(snapshot["review_open"])
    if held:
        items.append(
            _item(
                key="review_items",
                access=access,
                title=f"{held} {_plural(held, 'document')} held in review",
                detail="Posting stopped because the tax on it could not be resolved. Nothing was guessed.",
                severity="medium",
                href="/review-queue",
                count=held,
            )
        )
    unmatched = int(snapshot["bank_lines_unmatched"])
    if unmatched:
        items.append(
            _item(
                key="bank_lines_unmatched",
                access=access,
                title=f"{unmatched} bank {_plural(unmatched, 'line')} with nothing behind it",
                detail="A statement line the books cannot yet account for.",
                severity="medium",
                href="/reconciliation",
                count=unmatched,
            )
        )
    open_recs = int(snapshot["reconciliations_open"])
    if open_recs:
        items.append(
            _item(
                key="reconciliations_open",
                access=access,
                title=f"{open_recs} {_plural(open_recs, 'reconciliation')} left open",
                detail="Started and never tied out, so nothing has been attested to.",
                severity="medium",
                href="/reconciliation",
                count=open_recs,
            )
        )
    waiting_mail = int(snapshot["email_pending"])
    if waiting_mail:
        items.append(
            _item(
                key="email_pending",
                access=access,
                title=f"{waiting_mail} {_plural(waiting_mail, 'email')} waiting in the inbox",
                detail="Classified as a bill, invoice or receipt, and not yet turned into a document.",
                severity="medium",
                href="/agents/connections",
                count=waiting_mail,
                oldest_at=snapshot["email_oldest"],
            )
        )
    return items


#: The mailbox columns on their own, for a caller that wants the intake verdict
#: without the rest of the snapshot (`workers/month_end_close.py`). The same
#: columns `_SNAPSHOT_SQL` reads, so the two cannot disagree about a mailbox.
_MAILBOX_SQL = text(
    """
    SELECT gmail_address, is_active, inbox_synced_through
    FROM amoeba.gmail_connections
    WHERE business_id = :bid
    """
)


def _mailbox_of(snapshot: Any) -> dict[str, Any] | None:
    if not snapshot["gmail_connected"]:
        return None
    return {
        "gmail_address": snapshot["gmail_address"],
        "is_active": snapshot["gmail_is_active"],
        "inbox_synced_through": snapshot["gmail_synced_through"],
    }


def _intake_problems(
    mailbox: dict[str, Any] | None, *, jobs: list[dict[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    """The mailbox and scheduled jobs that have stopped work arriving.

    One copy of the rule, for the briefing's critical items and for the
    month-end close checklist's intake-health section. Each problem is the
    `_item` fields that describe it; the caller adds business and severity.
    """
    problems: list[dict[str, Any]] = []
    # A business with no mailbox connected is not broken — it simply has not
    # connected one, and saying so here would be nagging rather than briefing.
    if mailbox is not None:
        address = mailbox["gmail_address"] or "The connected mailbox"
        synced_through = mailbox["inbox_synced_through"]
        if not mailbox["is_active"]:
            problems.append({
                "key": "gmail_inactive",
                "title": "The mailbox connection is switched off",
                "detail": f"{address} is not being read, so no mail is arriving.",
                "href": "/agents/connections",
            })
        elif synced_through is None:
            problems.append({
                "key": "gmail_never_synced",
                "title": "The mailbox has never been read",
                "detail": f"{address} is connected but no sweep has ever reached it.",
                "href": "/agents/connections",
            })
        elif now - _aware(synced_through) > CONNECTION_STALE_AFTER:
            hours = int((now - _aware(synced_through)).total_seconds() // 3600)
            problems.append({
                "key": "gmail_stale",
                "title": f"The mailbox has not been read for {hours} hours",
                "detail": "The sweep runs every fifteen minutes, so this is a stopped sweep rather than a slow one. Mail is piling up unseen.",
                "href": "/agents/connections",
                "oldest_at": _aware(synced_through),
            })
    for job in jobs:
        if job["state"] == "paused":
            # Off is somebody's decision, not an outage, but nothing is arriving
            # through it either — so it holds a close the way `never_run` does,
            # under its own name. The Briefing leaves it out (`_plumbing_items`).
            problems.append({
                "key": "job_paused",
                "title": f"{job['name']} is switched off",
                "detail": f"{job['description']} It is switched off, so it is not running.",
                "href": "/automations",
            })
        elif job["state"] == "never_run":
            problems.append({
                "key": "job_never_run",
                "title": f"{job['name']} has never run",
                "detail": f"{job['description']} No run has ever been recorded, which means there is no scheduler job to look at.",
                "href": job["related_view"] or "/automations",
            })
        elif job["state"] in ("stale", "failing"):
            problems.append({
                "key": "job_overdue",
                "title": f"{job['name']} is {'failing' if job['state'] == 'failing' else 'overdue'}",
                "detail": f"Meant to run {job['cadence'].lower()}; anything later than {job['overdue_after']} counts as late.",
                "href": job["related_view"] or "/automations",
            })
    return problems


async def intake_problems(
    session: AsyncSession,
    *,
    business_id: UUID,
    now: datetime,
    job_keys: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """`_intake_problems` for one business, on its own two reads.

    `job_keys` narrows the scheduled jobs looked at; None is all of them. The
    tenant context is the caller's.
    """
    row = (await session.execute(_MAILBOX_SQL, {"bid": business_id})).mappings().one_or_none()
    jobs = [
        job
        for job in await _job_health(session, business_id=business_id, now=now)
        if job_keys is None or job["key"] in job_keys
    ]
    return _intake_problems(dict(row) if row else None, jobs=jobs, now=now)


def _plumbing_items(
    snapshot: Any,
    *,
    access: BusinessAccess,
    jobs: list[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """What is broken in a way that stops work arriving at all.

    This is the only `critical` severity on the screen, and it earns it: the
    incident behind the Automations screen was forty days of Gmail fetching
    nothing while every other number on this page looked healthy. A screen
    that reports "0 emails waiting" when the sweep is dead is worse than one
    that reports nothing.
    """
    # A job switched off is not broken plumbing: it is what someone chose, and
    # the Automations screen already says so. Raising it as critical on every
    # Briefing would train people to ignore the critical line.
    items = [
        _item(access=access, severity="critical", **problem)
        for problem in _intake_problems(_mailbox_of(snapshot), jobs=jobs, now=now)
        if problem["key"] != "job_paused"
    ]
    paused = int(snapshot["agents_paused"])
    if paused:
        items.append(
            _item(
                key="agents_paused",
                access=access,
                title=f"{paused} {_plural(paused, 'agent')} paused",
                detail="A paused agent does not fail loudly; it simply never does any work.",
                severity="critical",
                href="/agents/roster",
                count=paused,
            )
        )
    cap = (
        agent_store.DEFAULT_MONTHLY_CAP
        if snapshot["budget_cap"] is None
        else _money(snapshot["budget_cap"])
    )
    spent = _money(snapshot["budget_spent"])
    if cap > 0 and spent >= cap:
        items.append(
            _item(
                key="budget_exceeded",
                access=access,
                title="The AI budget for this month is spent",
                detail="Agent runs stop at the cap, so nothing further runs until next month or the cap is raised.",
                severity="critical",
                href="/agents/roster",
                amounts=[
                    {
                        # `0052` constrains this to USD: model providers bill in
                        # dollars, and converting would make the cap move with
                        # exchange rates.
                        "currency": snapshot["budget_currency"] or "USD",
                        "amount": spent,
                        "count": 1,
                    }
                ],
            )
        )
    return items


async def _job_health(
    session: AsyncSession, *, business_id: UUID, now: datetime
) -> list[dict[str, Any]]:
    """Every scheduled job with the verdict `services/scheduled_jobs.py` gives.

    The job list comes from the code, not from the rows: a job that has never
    run has no row to be found by, and that is the case this exists for.
    """
    latest = {
        row["job_key"]: scheduled_jobs.run_view(row)
        for row in (
            await session.execute(
                _JOB_RUNS_SQL,
                {"bid": business_id, "not_a_run": scheduled_jobs.NOT_A_RUN_KEYS},
            )
        )
        .mappings()
        .all()
    }
    # A job that is off is `paused` whatever it last did, as on the Automations
    # screen: its last run says nothing about whether it will run again.
    switches = await scheduled_job_settings.all_settings(session)
    return [
        {
            "key": job.key,
            "name": job.name,
            "description": job.description,
            "cadence": job.cadence,
            "overdue_after": scheduled_jobs.describe_overdue(job),
            "related_view": job.related_view,
            "state": (
                scheduled_jobs.state_of(latest.get(job.key), job, now=now)
                if switches[job.key].enabled
                else "paused"
            ),
        }
        for job in scheduled_jobs.SCHEDULED_JOBS
    ]


# ---------------------------------------------------------------------------
# Since you last looked
# ---------------------------------------------------------------------------


def _event(
    *,
    key: str,
    access: BusinessAccess,
    title: str,
    detail: str,
    count: int,
    href: str | None,
    amounts: list[dict[str, Any]] | None = None,
    at: datetime | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "business_id": access.business.id,
        "business_name": access.business.display_name,
        "title": title,
        "detail": detail,
        "count": count,
        "amounts": amounts or [],
        "at": at,
        "href": href,
    }


async def _since_events(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    since: datetime,
    until: datetime,
) -> list[dict[str, Any]]:
    row = (
        await session.execute(
            _SINCE_SQL,
            {"bid": access.business.id, "since": since, "until": until},
        )
    ).mappings().one()
    events: list[dict[str, Any]] = []

    runs = int(row["agent_runs"])
    if runs:
        failed = int(row["agent_runs_failed"])
        events.append(
            _event(
                key="agent_runs",
                access=access,
                title=f"{runs} agent {_plural(runs, 'run')}",
                detail=f"{failed} of them failed." if failed else "All of them finished.",
                count=runs,
                href="/agents/roster",
                at=row["agent_runs_at"],
            )
        )
    for key, singular, plural, detail, href in (
        (
            "proposals_drafted",
            "accounting proposal drafted",
            "accounting proposals drafted",
            "Drafted for a person to decide; nothing was applied on its own.",
            "/approvals",
        ),
        (
            "matches_proposed",
            "bank match proposed",
            "bank matches proposed",
            "Drafted for a person to decide; nothing was matched on its own.",
            "/reconciliation",
        ),
        (
            "bills_drafted",
            "bill drafted",
            "bills drafted",
            "Drafted from a document an agent read. Each is still a draft.",
            "/bills",
        ),
        (
            "email_classified",
            "email classified",
            "emails classified",
            "Sorted into bills, invoices and receipts as it arrived.",
            "/agents/connections",
        ),
    ):
        count = int(row[key])
        if count:
            events.append(
                _event(
                    key=key,
                    access=access,
                    title=f"{count} {singular if count == 1 else plural}",
                    detail=detail,
                    count=count,
                    href=href,
                )
            )
    posted = int(row["documents_posted"])
    if posted:
        events.append(
            _event(
                key="documents_posted",
                access=access,
                title=f"{posted} {_plural(posted, 'journal entry', 'journal entries')} posted",
                detail="Posted entries only — a draft is not in the books.",
                count=posted,
                href="/journal",
                at=row["documents_posted_at"],
            )
        )
    payments = _amounts(row["payments"])
    if payments:
        count = _total_count(payments)
        events.append(
            _event(
                key="payments_recorded",
                access=access,
                title=f"{count} {_plural(count, 'payment')} recorded",
                detail="Per currency, never added together.",
                count=count,
                href="/accounting",
                amounts=payments,
            )
        )
    for decided in row["approvals_decided"] or []:
        count = int(decided["count"])
        events.append(
            _event(
                key="approvals_decided",
                access=access,
                title=f"{count} {_plural(count, 'approval')} {decided['decision']}",
                detail=f"By {decided['name']}.",
                count=count,
                href="/approvals",
            )
        )
    return events


# ---------------------------------------------------------------------------
# Where the money stands
# ---------------------------------------------------------------------------


async def _cash(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    today: date,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """What is in the bank, per bank account and per currency.

    Two reads, and each is somebody else's existing one.
    `reconciliation.reconciliation_status` says which accounts exist, what
    ledger account each is mapped to, and whether it ties out to its
    statement — the Reconciliation screen's own verdict, so the two screens
    cannot disagree. The balance itself comes from `get_trial_balance`, run
    once per bank-account currency, which is where the posted-only filter and
    the currency filter already live.

    A balance is never read off a bank account's own `ledger_balance`: that
    figure sums every posted line on the mapped ledger account whatever
    currency its entry was denominated in, which is exactly the addition this
    screen must never make.
    """
    from amoeba_api.api.v1.endpoints.accounting import get_trial_balance

    accounts = await reconciliation.reconciliation_status(
        session, business_id=access.business.id
    )
    if not accounts:
        return [], _figure(
            [],
            unavailable_reason=(
                "No bank account is mapped to a ledger account yet, so there is "
                "no cash balance to report."
            ),
        )

    currencies = sorted({account["currency"] for account in accounts})
    balances: dict[tuple[str, str | None], Decimal] = {}
    for currency in currencies[:MAX_COMPARED_CURRENCIES]:
        report = (
            await get_trial_balance(
                access=access,
                session=session,
                as_of=today,
                currency=currency,
                include_zero_balance=True,
            )
        ).data
        for line in report.lines:
            balances[(currency, line.account_code)] = line.balance

    cash_accounts: list[dict[str, Any]] = []
    #: Keyed by ledger account, not by bank account: two bank accounts mapped
    #: to one ledger account hold one balance between them, and counting it
    #: twice would report money that is not there.
    totals: dict[str, dict[str, Any]] = {}
    seen: set[tuple[str, str | None]] = set()
    for account in accounts:
        currency = account["currency"]
        code = account["ledger_account_code"]
        known = currency in currencies[:MAX_COMPARED_CURRENCIES]
        balance = balances.get((currency, code), Decimal("0")) if known else None
        cash_accounts.append(
            {
                "bank_account_id": account["bank_account_id"],
                "account_name": account["account_name"],
                "bank_name": account["bank_name"],
                "currency": currency,
                "ledger_balance": balance,
                "ledger_account_code": code,
                "has_statement_data": bool(account["has_statement_data"]),
                "ties": bool(account["ties"]),
            }
        )
        if balance is None or (currency, code) in seen:
            continue
        seen.add((currency, code))
        entry = totals.setdefault(
            currency, {"currency": currency, "amount": Decimal("0"), "count": 0}
        )
        entry["amount"] += balance
        entry["count"] += 1
    return cash_accounts, _figure([totals[key] for key in sorted(totals)])


async def _money_for_business(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    snapshot: Any,
    today: date,
) -> dict[str, Any]:
    """Cash, AR, AP, and this month against last — per currency, posted only."""
    cash_accounts, cash = await _cash(session, access=access, today=today)
    receivable = _amounts(snapshot["receivable"])
    payable = _amounts(snapshot["payable"])
    return {
        "business_id": access.business.id,
        "business_name": access.business.display_name,
        "base_currency": access.business.base_currency,
        "cash": cash,
        "cash_accounts": cash_accounts,
        "receivable_outstanding": _figure(receivable),
        "receivable_overdue": _figure(_amounts(snapshot["receivable_overdue"])),
        "payable_outstanding": _figure(payable),
        "payable_overdue": _figure(_amounts(snapshot["payable_overdue"])),
        "months": await _month_comparison(
            session, access=access, snapshot=snapshot, today=today
        ),
    }


def _month_bounds(today: date) -> tuple[date, date, date, date]:
    """This month so far, and the whole of last month."""
    this_start = today.replace(day=1)
    last_end = this_start - timedelta(days=1)
    return this_start, today, last_end.replace(day=1), last_end


async def _month_comparison(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    snapshot: Any,
    today: date,
) -> list[dict[str, Any]]:
    """This month against last, once per currency the ledger holds.

    Both figures come from `get_profit_loss` — the function the Finance screen
    and the `accounting.profit_and_loss` tool call — so "the books" has one
    definition, posted-only filter included, rather than a third copy of the
    ledger SQL living on the home screen.
    """
    from amoeba_api.api.v1.endpoints.accounting import get_profit_loss

    this_start, this_end, last_start, last_end = _month_bounds(today)
    ledger_currencies = list(snapshot["ledger_currencies"] or [])
    # The base currency is always compared, even with nothing posted in it:
    # "nothing happened this month" is a real answer and it belongs on the
    # screen. Everything else is only compared if the ledger actually holds
    # entries in it.
    currencies = [access.business.base_currency] + [
        currency
        for currency in ledger_currencies
        if currency != access.business.base_currency
    ]
    months: list[dict[str, Any]] = []
    for currency in currencies[:MAX_COMPARED_CURRENCIES]:
        periods = []
        for start, end in ((this_start, this_end), (last_start, last_end)):
            report = (
                await get_profit_loss(
                    access=access,
                    session=session,
                    date_from=start,
                    date_to=end,
                    currency=currency,
                )
            ).data
            periods.append(
                {
                    "date_from": report.date_from,
                    "date_to": report.date_to,
                    "income": report.income.total,
                    "expenses": report.expenses.total,
                    "net_profit": report.net_profit,
                    "posted_lines": len(report.income.lines) + len(report.expenses.lines),
                }
            )
        months.append(
            {"currency": currency, "this_month": periods[0], "last_month": periods[1]}
        )
    return months


# ---------------------------------------------------------------------------
# One business
# ---------------------------------------------------------------------------


@dataclass
class BusinessBriefing:
    needs_you: list[dict[str, Any]]
    approvals: list[dict[str, Any]]
    since: list[dict[str, Any]]
    money: dict[str, Any]


async def for_business(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    principal: Principal,
    settings: Settings,
    now: datetime,
    since: datetime | None,
    include_dismissed: bool = False,
) -> BusinessBriefing:
    """One business's three answers. The tenant context is already established.

    Items this person dismissed are left out unless `include_dismissed`, and
    only while they still say what they said when dismissed (`is_dismissed`).

    Costs ten reads for a single-currency business: one snapshot, one
    authority, one pending-approvals, one job heartbeat, one reconciliation
    status, one activity window, one trial balance per bank-account currency,
    and two profit-and-loss reads per compared currency.
    """
    today = now.date()
    _, _, last_month_start, _ = _month_bounds(today)
    snapshot = (
        await session.execute(
            _SNAPSHOT_SQL,
            {
                "bid": access.business.id,
                "today": today,
                "soon": today + DUE_SOON,
                "last_month_start": last_month_start,
            },
        )
    ).mappings().one()
    authority = await read_authority(
        session, business_id=access.business.id, membership_id=access.membership_id
    )
    pending = [
        dict(row)
        for row in (
            await session.execute(
                _PENDING_APPROVALS_SQL,
                {
                    "bid": access.business.id,
                    "profile_id": principal.profile_id,
                    "proposal_permission": ACCOUNTING_PROPOSAL_PERMISSION,
                },
            )
        )
        .mappings()
        .all()
    ]
    approval_items, approval_rows = _approval_items(
        pending, access=access, principal=principal, authority=authority
    )
    jobs = await _job_health(session, business_id=access.business.id, now=now)
    needs_you = [
        *_plumbing_items(snapshot, access=access, jobs=jobs, now=now),
        *approval_items,
        *_money_items(snapshot, access=access, authority=authority),
        *_book_items(snapshot, access=access),
    ]
    for item in needs_you:
        item["id"] = item_id(item)
    if not include_dismissed:
        dismissed = await read_dismissals(session, profile_id=principal.profile_id)
        needs_you = [item for item in needs_you if not is_dismissed(item, dismissed)]
    return BusinessBriefing(
        needs_you=needs_you,
        approvals=approval_rows,
        since=(
            await _since_events(session, access=access, since=since, until=now)
            if since is not None
            else []
        ),
        money=await _money_for_business(
            session, access=access, snapshot=snapshot, today=today
        ),
    )


# ---------------------------------------------------------------------------
# Dismissed
# ---------------------------------------------------------------------------

#: How many dismissals one person keeps. Each is a few dozen bytes, and an
#: alert that no longer exists never matches again, so the oldest are dropped.
MAX_DISMISSALS = 200


def item_id(item: dict[str, Any]) -> str:
    """A stable id for one line under "What needs you".

    `key` alone is not one: the four scheduled jobs that have never run are all
    `job_never_run`. The title tells them apart, and the business keeps two
    businesses' identical lines apart.
    """
    raw = f"{item['business_id']}|{item['key']}|{item['title']}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def item_fingerprint(item: dict[str, Any]) -> str:
    """What the line says. When it changes — another bill overdue, a new
    amount — the line is news again, and a dismissal of the old one no longer
    hides it."""
    raw = json.dumps(
        [item["detail"], item["count"], item["severity"], item["amounts"]],
        default=str,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def is_dismissed(item: dict[str, Any], dismissed: dict[str, Any]) -> bool:
    entry = dismissed.get(item["id"])
    return bool(entry) and entry.get("fingerprint") == item_fingerprint(item)


async def read_dismissals(session: AsyncSession, *, profile_id: UUID) -> dict[str, Any]:
    value = (
        await session.execute(
            text("SELECT briefing_dismissals FROM amoeba.user_profiles WHERE id = :id"),
            {"id": profile_id},
        )
    ).scalar_one_or_none()
    return agent_store.from_json(value) or {}


async def dismiss(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    principal: Principal,
    settings: Settings,
    target_id: str,
    now: datetime,
) -> dict[str, Any]:
    """Stop showing this person one line, until what it says changes.

    The line is looked up in the briefing as it is now, so only something
    actually on screen can be dismissed, and the fingerprint stored is the one
    this person saw. Nothing about the underlying records changes.
    """
    current = await for_business(
        session,
        access=access,
        principal=principal,
        settings=settings,
        now=now,
        since=None,
        include_dismissed=True,
    )
    item = next((entry for entry in current.needs_you if entry["id"] == target_id), None)
    if item is None:
        from amoeba_api.core.errors import ApplicationError

        raise ApplicationError(
            status_code=404,
            problem_type="briefing-item-not-found",
            title="Not in the briefing",
            detail=(
                "Nothing in this business's briefing has that id. Read the briefing "
                "again and use an id from it; an alert that has cleared needs no dismissing."
            ),
        )
    dismissed = await read_dismissals(session, profile_id=principal.profile_id)
    dismissed[target_id] = {"fingerprint": item_fingerprint(item), "dismissed_at": now.isoformat()}
    if len(dismissed) > MAX_DISMISSALS:
        newest = sorted(dismissed.items(), key=lambda pair: pair[1]["dismissed_at"], reverse=True)
        dismissed = dict(newest[:MAX_DISMISSALS])
    await session.execute(
        text("""
            UPDATE amoeba.user_profiles
            SET briefing_dismissals = CAST(:doc AS jsonb)
            WHERE id = :id
        """),
        {"id": principal.profile_id, "doc": json.dumps(dismissed)},
    )
    return {"dismissed": {"id": target_id, "key": item["key"], "title": item["title"]}}


def rank(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order by consequence: severity first, then size, then the business.

    Deliberately not by table, and not by recency. A single overdue invoice for
    forty thousand matters more than nine for twelve, and both matter more than
    a document held in review — which is why the sort reaches for the amount
    before it reaches for the count.
    """

    def largest(item: dict[str, Any]) -> Decimal:
        return max(
            (entry["amount"] for entry in item["amounts"]), default=Decimal("0")
        )

    return sorted(
        items,
        key=lambda item: (
            _SEVERITY_RANK.get(item["severity"], len(_SEVERITY_RANK)),
            -largest(item),
            -(item["count"] or 0),
            item["business_name"],
            item["key"],
        ),
    )
