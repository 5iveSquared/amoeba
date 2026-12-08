"""Tax computation, account routing, and tax transaction recording.

Two rules shape this module.

**Nothing is rejected.** A document whose tax cannot be resolved — no code, no
rate in effect, two overlapping rates, a locked period — is not refused. The
caller catches :class:`TaxHold`, records a review item, and leaves the document
unposted. The only hard failures left in the accounting path are an unbalanced
entry, a cross-tenant reference, and a version conflict, none of which a person
could resolve from a queue.

**A reversal is a negated row.** `tax_transactions` amounts are sign-consistent
rather than non-negative (migration 0042), so undoing a posting writes the
mirror of what it reported and a period's net tax stays a plain ``SUM``.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


#: Every currency Amoeba handles is two-decimal.
_CENTS = Decimal("0.01")


class TaxHold(Exception):
    """Raised when a document cannot be taxed cleanly and must be held.

    This is deliberately not an `ApplicationError`. It never becomes an HTTP
    problem response: the caller turns it into a review item and returns the
    document in a held state.
    """

    def __init__(self, reason_code: str, detail: str) -> None:
        super().__init__(detail)
        self.reason_code = reason_code
        self.detail = detail


class TaxConfigurationIncomplete(TaxHold):
    """The tax code exists but does not name the account its posting needs."""


@dataclass(frozen=True)
class TaxCodeConfig:
    """Everything a posting needs to know about one tax code."""

    id: UUID
    tax_code: str
    direction: str
    recoverability_percent: Decimal
    input_tax_account_id: UUID | None
    output_tax_account_id: UUID | None
    nonrecoverable_tax_account_id: UUID | None
    jurisdiction: str | None
    reporting_category: str | None


# ---------------------------------------------------------------------------
# Pure arithmetic — no session, no I/O
# ---------------------------------------------------------------------------


def compute_tax(taxable: Decimal, rate: Decimal) -> Decimal:
    """Tax on a taxable amount, rounded half-up to the minor unit.

    Half-up rather than Python's default half-even: bankers' rounding is right
    for large statistical aggregates and wrong for a line on a document a
    customer will read and check by hand.
    """
    return (Decimal(taxable) * Decimal(rate)).quantize(_CENTS, rounding=ROUND_HALF_UP)


def split_recoverable(tax_amount: Decimal, recoverability_percent: Decimal) -> tuple[Decimal, Decimal]:
    """Split tax into (recoverable, nonrecoverable).

    Only the recoverable share is rounded; the nonrecoverable share is whatever
    is left. Rounding both independently would let them drift a cent apart from
    the tax they came from, and that cent would land in the journal entry as an
    imbalance.
    """
    tax_amount = Decimal(tax_amount)
    recoverable = (
        tax_amount * Decimal(recoverability_percent) / Decimal("100")
    ).quantize(_CENTS, rounding=ROUND_HALF_UP)
    return recoverable, tax_amount - recoverable


def input_tax_routing(
    config: TaxCodeConfig, *, line_expense_account_id: UUID | None
) -> tuple[UUID | None, UUID | None]:
    """Return (recoverable account, nonrecoverable account) for input tax.

    Nonrecoverable tax falls back to the line's own expense account: tax you
    cannot reclaim is part of the cost of the thing you bought, not a separate
    asset. That is the correct treatment, not a convenience.

    A fully non-recoverable code needs no recoverable account, and asking for
    one would be wrong rather than merely strict. Under VAT, tax paid on a
    purchase is reclaimable and belongs in an asset account until it is. US
    sales tax is not reclaimable at all — it is simply part of the cost — so a
    US business has no "input tax recoverable" account to name, and demanding
    one would hold every sales-tax purchase over a piece of configuration that
    should not exist.
    """
    nonrecoverable = config.nonrecoverable_tax_account_id or line_expense_account_id
    if config.recoverability_percent == 0:
        return None, nonrecoverable
    if config.input_tax_account_id is None:
        raise TaxConfigurationIncomplete(
            "no_tax_account",
            f"Tax code {config.tax_code} reclaims "
            f"{config.recoverability_percent}% of its tax but has no input tax "
            "account to reclaim it into.",
        )
    return config.input_tax_account_id, nonrecoverable


def output_tax_routing(config: TaxCodeConfig) -> UUID:
    if config.output_tax_account_id is None:
        raise TaxConfigurationIncomplete(
            "no_tax_account",
            f"Tax code {config.tax_code} has no output tax account configured.",
        )
    return config.output_tax_account_id


def monthly_period_bounds(on_date: date) -> tuple[date, date, str]:
    """The month containing `on_date`, as (starts_on, ends_on, period_code)."""
    last_day = calendar.monthrange(on_date.year, on_date.month)[1]
    return (
        date(on_date.year, on_date.month, 1),
        date(on_date.year, on_date.month, last_day),
        f"{on_date.year:04d}-{on_date.month:02d}",
    )


# ---------------------------------------------------------------------------
# Resolution against the database
# ---------------------------------------------------------------------------


async def list_tax_codes(
    session: AsyncSession, *, business_id: UUID, direction: str | None = None
) -> list[dict[str, Any]]:
    """Selectable tax codes for this business, newest naming first.

    Only active, unarchived codes that have a rate in effect today: a code a
    person can pick but which cannot resolve to a rate would be an invoice the
    server then refuses, which is a worse answer than not offering it.
    """
    rows = (await session.execute(text("""
        SELECT code.id, code.tax_code, code.name, code.direction
        FROM amoeba.tax_codes AS code
        WHERE code.business_id = :bid
          AND code.active AND code.archived_at IS NULL
          AND (CAST(:direction AS text) IS NULL OR code.direction = :direction)
          AND EXISTS (
              SELECT 1 FROM amoeba.tax_rates AS rate
              WHERE rate.business_id = code.business_id
                AND rate.tax_code_id = code.id
                AND rate.active AND rate.archived_at IS NULL
                AND NOT rate.price_included
                AND (rate.effective_from IS NULL OR rate.effective_from <= CURRENT_DATE)
                AND (rate.effective_to IS NULL OR rate.effective_to >= CURRENT_DATE)
          )
        ORDER BY code.tax_code
    """), {"bid": business_id, "direction": direction})).mappings().all()
    return [dict(row) for row in rows]


async def load_tax_code(
    session: AsyncSession, *, business_id: UUID, tax_code_id: UUID
) -> TaxCodeConfig:
    row = (await session.execute(text("""
        SELECT id, tax_code, direction, recoverability_percent,
               input_tax_account_id, output_tax_account_id,
               nonrecoverable_tax_account_id, jurisdiction, reporting_category,
               active, archived_at
        FROM amoeba.tax_codes
        WHERE business_id = :bid AND id = :tax_code_id
    """), {"bid": business_id, "tax_code_id": tax_code_id})).mappings().one_or_none()

    # A tax code belonging to another business simply does not exist here. The
    # query is already tenant-scoped, so this is the same branch as a typo.
    if row is None:
        raise TaxHold(
            "no_tax_code",
            "The line names a tax code that does not exist in this business.",
        )
    if not row["active"] or row["archived_at"] is not None:
        raise TaxHold(
            "no_tax_code",
            f"Tax code {row['tax_code']} is archived or inactive.",
        )
    return TaxCodeConfig(
        id=row["id"],
        tax_code=row["tax_code"],
        direction=row["direction"],
        recoverability_percent=Decimal(str(row["recoverability_percent"])),
        input_tax_account_id=row["input_tax_account_id"],
        output_tax_account_id=row["output_tax_account_id"],
        nonrecoverable_tax_account_id=row["nonrecoverable_tax_account_id"],
        jurisdiction=row["jurisdiction"],
        reporting_category=row["reporting_category"],
    )


async def resolve_tax_rate(
    session: AsyncSession, *, business_id: UUID, tax_code_id: UUID, on_date: date
) -> tuple[Decimal, UUID]:
    """The rate in effect on `on_date`, as (rate, tax_rate_id).

    Overlapping windows are held rather than resolved by ``ORDER BY ... LIMIT
    1``. Two rates claiming one date is a configuration defect, and silently
    picking one would make the posted figure depend on row ordering.
    """
    rows = (await session.execute(text("""
        SELECT id, rate, price_included
        FROM amoeba.tax_rates
        WHERE business_id = :bid AND tax_code_id = :tax_code_id
          AND active = true AND archived_at IS NULL
          AND (effective_from IS NULL OR effective_from <= :on_date)
          AND (effective_to IS NULL OR effective_to >= :on_date)
    """), {
        "bid": business_id, "tax_code_id": tax_code_id, "on_date": on_date,
    })).mappings().all()

    if not rows:
        raise TaxHold(
            "no_effective_rate",
            f"No tax rate is in effect on {on_date} for this tax code.",
        )
    if len(rows) > 1:
        raise TaxHold(
            "ambiguous_rate",
            f"{len(rows)} tax rates claim {on_date} for this tax code. "
            "Correct the effective dates so exactly one applies.",
        )

    row = rows[0]
    if row["price_included"]:
        raise TaxHold(
            "tax_inclusive_unsupported",
            "This rate is tax-inclusive, which is not supported yet. Use a "
            "tax-exclusive rate, or record the tax separately.",
        )
    return Decimal(str(row["rate"])), row["id"]


async def record_tax_transaction(
    session: AsyncSession,
    *,
    business_id: UUID,
    tax_period_id: UUID,
    source_type: str,
    source_id: UUID,
    journal_entry_id: UUID | None,
    journal_line_id: UUID | None,
    config: TaxCodeConfig,
    taxable_amount: Decimal,
    tax_amount: Decimal,
    recoverable_amount: Decimal,
    currency: str,
    transaction_date: date,
    reporting_metadata: dict[str, Any] | None = None,
) -> UUID:
    """Write one tax transaction row.

    `reporting_metadata` carries the rate that produced these figures, so a
    later edit to `tax_rates` cannot restate a period that is already posted.
    """
    import json

    metadata = dict(reporting_metadata or {})
    metadata.setdefault("tax_code", config.tax_code)
    if config.reporting_category:
        metadata.setdefault("reporting_category", config.reporting_category)

    return (await session.execute(text("""
        INSERT INTO amoeba.tax_transactions (
            business_id, tax_period_id, source_type, source_id,
            journal_entry_id, journal_line_id, tax_code_id, direction,
            taxable_amount, tax_amount, recoverable_amount,
            currency, transaction_date, reporting_metadata
        ) VALUES (
            :bid, :period_id, :source_type, :source_id,
            :entry_id, :line_id, :tax_code_id, :direction,
            :taxable, :tax, :recoverable,
            :currency, :transaction_date, CAST(:metadata AS jsonb)
        ) RETURNING id
    """), {
        "bid": business_id,
        "period_id": tax_period_id,
        "source_type": source_type,
        "source_id": source_id,
        "entry_id": journal_entry_id,
        "line_id": journal_line_id,
        "tax_code_id": config.id,
        "direction": config.direction,
        "taxable": taxable_amount,
        "tax": tax_amount,
        "recoverable": recoverable_amount,
        "currency": currency,
        "transaction_date": transaction_date,
        "metadata": json.dumps(metadata),
    })).scalar_one()
