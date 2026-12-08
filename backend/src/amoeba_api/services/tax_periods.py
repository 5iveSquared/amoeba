"""Tax periods and the accounting review queue.

A period is never a precondition. `resolve_or_create_period` creates the month
containing the document's own date if nothing covers it, so configuration can
never block someone from getting work into the system.

`locked` is the one deliberate control, and it is reversible. Posting into a
locked period does not fail — it holds the document in the review queue, which
is where an unlock later releases it from.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.tax import TaxHold, monthly_period_bounds


#: Statuses that accept new tax activity. `under_review`, `frozen` and `filed`
#: belong to the Tax Prep workflow and are not reachable yet.
_ACCEPTS_POSTING = {"open"}


def _error(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


async def resolve_or_create_period(
    session: AsyncSession, *, business_id: UUID, on_date: date, jurisdiction: str | None = None
) -> dict[str, Any]:
    """The period containing `on_date`, created on demand if absent.

    Returns the period row. The caller checks its status — this function does
    not refuse a locked period, because knowing the period is what lets the
    caller write a useful hold reason.
    """
    row = (await session.execute(text("""
        SELECT id, period_code, status, starts_on, ends_on
        FROM amoeba.tax_periods
        WHERE business_id = :bid
          AND :on_date BETWEEN starts_on AND ends_on
          AND COALESCE(jurisdiction, '') = COALESCE(:jurisdiction, '')
        ORDER BY starts_on
        LIMIT 1
    """), {
        "bid": business_id, "on_date": on_date, "jurisdiction": jurisdiction,
    })).mappings().one_or_none()
    if row is not None:
        return dict(row)

    starts_on, ends_on, period_code = monthly_period_bounds(on_date)
    # ON CONFLICT covers the race where two concurrent postings both find no
    # period and both try to create the same month.
    created = (await session.execute(text("""
        INSERT INTO amoeba.tax_periods (
            business_id, tax_year, period_code, starts_on, ends_on,
            status, jurisdiction
        ) VALUES (
            :bid, :tax_year, :period_code, :starts_on, :ends_on,
            'open', :jurisdiction
        )
        ON CONFLICT (business_id, period_code) DO UPDATE
            SET updated_at = now()
        RETURNING id, period_code, status, starts_on, ends_on
    """), {
        "bid": business_id,
        "tax_year": on_date.year,
        "period_code": period_code,
        "starts_on": starts_on,
        "ends_on": ends_on,
        "jurisdiction": jurisdiction,
    })).mappings().one()
    return dict(created)


def assert_period_accepts_posting(period: dict[str, Any]) -> None:
    """Hold — never reject — when the period will not accept new activity."""
    if period["status"] not in _ACCEPTS_POSTING:
        raise TaxHold(
            "period_locked",
            f"Tax period {period['period_code']} is {period['status']}. "
            "Unlock it to post, or move the document to an open period.",
        )


async def list_periods(session: AsyncSession, *, business_id: UUID) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT id, period_code, tax_year, starts_on, ends_on, status, basis,
               jurisdiction, locked_at, created_at
        FROM amoeba.tax_periods
        WHERE business_id = :bid
        ORDER BY starts_on DESC
    """), {"bid": business_id})).mappings().all()
    return [dict(row) for row in rows]


