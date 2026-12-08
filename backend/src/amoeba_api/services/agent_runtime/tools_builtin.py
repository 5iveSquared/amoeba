"""The first tools: thin wrappers over service functions that already exist.

Nothing here reads the database in a way the application did not already. Each
handler calls the function a screen calls, scoped to the business the runtime
passes in, and returns plain data. If a tool ever needs a query of its own, that
query belongs in the service layer first, where a person's screen can use it
too.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess, has_permission, require_permission
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.businesses import BusinessRead
from amoeba_api.services.agent_runtime.registry import Actor, ToolSpec, register

#: Bounds on what a tool hands back. The model reads every byte of a tool
#: result, and a result nobody can read to the end is not more informative.
_DEFAULT_LIMIT = 25
_MAX_LIMIT = 100


#: Pages of bills a filtered bill search will read before saying it stopped.
_MAX_BILL_PAGES = 10


def _totals_by_currency(rows: list[Any], *fields: str) -> dict[str, dict[str, str]]:
    """Exact sums per currency, as strings.

    The model is told never to add money up itself, so any figure it might
    need to quote about a list has to arrive here, computed in Decimal. Totals
    are never mixed across currencies.
    """
    sums: dict[str, dict[str, Decimal]] = {}
    for row in rows:
        bucket = sums.setdefault(str(row.currency), {name: Decimal("0") for name in fields})
        for name in fields:
            bucket[name] += Decimal(str(getattr(row, name)))
    return {
        currency: {name: str(value) for name, value in bucket.items()}
        for currency, bucket in sums.items()
    }


def _date(value: str | None, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-tool-input",
            title="Invalid date",
            detail=f"{field} must be a date as YYYY-MM-DD.",
        ) from None


def _limit(value: Any) -> int:
    try:
        return max(1, min(int(value), _MAX_LIMIT))
    except (TypeError, ValueError):
        return _DEFAULT_LIMIT


async def _business_access(
    session: AsyncSession, *, business_id: UUID, actor: Actor
) -> BusinessAccess:
    """The access a service function expects.

    A person's access carries their membership. An agent's does not — it has
    no membership, so any `require_permission` made with it refuses. That is
    the point: a read tool can use it, a write path cannot be satisfied by it.
    """
    if actor.access is not None:
        return actor.access
    row = (await session.execute(text("""
        SELECT id, legal_name, display_name, slug::text AS slug, business_type,
               country_code::text AS country_code, timezone,
               base_currency::text AS base_currency, status
        FROM amoeba.businesses
        WHERE id = :bid
    """), {"bid": business_id})).mappings().one_or_none()
    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="business-not-found",
            title="Business not found",
            detail="The business does not exist or is not available.",
        )
    return BusinessAccess(membership_id=None, business=BusinessRead(**dict(row)))  # type: ignore[arg-type]


# ── Low: read-only ────────────────────────────────────────────────────────────


async def _search_records(
    session: AsyncSession, *, business_id: UUID, actor: Actor, query: str
) -> dict:
    from amoeba_api.services.search import search_business

    return await search_business(session, business_id=business_id, query=query)


async def _trial_balance(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    as_of: str | None = None,
) -> dict:
    # The trial balance query lives in its route. Calling the route function
    # keeps one definition of "the books" — the posted-only filter included —
    # rather than a second copy here that could drift from what people see.
    from amoeba_api.api.v1.endpoints.accounting import get_trial_balance

    access = await _business_access(session, business_id=business_id, actor=actor)
    report = await get_trial_balance(
        access=access,
        session=session,
        as_of=date.fromisoformat(as_of) if as_of else None,
        currency=None,
        include_zero_balance=False,
    )
    return report.data.model_dump(mode="json")


async def _review_queue(
    session: AsyncSession, *, business_id: UUID, actor: Actor, status: str = "open"
) -> dict:
    from amoeba_api.services.tax_periods import list_review_items

    items = await list_review_items(session, business_id=business_id, status=status)
    return {"status": status, "count": len(items), "items": items[:_MAX_LIMIT]}


async def _invoices_open(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    limit: int = _DEFAULT_LIMIT,
    overdue_only: bool = False,
) -> dict:
    from amoeba_api.services.invoices import list_invoices_for_business

    access = await _business_access(session, business_id=business_id, actor=actor)
    invoices = await list_invoices_for_business(
        session, business_id=business_id, business_name=access.business.display_name
    )
    # Open means still owed or not yet issued: a paid or voided invoice is
    # history, and offering it as something to act on invites acting on it.
    open_invoices = [
        invoice
        for invoice in invoices
        if invoice.status in {"draft", "posted"} and invoice.amount_due > Decimal("0")
    ]
    today = date.today()
    if overdue_only:
        # Overdue means issued, still owed, and past its due date. A draft has
        # not been sent, so nothing about it can be late yet.
        open_invoices = [
            invoice
            for invoice in open_invoices
            if invoice.status == "posted" and invoice.due_date is not None and invoice.due_date < today
        ]
    capped = open_invoices[: _limit(limit)]
    return {
        "as_of": today.isoformat(),
        "overdue_only": overdue_only,
        "count": len(open_invoices),
        "returned": len(capped),
        "totals_by_currency": _totals_by_currency(open_invoices, "total", "amount_due"),
        "invoices": [invoice.model_dump(mode="json") for invoice in capped],
    }


async def _bank_transactions_recent(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    limit: int = _DEFAULT_LIMIT,
    bank_account_id: str | None = None,
    unmatched_only: bool = False,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    from amoeba_api.services.reconciliation import (
        list_bank_accounts,
        list_bank_transactions,
    )

    accounts = await list_bank_accounts(session, business_id=business_id)
    if bank_account_id:
        accounts = [a for a in accounts if str(a["id"]) == str(bank_account_id)]
    rows: list[dict[str, Any]] = []
    for account in accounts:
        # Every line in the window, not the newest 500: the window is how a
        # long statement history gets read a slice at a time.
        for row in await list_bank_transactions(
            session, business_id=business_id, bank_account_id=account["id"],
            limit=100_000,
            date_from=_date(date_from, "date_from"), date_to=_date(date_to, "date_to"),
        ):
            if unmatched_only and (row["matched_in"] or row["journal_entry_id"]):
                continue
            rows.append({**row, "bank_account_name": account["account_name"]})
    rows.sort(key=lambda r: (r["transaction_date"], r["created_at"]), reverse=True)
    shown = rows[: _limit(limit)]
    result: dict[str, Any] = {
        "returned": len(shown), "matching": len(rows), "transactions": shown,
    }
    if len(rows) > len(shown):
        # Newest first, so the rest are older: narrow date_to to reach them.
        result["older_not_shown"] = len(rows) - len(shown)
        result["next_date_to"] = str(shown[-1]["transaction_date"])
    return result


async def _profit_and_loss(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    # The same route function the Finance screen calls, for the same reason
    # as the trial balance: one definition of the books, posted entries only.
    from amoeba_api.api.v1.endpoints.accounting import get_profit_loss

    access = await _business_access(session, business_id=business_id, actor=actor)
    report = await get_profit_loss(
        access=access,
        session=session,
        date_from=_date(date_from, "date_from"),
        date_to=_date(date_to, "date_to"),
        currency=None,
    )
    return report.data.model_dump(mode="json")


async def _bills_list(
    session: AsyncSession,
    *,
    business_id: UUID,
    actor: Actor,
    vendor: str | None = None,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> dict:
    from amoeba_api.services.vendor_bills import list_bills

    start, end = _date(date_from, "date_from"), _date(date_to, "date_to")
    needle = (vendor or "").strip().lower()
    matched: list[Any] = []
    cursor: str | None = None
    complete = True
    # The list is paged newest first. Vendor and date are filters a person
    # applies by reading the list; reading it here, page by page, keeps the
    # service function the only query for bills.
    for _page in range(_MAX_BILL_PAGES):
        items, cursor = await list_bills(
            session, business_id=business_id, status=status, limit=_MAX_LIMIT, cursor=cursor
        )
        for bill in items:
            if needle and needle not in (bill.vendor_name or "").lower():
                continue
            if start and (bill.bill_date is None or bill.bill_date < start):
                continue
            if end and (bill.bill_date is None or bill.bill_date > end):
                continue
            matched.append(bill)
        if cursor is None:
            break
    else:
        complete = cursor is None
    capped = matched[: _limit(limit)]
    return {
        "count": len(matched),
        "returned": len(capped),
        #: False when there were more bills than this tool reads; the totals
        #: then cover only the bills it read, and the model must say so.
        "complete": complete,
        "totals_by_currency": _totals_by_currency(matched, "total", "amount_due"),
        "bills": [bill.model_dump(mode="json") for bill in capped],
    }


async def _bills_get(
    session: AsyncSession, *, business_id: UUID, actor: Actor, bill_id: str
) -> dict:
    from amoeba_api.core.config import get_settings
    from amoeba_api.services.tax_periods import list_review_items
    from amoeba_api.services.vendor_bills import get_bill_detail

    try:
        parsed = UUID(str(bill_id))
    except ValueError:
        raise ApplicationError(
            status_code=422,
            problem_type="invalid-tool-input",
            title="Invalid bill id",
            detail="bill_id must be a bill's id as returned by another tool.",
        ) from None
    # What the bill screen would offer this caller. An agent has no
    # membership, so it is offered nothing.
    can_write = False
    if actor.access is not None and actor.access.membership_id is not None:
        can_write = await has_permission(actor.access, "vendor_bills.write", session, get_settings())
    detail = await get_bill_detail(session, business_id=business_id, bill_id=parsed, can_write=can_write)
    holds = [
        item
        for item in await list_review_items(session, business_id=business_id, status="open")
        if item["source_type"] == "vendor_bill" and str(item["source_id"]) == str(parsed)
    ]
    return {"bill": detail.model_dump(mode="json"), "open_review_items": holds}


# ── Medium: drafts a person must still act on ─────────────────────────────────


async def _accounting_propose(
    session: AsyncSession, *, business_id: UUID, actor: Actor
) -> dict:
    """Draft fixes for held documents. Proposals only — nothing posts.

    Promoted rules are not applied here: applying one posts, and the existing
    `/accounting/agent/run` route does that under a person's principal.
    """
    from amoeba_api.services.accounting_agent import list_proposals, propose_for_open_items

    created = await propose_for_open_items(session, business_id=business_id)
    pending = await list_proposals(session, business_id=business_id, status="pending")
    return {
        "created": [str(proposal_id) for proposal_id in created],
        "pending_count": len(pending),
        "pending": pending[:_MAX_LIMIT],
    }


# ── High: leaves the system — only ever runs as an approving person ──────────


async def _invoice_send(
    session: AsyncSession, *, business_id: UUID, actor: Actor, invoice_id: str
) -> dict:
    """Send an invoice to its customer, as the person who approved it.

    Refuses outright when not run as a person. The executor always runs it that
    way; the check is here as well so that a mistake in the runtime fails
    closed instead of mailing a customer on an agent's say-so.
    """
    from amoeba_api.core.config import get_settings
    from amoeba_api.schemas.invoices import InvoiceTransition
    from amoeba_api.services.invoices import get_invoice_detail, send_invoice

    if actor.kind != "user" or actor.access is None or actor.principal is None:
        raise ApplicationError(
            status_code=403,
            problem_type="approval-required",
            title="Approval required",
            detail="Sending an invoice needs a person's approval.",
        )
    await require_permission(actor.access, "invoices.write", session, get_settings())
    current = await get_invoice_detail(
        session, business_id=business_id, invoice_id=UUID(str(invoice_id))
    )
    detail = await send_invoice(
        session,
        access=actor.access,
        invoice_id=current.id,
        payload=InvoiceTransition(expected_version=current.version),
        principal=actor.principal,
        request_id=actor.request_id,
    )
    return {
        "invoice_id": str(detail.id),
        "invoice_number": detail.invoice_number,
        "sent_at": detail.sent_at.isoformat() if detail.sent_at else None,
        "status": detail.status,
    }


# ── Registration ──────────────────────────────────────────────────────────────


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


BUILTIN_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="search.records",
        name="Search records",
        description=(
            "Find customers, vendors, products, invoices, bills, orders, posted "
            "journal entries and bank transactions whose names, numbers or "
            "descriptions contain the query. Returns up to 5 matches per kind."
        ),
        risk="low",
        input_schema=_schema(
            {"query": {"type": "string", "description": "At least 2 characters."}},
            ["query"],
        ),
        handler=_search_records,
    ),
    ToolSpec(
        key="accounting.trial_balance",
        name="Trial balance",
        description=(
            "The trial balance from posted journal entries only, in the "
            "business's base currency. Amounts are decimal strings."
        ),
        risk="low",
        input_schema=_schema(
            {"as_of": {"type": "string", "description": "YYYY-MM-DD; defaults to today."}}
        ),
        handler=_trial_balance,
    ),
    ToolSpec(
        key="accounting.review_queue",
        name="Accounting review queue",
        description=(
            "Documents held back from posting and why (missing tax code, locked "
            "period, and so on)."
        ),
        risk="low",
        input_schema=_schema(
            {"status": {"type": "string", "enum": ["open", "resolved"]}}
        ),
        handler=_review_queue,
    ),
    ToolSpec(
        key="invoices.list_open",
        name="Open invoices",
        description=(
            "Draft and posted invoices that still have an amount due, newest "
            "first. Includes each invoice's id, number, customer, due date and "
            "amounts, the count, and exact totals per currency. With "
            "overdue_only, only posted invoices past their due date."
        ),
        risk="low",
        input_schema=_schema(
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_LIMIT},
                "overdue_only": {"type": "boolean"},
            }
        ),
        handler=_invoices_open,
    ),
    ToolSpec(
        key="accounting.profit_and_loss",
        name="Profit and loss",
        description=(
            "Income and expenses by ledger account from posted journal entries "
            "only, for a date range, in the business's base currency, with "
            "section totals and net profit. Amounts are decimal strings. Use it "
            "for questions about what was earned or spent over a period."
        ),
        risk="low",
        input_schema=_schema(
            {
                "date_from": {"type": "string", "description": "YYYY-MM-DD; defaults to 1 January this year."},
                "date_to": {"type": "string", "description": "YYYY-MM-DD; defaults to today."},
            }
        ),
        handler=_profit_and_loss,
    ),
    ToolSpec(
        key="bills.list",
        name="Vendor bills",
        description=(
            "Vendor bills, newest first, optionally filtered by vendor name "
            "(contains), status, and bill date range. Returns each bill's id, "
            "number, vendor, dates and amounts, the count, and exact totals per "
            "currency. complete is false when not every bill could be read."
        ),
        risk="low",
        input_schema=_schema(
            {
                "vendor": {"type": "string"},
                "status": {"type": "string", "enum": ["draft", "posted", "partial", "paid", "void"]},
                "date_from": {"type": "string", "description": "YYYY-MM-DD, bill date on or after."},
                "date_to": {"type": "string", "description": "YYYY-MM-DD, bill date on or before."},
                "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_LIMIT},
            }
        ),
        handler=_bills_list,
    ),
    ToolSpec(
        key="bills.get",
        name="Vendor bill detail",
        description=(
            "One vendor bill with its lines and amounts, and any open review "
            "items holding it back from posting (the reason it is held)."
        ),
        risk="low",
        input_schema=_schema({"bill_id": {"type": "string"}}, ["bill_id"]),
        handler=_bills_get,
    ),
    ToolSpec(
        key="bank.transactions_recent",
        name="Recent bank transactions",
        description=(
            "The most recent imported bank transactions across the business's "
            "bank accounts, or one account when bank_account_id is given. Each says "
            "matched_in (the reconciliation that cleared it) and journal_entry_id "
            "(the entry that booked it). unmatched_only leaves out lines with "
            "either, which is what bank_transactions_categorize takes. Newest first; "
            "date_from and date_to (YYYY-MM-DD) pick a window, and when more lines "
            "match than limit, older_not_shown says how many and next_date_to "
            "where to continue."
        ),
        risk="low",
        input_schema=_schema(
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_LIMIT},
                "bank_account_id": {"type": "string"},
                "unmatched_only": {"type": "boolean"},
                "date_from": {"type": "string", "description": "YYYY-MM-DD; optional."},
                "date_to": {"type": "string", "description": "YYYY-MM-DD; optional."},
            }
        ),
        handler=_bank_transactions_recent,
    ),
    ToolSpec(
        key="accounting.propose",
        name="Draft accounting fixes",
        description=(
            "Diagnose every open item in the review queue and draft a proposed "
            "fix for each one that has a responsible fix. Proposals wait for a "
            "person to approve; nothing is posted."
        ),
        risk="medium",
        input_schema=_schema({}),
        handler=_accounting_propose,
    ),
    ToolSpec(
        key="invoices.send",
        name="Send invoice",
        description=(
            "Email an invoice to its customer. This leaves the business, so it "
            "is never done directly: calling it asks a person to approve the "
            "send, and they may decline."
        ),
        risk="high",
        input_schema=_schema({"invoice_id": {"type": "string"}}, ["invoice_id"]),
        handler=_invoice_send,
        permission_key="invoices.write",
        resource_type="invoice",
        resource_id_field="invoice_id",
    ),
)

for _spec in BUILTIN_TOOLS:
    register(_spec)
