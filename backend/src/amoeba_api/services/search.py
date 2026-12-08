"""Finding a record when you know something about it but not where it lives.

The home screen has carried an "Ask Amoeba anything" box since the first build,
labelled `Preview · Read-only`, with nothing behind it. This is what it does.

It is a finder, not an oracle. Given a vendor name, an invoice number or a
fragment of a description it returns the matching records and where they are —
it does not answer questions, total anything, or infer. That distinction is
deliberate: an interface that looks like it reasons about your books, and is
occasionally wrong about money, is worse than one that plainly just looks things
up.

Every query is bounded and business-scoped. Nothing here is a full-text index —
at these volumes (hundreds to low thousands of rows per business) a bounded
`ILIKE` across the columns a person would actually search is both fast enough
and honest about what it matches.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

#: Per entity. Enough to recognise the thing you meant, few enough that the
#: response stays small and the screen stays readable. Someone who needs the
#: full list wants that entity's own screen, which is one click from here.
_PER_ENTITY_LIMIT = 5

#: Below this a query matches most of the database and the results are noise.
MINIMUM_QUERY_LENGTH = 2


def _escape(term: str) -> str:
    """Neutralise LIKE wildcards so a literal % or _ matches itself.

    Without this, searching for "50%" returns everything containing "50", which
    looks like a broken search rather than a pattern being interpreted.
    """
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _money(value: Any) -> str | None:
    """Money as a string, never a float — same rule as everywhere else."""
    return None if value is None else str(Decimal(str(value)))


async def search_business(
    session: AsyncSession, *, business_id: UUID, query: str
) -> dict[str, Any]:
    """Matching records across the entities a person actually looks for."""
    term = query.strip()
    if len(term) < MINIMUM_QUERY_LENGTH:
        return {"query": term, "groups": [], "too_short": True}

    pattern = f"%{_escape(term)}%"
    parameters = {"bid": business_id, "q": pattern, "limit": _PER_ENTITY_LIMIT}

    groups: list[dict[str, Any]] = []

    async def collect(label: str, view: str, sql: str, shape) -> None:
        rows = (await session.execute(text(sql), parameters)).mappings().all()
        if rows:
            groups.append(
                {"label": label, "view": view, "results": [shape(row) for row in rows]}
            )

    await collect(
        "Customers and vendors", "customers",
        """
        SELECT id, display_name, legal_name, party_type, status
        FROM amoeba.parties
        WHERE business_id = :bid
          AND (display_name ILIKE :q ESCAPE '\\' OR legal_name ILIKE :q ESCAPE '\\')
        ORDER BY display_name
        LIMIT :limit
        """,
        lambda row: {
            "id": str(row["id"]),
            "title": row["display_name"],
            "subtitle": row["legal_name"] or row["party_type"],
            "meta": row["status"],
        },
    )

    await collect(
        "Products", "products",
        """
        SELECT id, name, sku, product_type, status
        FROM amoeba.products
        WHERE business_id = :bid
          AND (name ILIKE :q ESCAPE '\\' OR sku ILIKE :q ESCAPE '\\'
               OR description ILIKE :q ESCAPE '\\')
        ORDER BY name
        LIMIT :limit
        """,
        lambda row: {
            "id": str(row["id"]),
            "title": row["name"],
            "subtitle": row["sku"] or row["product_type"],
            "meta": row["status"],
        },
    )

    await collect(
        "Invoices", "invoices",
        """
        SELECT i.id, i.invoice_number, i.status, i.total, i.issue_date,
               p.display_name AS customer
        FROM amoeba.invoices i
        LEFT JOIN amoeba.parties p ON p.id = i.customer_id
        WHERE i.business_id = :bid
          AND (i.invoice_number ILIKE :q ESCAPE '\\'
               OR p.display_name ILIKE :q ESCAPE '\\')
        ORDER BY i.issue_date DESC NULLS LAST
        LIMIT :limit
        """,
        lambda row: {
            "id": str(row["id"]),
            "title": row["invoice_number"],
            "subtitle": row["customer"],
            "amount": _money(row["total"]),
            "date": row["issue_date"].isoformat() if row["issue_date"] else None,
            "meta": row["status"],
        },
    )

    await collect(
        "Bills", "bills",
        """
        SELECT b.id, b.bill_number, b.vendor_reference, b.status, b.total,
               b.bill_date, p.display_name AS vendor
        FROM amoeba.vendor_bills b
        LEFT JOIN amoeba.parties p ON p.id = b.vendor_id
        WHERE b.business_id = :bid
          AND (b.bill_number ILIKE :q ESCAPE '\\'
               OR b.vendor_reference ILIKE :q ESCAPE '\\'
               OR p.display_name ILIKE :q ESCAPE '\\')
        ORDER BY b.bill_date DESC NULLS LAST
        LIMIT :limit
        """,
        lambda row: {
            "id": str(row["id"]),
            "title": row["bill_number"] or row["vendor_reference"] or "Bill",
            "subtitle": row["vendor"],
            "amount": _money(row["total"]),
            "date": row["bill_date"].isoformat() if row["bill_date"] else None,
            "meta": row["status"],
        },
    )

    await collect(
        "Orders", "orders",
        """
        SELECT o.id, o.order_number, o.status, o.total, o.order_date,
               p.display_name AS customer
        FROM amoeba.orders o
        LEFT JOIN amoeba.parties p ON p.id = o.customer_id
        WHERE o.business_id = :bid
          AND (o.order_number ILIKE :q ESCAPE '\\'
               OR p.display_name ILIKE :q ESCAPE '\\')
        ORDER BY o.order_date DESC NULLS LAST
        LIMIT :limit
        """,
        lambda row: {
            "id": str(row["id"]),
            "title": row["order_number"],
            "subtitle": row["customer"],
            "amount": _money(row["total"]),
            "date": row["order_date"].isoformat() if row["order_date"] else None,
            "meta": row["status"],
        },
    )

    await collect(
        "Journal entries", "journal",
        """
        SELECT id, entry_number, description, reference, entry_date, status
        FROM amoeba.journal_entries
        WHERE business_id = :bid
          -- Posted only. A cancelled entry is not part of the books, and
          -- surfacing one in search is how a reversed figure gets quoted back
          -- as though it still stood.
          AND status = 'posted'
          AND (entry_number ILIKE :q ESCAPE '\\'
               OR description ILIKE :q ESCAPE '\\'
               OR reference ILIKE :q ESCAPE '\\')
        ORDER BY entry_date DESC NULLS LAST
        LIMIT :limit
        """,
        lambda row: {
            "id": str(row["id"]),
            "title": row["entry_number"],
            "subtitle": row["description"] or row["reference"],
            "date": row["entry_date"].isoformat() if row["entry_date"] else None,
            "meta": row["status"],
        },
    )

    await collect(
        "Bank transactions", "bank-accounts",
        """
        SELECT id, description, counterparty_name, amount, transaction_date
        FROM amoeba.bank_transactions
        WHERE business_id = :bid
          AND (description ILIKE :q ESCAPE '\\'
               OR counterparty_name ILIKE :q ESCAPE '\\')
        ORDER BY transaction_date DESC
        LIMIT :limit
        """,
        lambda row: {
            "id": str(row["id"]),
            "title": row["description"] or row["counterparty_name"] or "Transaction",
            "subtitle": row["counterparty_name"],
            "amount": _money(row["amount"]),
            "date": row["transaction_date"].isoformat() if row["transaction_date"] else None,
        },
    )

    return {
        "query": term,
        "groups": groups,
        "total": sum(len(group["results"]) for group in groups),
        #: Each group is capped, so a full group may be hiding more. Saying so
        #: is the difference between "these are the matches" and "these are some
        #: of them", and only one of those is true.
        "per_group_limit": _PER_ENTITY_LIMIT,
    }