async def set_period_lock(
    session: AsyncSession,
    *,
    business_id: UUID,
    period_id: UUID,
    locked: bool,
    principal: Principal,
) -> dict[str, Any]:
    """Lock or unlock a period.

    Locking is reversible by design — that is what separates it from the
    freeze/file transitions the Tax Prep workflow will add later.
    """
    current = (await session.execute(text("""
        SELECT id, period_code, status FROM amoeba.tax_periods
        WHERE business_id = :bid AND id = :period_id
        FOR UPDATE
    """), {"bid": business_id, "period_id": period_id})).mappings().one_or_none()
    if current is None:
        raise _error(
            "tax-period-not-found", "Tax period not found",
            "The requested tax period is not available.", 404,
        )
    # Freezing and filing belong to a workflow that does not exist yet; a lock
    # toggle must not quietly reopen a period that reached one of them.
    if current["status"] in {"under_review", "frozen", "filed"}:
        raise _error(
            "tax-period-not-lockable",
            "Tax period is in a Tax Prep state",
            f"Period {current['period_code']} is {current['status']} and cannot "
            "be locked or unlocked directly.",
        )

    updated = (await session.execute(text("""
        UPDATE amoeba.tax_periods
        SET status = :status,
            locked_at = CASE WHEN :locked THEN now() ELSE NULL END,
            locked_by_user_id = CASE WHEN :locked THEN CAST(:user_id AS uuid) ELSE NULL END,
            updated_at = now()
        WHERE business_id = :bid AND id = :period_id
        RETURNING id, period_code, tax_year, starts_on, ends_on, status, basis,
                  jurisdiction, locked_at, created_at
    """), {
        "bid": business_id,
        "period_id": period_id,
        "locked": locked,
        "status": "locked" if locked else "open",
        "user_id": principal.profile_id,
    })).mappings().one()
    return dict(updated)


# ---------------------------------------------------------------------------
# The review queue
# ---------------------------------------------------------------------------


async def record_review_item(
    session: AsyncSession,
    *,
    business_id: UUID,
    source_type: str,
    source_id: UUID,
    hold: TaxHold,
    source_line_id: UUID | None = None,
) -> UUID:
    """Hold a document for review instead of refusing it.

    Re-raising the same hold for the same document and reason must not pile up
    duplicates, so an open item for that combination is reused.
    """
    existing = (await session.execute(text("""
        SELECT id FROM amoeba.accounting_review_items
        WHERE business_id = :bid AND source_type = :source_type
          AND source_id = :source_id AND reason_code = :reason_code
          AND source_line_id IS NOT DISTINCT FROM :line_id
          AND status = 'open'
        LIMIT 1
    """), {
        "bid": business_id, "source_type": source_type, "source_id": source_id,
        "reason_code": hold.reason_code, "line_id": source_line_id,
    })).scalar_one_or_none()
    if existing is not None:
        await session.execute(text("""
            UPDATE amoeba.accounting_review_items
            SET detail = :detail, updated_at = now()
            WHERE business_id = :bid AND id = :id
        """), {"bid": business_id, "id": existing, "detail": hold.detail})
        return existing

    return (await session.execute(text("""
        INSERT INTO amoeba.accounting_review_items (
            business_id, source_type, source_id, source_line_id,
            reason_code, detail
        ) VALUES (
            :bid, :source_type, :source_id, :line_id, :reason_code, :detail
        ) RETURNING id
    """), {
        "bid": business_id, "source_type": source_type, "source_id": source_id,
        "line_id": source_line_id, "reason_code": hold.reason_code,
        "detail": hold.detail,
    })).scalar_one()


async def list_review_items(
    session: AsyncSession, *, business_id: UUID, status: str = "open"
) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT id, source_type, source_id, source_line_id, reason_code, detail,
               status, resolution, resolved_at, created_at
        FROM amoeba.accounting_review_items
        WHERE business_id = :bid
          AND (CAST(:status AS text) IS NULL OR status = :status)
        ORDER BY created_at DESC
    """), {"bid": business_id, "status": status})).mappings().all()
    return [dict(row) for row in rows]


async def clear_review_items(
    session: AsyncSession,
    *,
    business_id: UUID,
    source_type: str,
    source_id: UUID,
    resolution: str,
    principal: Principal,
) -> int:
    """Resolve every open hold on a document, once it posts successfully."""
    result = await session.execute(text("""
        UPDATE amoeba.accounting_review_items
        SET status = 'resolved', resolution = :resolution,
            resolved_at = now(), resolved_by_user_id = :user_id,
            updated_at = now()
        WHERE business_id = :bid AND source_type = :source_type
          AND source_id = :source_id AND status = 'open'
    """), {
        "bid": business_id, "source_type": source_type, "source_id": source_id,
        "resolution": resolution, "user_id": principal.profile_id,
    })
    return result.rowcount or 0
