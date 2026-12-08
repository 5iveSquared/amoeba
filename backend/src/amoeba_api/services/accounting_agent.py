"""The accounting agent: diagnoses held documents and proposes fixes.

The agent never posts. It reads the review queue, works out what is wrong, and
writes a proposal carrying the exact journal and tax lines its fix would
produce. A human approves, and only then is the fix applied. That boundary is
the point of the whole design — an approved posting always traces to a person,
either because they approved the item or because they promoted the rule that
handled it.

Three properties make a proposal safe to approve:

* **Immutable.** Migration 0043 refuses any edit to what was proposed. A
  correction supersedes; it does not rewrite. So "what exactly did I approve"
  has an answer that cannot drift.
* **Expiring.** A proposal reasons about a document as it was. If the document
  changes, the reasoning may no longer hold, so proposals carry the version
  they reasoned over and go stale rather than remaining approvable.
* **Idempotent.** Diagnosing the same unchanged document twice reuses the
  pending proposal instead of stacking duplicates in someone's queue.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, UTC
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import tax as tax_service
from amoeba_api.services import tax_periods
from amoeba_api.services.tax import TaxHold as TaxHoldLike


#: How long a proposal stays approvable. Long enough to survive a weekend,
#: short enough that nobody approves a diagnosis of last month's data.
PROPOSAL_TTL = timedelta(days=7)


def _error(kind: str, title: str, detail: str, status_code: int = 409) -> ApplicationError:
    return ApplicationError(status_code=status_code, problem_type=kind, title=title, detail=detail)


def build_idempotency_key(
    *, source_type: str, source_id: UUID, reason_code: str, source_version: int | None, action: str
) -> str:
    """Identify one diagnosis of one version of one document.

    The document version is part of the key on purpose: re-diagnosing an
    unchanged document is the same proposal, but re-diagnosing an edited one is
    genuinely a new question.
    """
    raw = f"{source_type}:{source_id}:{reason_code}:{source_version}:{action}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:48]


def pattern_key_for(*, reason_code: str, source_type: str, discriminator: str | None) -> str:
    """The pattern a rule could later be promoted for.

    Deliberately narrow: a rule promoted for one vendor's missing tax code must
    not silently start answering for every vendor.
    """
    return f"{reason_code}:{source_type}:{discriminator or 'any'}"


# ---------------------------------------------------------------------------
# Diagnosis
# ---------------------------------------------------------------------------


async def _vendor_bill_context(
    session: AsyncSession, *, business_id: UUID, bill_id: UUID
) -> dict[str, Any] | None:
    row = (await session.execute(text("""
        SELECT vb.id, vb.bill_number, vb.vendor_id, vb.version, vb.currency,
               vb.bill_date, vb.subtotal, p.display_name AS vendor_name,
               -- The account the posting would actually charge, so the preview
               -- can name it rather than showing an unassigned line.
               (
                   SELECT vbl.expense_account_id
                   FROM amoeba.vendor_bill_lines vbl
                   WHERE vbl.business_id = vb.business_id
                     AND vbl.vendor_bill_id = vb.id
                     AND vbl.archived_at IS NULL
                     AND vbl.expense_account_id IS NOT NULL
                   ORDER BY vbl.line_number
                   LIMIT 1
               ) AS expense_account_id
        FROM amoeba.vendor_bills vb
        LEFT JOIN amoeba.parties p
          ON p.id = vb.vendor_id AND p.business_id = vb.business_id
        WHERE vb.business_id = :bid AND vb.id = :bill_id
    """), {"bid": business_id, "bill_id": bill_id})).mappings().one_or_none()
    return dict(row) if row else None


async def _suggest_tax_code_from_history(
    session: AsyncSession, *, business_id: UUID, vendor_id: UUID | None
) -> dict[str, Any] | None:
    """The tax code this vendor's bills have actually been posted under.

    History, not inference. If a vendor has been coded the same way ten times,
    that is evidence; a model's guess about a vendor it has never seen is not.
    """
    if vendor_id is None:
        return None
    row = (await session.execute(text("""
        SELECT tc.id, tc.tax_code, count(*) AS uses
        FROM amoeba.vendor_bill_lines vbl
        JOIN amoeba.vendor_bills vb
          ON vb.id = vbl.vendor_bill_id AND vb.business_id = vbl.business_id
        JOIN amoeba.tax_codes tc
          ON tc.id = vbl.tax_code_id AND tc.business_id = vbl.business_id
        WHERE vbl.business_id = :bid AND vb.vendor_id = :vendor_id
          AND vbl.tax_code_id IS NOT NULL
          AND vb.status IN ('posted', 'partial', 'paid')
          AND tc.active = true AND tc.archived_at IS NULL
        GROUP BY tc.id, tc.tax_code
        ORDER BY uses DESC, tc.tax_code
        LIMIT 1
    """), {"bid": business_id, "vendor_id": vendor_id})).mappings().one_or_none()
    return dict(row) if row else None


#: Currency figures shown to a person, always at the minor unit.
_CENTS = Decimal("0.01")


def _money(amount: Decimal) -> str:
    """Render a ledger amount for a human to read and check."""
    return str(Decimal(amount).quantize(_CENTS))


async def _account_labels(
    session: AsyncSession, *, business_id: UUID, account_ids: list[UUID | None]
) -> dict[UUID, dict[str, Any]]:
    """Resolve account ids to the code and name an approver would recognise."""
    wanted = [account_id for account_id in account_ids if account_id is not None]
    if not wanted:
        return {}
    rows = (await session.execute(text("""
        SELECT id, account_code, name FROM amoeba.ledger_accounts
        WHERE business_id = :bid AND id = ANY(:ids)
    """), {"bid": business_id, "ids": wanted})).mappings().all()
    return {row["id"]: dict(row) for row in rows}


async def _preview_tax_code(
    session: AsyncSession,
    *,
    business_id: UUID,
    tax_code_id: UUID,
    taxable: Decimal,
    on_date: date,
    expense_account_id: UUID | None,
) -> dict[str, Any]:
    """The journal and tax lines applying this code would produce.

    A human approves an outcome, not an intention, so this is computed with the
    same functions posting uses rather than described in prose.
    """
    config = await tax_service.load_tax_code(
        session, business_id=business_id, tax_code_id=tax_code_id
    )
    rate, rate_id = await tax_service.resolve_tax_rate(
        session, business_id=business_id, tax_code_id=tax_code_id, on_date=on_date
    )
    tax_amount = tax_service.compute_tax(taxable, rate)
    recoverable, nonrecoverable = tax_service.split_recoverable(
        tax_amount, config.recoverability_percent
    )
    recoverable_account, nonrecoverable_account = tax_service.input_tax_routing(
        config, line_expense_account_id=expense_account_id
    )

    # Ledger columns are numeric(20,6), so a subtotal read back from the
    # database stringifies as "320.000000". This preview is read by a person
    # deciding whether to approve a posting, and six decimal places next to a
    # two-decimal tax figure reads as an unfinished number rather than a
    # precise one.
    shown_taxable = _money(taxable)

    accounts = await _account_labels(
        session,
        business_id=business_id,
        account_ids=[recoverable_account, nonrecoverable_account],
    )

    def _line(account_id: UUID | None, description: str, debit: Decimal) -> dict[str, Any]:
        label = accounts.get(account_id, {}) if account_id else {}
        return {
            "account_id": str(account_id) if account_id else None,
            # A truncated uuid tells the approver nothing; the account's own
            # code and name are what they recognise.
            "account_code": label.get("account_code"),
            "account_name": label.get("name"),
            "description": description,
            "debit": _money(debit),
        }

    return {
        "tax_code": config.tax_code,
        "rate": str(rate),
        "tax_rate_id": str(rate_id),
        "taxable_amount": shown_taxable,
        "tax_amount": _money(tax_amount),
        # Only the lines that would actually post. A zero line against an
        # account that does not exist — the US sales-tax case, where nothing is
        # reclaimable — is noise an approver has to read past.
        "journal_lines": [
            *(
                [_line(recoverable_account, "Input tax recoverable", recoverable)]
                if recoverable
                else []
            ),
            *(
                [_line(nonrecoverable_account, "Irrecoverable tax (to cost)", nonrecoverable)]
                if nonrecoverable
                else []
            ),
        ],
        "tax_transaction": {
            "direction": config.direction,
            "taxable_amount": shown_taxable,
            "tax_amount": _money(tax_amount),
            "recoverable_amount": _money(recoverable),
        },
    }


async def diagnose_review_item(
    session: AsyncSession, *, business_id: UUID, review_item: dict[str, Any]
) -> dict[str, Any] | None:
    """Work out a concrete fix for one held document, or return None.

    Returning None is a real answer: some holds have no fix the agent can
    responsibly propose, and inventing one would be worse than leaving it for a
    person.
    """
    reason = review_item["reason_code"]

    if review_item["source_type"] != "vendor_bill":
        return None

    bill = await _vendor_bill_context(
        session, business_id=business_id, bill_id=review_item["source_id"]
    )
    if bill is None:
        return None

    if reason == "no_tax_code":
        suggestion = await _suggest_tax_code_from_history(
            session, business_id=business_id, vendor_id=bill["vendor_id"]
        )
        if suggestion is None:
            return None
        try:
            preview = await _preview_tax_code(
                session,
                business_id=business_id,
                tax_code_id=suggestion["id"],
                taxable=Decimal(str(bill["subtotal"])),
                on_date=bill["bill_date"] or date.today(),
                expense_account_id=bill["expense_account_id"],
            )
        except tax_service.TaxHold:
            # The suggestion would itself be held. Proposing it would just move
            # the problem, so say nothing.
            return None

        uses = suggestion["uses"]
        return {
            "action": "assign_tax_code",
            "parameters": {"tax_code_id": str(suggestion["id"])},
            "rationale": (
                f"{bill['vendor_name'] or 'This vendor'} has been coded "
                f"{suggestion['tax_code']} on {uses} posted bill"
                f"{'s' if uses != 1 else ''}. Applying it here gives tax of "
                f"{preview['tax_amount']} on a taxable amount of "
                f"{preview['taxable_amount']}."
            ),
            "preview": preview,
            # Evidence, not a model's self-report: the share of this vendor's
            # coded history that agrees with the suggestion.
            "confidence": min(Decimal("0.99"), Decimal("0.5") + Decimal(uses) / Decimal("20")),
            "pattern_key": pattern_key_for(
                reason_code=reason,
                source_type="vendor_bill",
                discriminator=str(bill["vendor_id"]),
            ),
            "source_version": bill["version"],
        }

    if reason == "period_locked":
        return {
            "action": "unlock_period",
            "parameters": {},
            "rationale": (
                f"Bill {bill['bill_number']} is dated inside a locked period. "
                "Unlocking the period and posting is the fix, but locking is a "
                "deliberate control, so this needs a person."
            ),
            "preview": {"note": "Unlocks the tax period, then posts the bill."},
            "confidence": None,
            "pattern_key": pattern_key_for(
                reason_code=reason, source_type="vendor_bill", discriminator=None
            ),
            "source_version": bill["version"],
        }

    # no_effective_rate, ambiguous_rate, tax_inclusive_unsupported and
    # no_tax_account are all tax *configuration* defects. Agents may not change
    # tax configuration, so there is nothing here to propose.
    return None


# ---------------------------------------------------------------------------
# Writing proposals
# ---------------------------------------------------------------------------


async def propose_for_open_items(
    session: AsyncSession, *, business_id: UUID, model: str | None = None
) -> list[UUID]:
    """Diagnose every open review item and write proposals. Returns new ids."""
    items = (await session.execute(text("""
        SELECT id, source_type, source_id, reason_code, detail
        FROM amoeba.accounting_review_items
        WHERE business_id = :bid AND status = 'open'
        ORDER BY created_at
    """), {"bid": business_id})).mappings().all()

    created: list[UUID] = []
    for item in items:
        diagnosis = await diagnose_review_item(
            session, business_id=business_id, review_item=dict(item)
        )
        if diagnosis is None:
            continue
        proposal_id = await _write_proposal(
            session,
            business_id=business_id,
            review_item=dict(item),
            diagnosis=diagnosis,
            model=model,
        )
        if proposal_id is not None:
            created.append(proposal_id)
    return created


async def _write_proposal(
    session: AsyncSession,
    *,
    business_id: UUID,
    review_item: dict[str, Any],
    diagnosis: dict[str, Any],
    model: str | None,
    rule_id: UUID | None = None,
) -> UUID | None:
    """Insert a proposal, or return None if an identical one already stands."""
    idempotency_key = build_idempotency_key(
        source_type=review_item["source_type"],
        source_id=review_item["source_id"],
        reason_code=review_item["reason_code"],
        source_version=diagnosis.get("source_version"),
        action=diagnosis["action"],
    )

    existing = (await session.execute(text("""
        SELECT id, status FROM amoeba.accounting_proposals
        WHERE business_id = :bid AND idempotency_key = :key
    """), {"bid": business_id, "key": idempotency_key})).mappings().one_or_none()
    if existing is not None:
        return None

    return (await session.execute(text("""
        INSERT INTO amoeba.accounting_proposals (
            business_id, review_item_id, source_type, source_id,
            action, parameters, rationale, preview, confidence,
            origin, rule_id, model, pattern_key,
            expires_at, source_version, idempotency_key
        ) VALUES (
            :bid, :review_item_id, :source_type, :source_id,
            :action, CAST(:parameters AS jsonb), :rationale,
            CAST(:preview AS jsonb), :confidence,
            :origin, :rule_id, :model, :pattern_key,
            :expires_at, :source_version, :idempotency_key
        ) RETURNING id
    """), {
        "bid": business_id,
        "review_item_id": review_item["id"],
        "source_type": review_item["source_type"],
        "source_id": review_item["source_id"],
        "action": diagnosis["action"],
        "parameters": json.dumps(diagnosis["parameters"]),
        "rationale": diagnosis["rationale"],
        "preview": json.dumps(diagnosis["preview"]),
        "confidence": diagnosis.get("confidence"),
        "origin": "rule" if rule_id else "agent",
        "rule_id": rule_id,
        "model": model,
        "pattern_key": diagnosis.get("pattern_key"),
        "expires_at": datetime.now(UTC) + PROPOSAL_TTL,
        "source_version": diagnosis.get("source_version"),
        "idempotency_key": idempotency_key,
    })).scalar_one()


async def list_proposals(
    session: AsyncSession, *, business_id: UUID, status: str = "pending"
) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT id, review_item_id, source_type, source_id, action, parameters,
               rationale, preview, confidence, origin, rule_id, model,
               pattern_key, status, expires_at, decided_at, decision_note,
               applied_at, created_at,
               (expires_at <= now()) AS is_expired
        FROM amoeba.accounting_proposals
        WHERE business_id = :bid
          AND (CAST(:status AS text) IS NULL OR status = :status)
        ORDER BY created_at DESC
    """), {"bid": business_id, "status": status})).mappings().all()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Human decisions
# ---------------------------------------------------------------------------


async def _locked_proposal(
    session: AsyncSession, *, business_id: UUID, proposal_id: UUID
) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT *, (expires_at <= now()) AS is_expired
        FROM amoeba.accounting_proposals
        WHERE business_id = :bid AND id = :proposal_id
        FOR UPDATE
    """), {"bid": business_id, "proposal_id": proposal_id})).mappings().one_or_none()
    if row is None:
        raise _error(
            "proposal-not-found", "Proposal not found",
            "The requested proposal is not available.", 404,
        )
    return dict(row)


async def _assert_decidable(session: AsyncSession, proposal: dict[str, Any], *, business_id: UUID) -> None:
    if proposal["status"] != "pending":
        raise _error(
            "proposal-already-decided",
            "Proposal already decided",
            f"This proposal is {proposal['status']} and can no longer be acted on.",
        )
    if proposal["is_expired"]:
        raise _error(
            "proposal-expired",
            "Proposal has expired",
            "This proposal is stale. Re-run the agent to diagnose the document "
            "as it stands now.",
        )
    # The document may have moved on since the agent reasoned about it.
    if proposal["source_type"] == "vendor_bill" and proposal["source_version"] is not None:
        current_version = (await session.execute(text("""
            SELECT version FROM amoeba.vendor_bills
            WHERE business_id = :bid AND id = :source_id
        """), {"bid": business_id, "source_id": proposal["source_id"]})).scalar_one_or_none()
        if current_version is not None and current_version != proposal["source_version"]:
            raise _error(
                "proposal-stale",
                "The document changed",
                "This proposal was written against an earlier version of the "
                "document. Re-run the agent so it can look at the current one.",
            )


async def reject_proposal(
    session: AsyncSession,
    *,
    business_id: UUID,
    proposal_id: UUID,
    principal: Principal,
    note: str | None = None,
) -> dict[str, Any]:
    proposal = await _locked_proposal(session, business_id=business_id, proposal_id=proposal_id)
    await _assert_decidable(session, proposal, business_id=business_id)
    await session.execute(text("""
        UPDATE amoeba.accounting_proposals
        SET status = 'rejected', decided_at = now(),
            decided_by_user_id = :user_id, decision_note = :note
        WHERE business_id = :bid AND id = :proposal_id
    """), {
        "bid": business_id, "proposal_id": proposal_id,
        "user_id": principal.profile_id, "note": note,
    })
    return await _locked_proposal(session, business_id=business_id, proposal_id=proposal_id)


async def approve_proposal(
    session: AsyncSession,
    *,
    business_id: UUID,
    proposal_id: UUID,
    principal: Principal,
    note: str | None = None,
) -> dict[str, Any]:
    """Approve a proposal and apply it.

    Approval and application are one transaction. An approved-but-unapplied
    proposal would be a promise the system made and did not keep, and the
    person who approved it would have no way to tell.
    """
    proposal = await _locked_proposal(session, business_id=business_id, proposal_id=proposal_id)
    await _assert_decidable(session, proposal, business_id=business_id)

    await session.execute(text("""
        UPDATE amoeba.accounting_proposals
        SET status = 'approved', decided_at = now(),
            decided_by_user_id = :user_id, decision_note = :note
        WHERE business_id = :bid AND id = :proposal_id
    """), {
        "bid": business_id, "proposal_id": proposal_id,
        "user_id": principal.profile_id, "note": note,
    })

    await _apply(session, business_id=business_id, proposal=proposal, principal=principal)

    await session.execute(text("""
        UPDATE amoeba.accounting_proposals
        SET status = 'applied', applied_at = now()
        WHERE business_id = :bid AND id = :proposal_id
    """), {"bid": business_id, "proposal_id": proposal_id})

    return await _locked_proposal(session, business_id=business_id, proposal_id=proposal_id)


async def _apply(
    session: AsyncSession,
    *,
    business_id: UUID,
    proposal: dict[str, Any],
    principal: Principal,
) -> None:
    """Carry out an approved proposal.

    Each branch does the smallest thing that resolves the hold. It deliberately
    does not also post the document: posting stays an explicit act, so a person
    approving a tax code is not silently also approving a posting.
    """
    action = proposal["action"]
    parameters = proposal["parameters"] or {}

    if action == "assign_tax_code":
        tax_code_id = parameters.get("tax_code_id")
        if tax_code_id is None:
            raise _error(
                "proposal-incomplete", "Proposal is incomplete",
                "This proposal names no tax code to assign.", 422,
            )
        await session.execute(text("""
            UPDATE amoeba.vendor_bill_lines
            SET tax_code_id = CAST(:tax_code_id AS uuid)
            WHERE business_id = :bid AND vendor_bill_id = :bill_id
              AND archived_at IS NULL AND tax_code_id IS NULL
        """), {
            "bid": business_id,
            "bill_id": proposal["source_id"],
            "tax_code_id": tax_code_id,
        })

    elif action == "match_bank_line":
        # Delegates to the same function the workbench calls, so an approved
        # proposal cannot match by a different rule than a person does — every
        # guard about periods, ownership and double-claiming applies unchanged.
        from amoeba_api.services import reconciliation as reconciliation_service

        await reconciliation_service.match_reconciliation_item(
            session,
            business_id=business_id,
            reconciliation_id=UUID(str(parameters["reconciliation_id"])),
            bank_transaction_id=UUID(str(parameters["bank_transaction_id"])),
            journal_line_id=UUID(str(parameters["journal_line_id"])),
        )

    elif action == "unlock_period":
        # Deliberately not implemented as an automatic unlock. Locking is a
        # human control; an approval here records the intent, and the person
        # unlocks through the period endpoint so the lock's audit trail names
        # them rather than the agent.
        raise _error(
            "proposal-needs-manual-action",
            "Unlock the period yourself",
            "Locking is a deliberate control, so the agent will not undo it. "
            "Unlock the period, then post the document.",
            422,
        )

    # Resolving the hold is what makes the queue shrink.
    await session.execute(text("""
        UPDATE amoeba.accounting_review_items
        SET status = 'resolved',
            resolution = :resolution,
            resolved_at = now(),
            resolved_by_user_id = :user_id,
            updated_at = now()
        WHERE business_id = :bid AND id = :review_item_id AND status = 'open'
    """), {
        "bid": business_id,
        "review_item_id": proposal["review_item_id"],
        "resolution": f"Applied agent proposal: {action}.",
        "user_id": principal.profile_id,
    })


# ---------------------------------------------------------------------------
# Project 3 — learning, and earning the right to act
# ---------------------------------------------------------------------------
#
# The agent does not graduate itself. It notices that a person has approved the
# same treatment repeatedly and asks to be allowed to handle it; the person
# promotes the rule. Every posting therefore still traces to a human decision —
# either the item, or the rule — which is the property that survives an audit.

#: How many unmodified approvals of one pattern before the agent asks.
PROMOTION_THRESHOLD = 5


async def promotion_candidates(
    session: AsyncSession, *, business_id: UUID
) -> list[dict[str, Any]]:
    """Patterns approved often enough that the agent should ask about them."""
    rows = (await session.execute(text("""
        SELECT p.pattern_key,
               count(*) AS approvals,
               min(p.action) AS action,
               max(p.rationale) AS example_rationale,
               (
                   SELECT parameters FROM amoeba.accounting_proposals q
                   WHERE q.business_id = p.business_id
                     AND q.pattern_key = p.pattern_key
                     AND q.status = 'applied'
                   ORDER BY q.created_at DESC LIMIT 1
               ) AS parameters,
               count(DISTINCT p.parameters) AS distinct_parameters
        FROM amoeba.accounting_proposals p
        WHERE p.business_id = :bid
          AND p.status = 'applied'
          AND p.origin = 'agent'
          AND p.pattern_key IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM amoeba.accounting_rules r
              WHERE r.business_id = p.business_id
                AND r.pattern_key = p.pattern_key
                AND r.active = true
          )
        GROUP BY p.business_id, p.pattern_key
        HAVING count(*) >= :threshold
           -- One consistent answer. A pattern a person has resolved several
           -- different ways is not settled, and asking to automate it would be
           -- asking the wrong question.
           AND count(DISTINCT p.parameters) = 1
        ORDER BY approvals DESC
    """), {"bid": business_id, "threshold": PROMOTION_THRESHOLD})).mappings().all()
    return [dict(row) for row in rows]


async def promote_rule(
    session: AsyncSession,
    *,
    business_id: UUID,
    pattern_key: str,
    principal: Principal,
) -> dict[str, Any]:
    """Record a human's standing authorisation for one pattern."""
    candidates = await promotion_candidates(session, business_id=business_id)
    match = next((c for c in candidates if c["pattern_key"] == pattern_key), None)
    if match is None:
        raise _error(
            "pattern-not-promotable",
            "Pattern is not ready to promote",
            f"'{pattern_key}' has not been approved consistently enough yet, or "
            "a rule for it already exists.",
            422,
        )

    reason_code = pattern_key.split(":", 1)[0]
    row = (await session.execute(text("""
        INSERT INTO amoeba.accounting_rules (
            business_id, pattern_key, reason_code, action, parameters,
            approvals_observed, promoted_by_user_id
        ) VALUES (
            :bid, :pattern_key, :reason_code, :action,
            CAST(:parameters AS jsonb), :approvals, :user_id
        ) RETURNING *
    """), {
        "bid": business_id,
        "pattern_key": pattern_key,
        "reason_code": reason_code,
        "action": match["action"],
        "parameters": json.dumps(match["parameters"] or {}),
        "approvals": match["approvals"],
        "user_id": principal.profile_id,
    })).mappings().one()
    return dict(row)


async def revoke_rule(
    session: AsyncSession, *, business_id: UUID, rule_id: UUID, principal: Principal
) -> dict[str, Any]:
    """Withdraw a delegation. Always available, and takes effect immediately."""
    row = (await session.execute(text("""
        UPDATE amoeba.accounting_rules
        SET active = false, revoked_at = now(),
            revoked_by_user_id = :user_id, updated_at = now()
        WHERE business_id = :bid AND id = :rule_id AND active = true
        RETURNING *
    """), {
        "bid": business_id, "rule_id": rule_id, "user_id": principal.profile_id,
    })).mappings().one_or_none()
    if row is None:
        raise _error(
            "rule-not-found", "Rule not found",
            "The rule does not exist or has already been revoked.", 404,
        )
    return dict(row)


async def list_rules(session: AsyncSession, *, business_id: UUID) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT id, pattern_key, reason_code, action, parameters,
               approvals_observed, promoted_at, active, revoked_at,
               applications_count, last_applied_at, created_at
        FROM amoeba.accounting_rules
        WHERE business_id = :bid
        ORDER BY active DESC, promoted_at DESC
    """), {"bid": business_id})).mappings().all()
    return [dict(row) for row in rows]


async def apply_rules_to_open_items(
    session: AsyncSession, *, business_id: UUID, principal: Principal
) -> list[UUID]:
    """Auto-resolve the holds a promoted rule already covers.

    This is the payoff of promotion, and the only path where a fix applies
    without someone looking at that specific item. It is still not the agent
    acting alone: `promoted_by_user_id` names the person who authorised it, and
    the proposal records which rule ran.
    """
    items = (await session.execute(text("""
        SELECT ri.id, ri.source_type, ri.source_id, ri.reason_code, ri.detail,
               r.id AS rule_id, r.action, r.parameters, r.pattern_key
        FROM amoeba.accounting_review_items ri
        JOIN amoeba.accounting_rules r
          ON r.business_id = ri.business_id
         AND r.reason_code = ri.reason_code
         AND r.active = true
        WHERE ri.business_id = :bid AND ri.status = 'open'
        ORDER BY ri.created_at
    """), {"bid": business_id})).mappings().all()

    applied: list[UUID] = []
    for item in items:
        diagnosis = await diagnose_review_item(
            session, business_id=business_id, review_item=dict(item)
        )
        # The rule authorises one specific answer. If the agent's reading of
        # this document does not match that pattern, the rule does not apply
        # and the item stays for a person.
        if diagnosis is None or diagnosis.get("pattern_key") != item["pattern_key"]:
            continue

        proposal_id = await _write_proposal(
            session,
            business_id=business_id,
            review_item=dict(item),
            diagnosis={**diagnosis, "parameters": item["parameters"]},
            model=None,
            rule_id=item["rule_id"],
        )
        if proposal_id is None:
            continue

        proposal = await _locked_proposal(
            session, business_id=business_id, proposal_id=proposal_id
        )
        await session.execute(text("""
            UPDATE amoeba.accounting_proposals
            SET status = 'approved', decided_at = now(),
                decided_by_user_id = (
                    SELECT promoted_by_user_id FROM amoeba.accounting_rules
                    WHERE business_id = :bid AND id = :rule_id
                ),
                decision_note = 'Auto-applied under a promoted rule.'
            WHERE business_id = :bid AND id = :proposal_id
        """), {"bid": business_id, "rule_id": item["rule_id"], "proposal_id": proposal_id})

        await _apply(session, business_id=business_id, proposal=proposal, principal=principal)

        await session.execute(text("""
            UPDATE amoeba.accounting_proposals
            SET status = 'applied', applied_at = now()
            WHERE business_id = :bid AND id = :proposal_id
        """), {"bid": business_id, "proposal_id": proposal_id})
        await session.execute(text("""
            UPDATE amoeba.accounting_rules
            SET applications_count = applications_count + 1,
                last_applied_at = now(), updated_at = now()
            WHERE business_id = :bid AND id = :rule_id
        """), {"bid": business_id, "rule_id": item["rule_id"]})
        applied.append(proposal_id)

    return applied


# ---------------------------------------------------------------------------
# Phase 4 — proposing a match auto-matching refused to guess at
# ---------------------------------------------------------------------------
#
# `_unambiguous_pairs` pairs only where exactly one reading of the evidence
# exists. Two book lines of the same amount near the same date are left alone,
# deliberately: picking one would be right half the time, and the wrong half
# hides a real discrepancy behind a screen that looks finished.
#
# That leaves a gap a person closes by hand, one line at a time. The agent can
# weigh evidence auto-matching does not look at — what the descriptions say —
# and put the candidates side by side with its reasoning. A human still decides.

#: Words that appear on so many bank lines they carry no signal about which
#: transaction this is.
_NOISE_WORDS = frozenset({
    "payment", "purchase", "transfer", "transaction", "debit", "credit", "card",
    "ach", "eft", "pos", "ref", "inc", "llc", "ltd", "co", "the", "and", "for",
    "to", "from", "of", "on", "at", "no", "id",
})


def _words(text_value: str | None) -> set[str]:
    if not text_value:
        return set()
    cleaned = "".join(char if char.isalnum() else " " for char in text_value.lower())
    return {word for word in cleaned.split() if len(word) > 2 and word not in _NOISE_WORDS}


def description_affinity(bank_description: str | None, book_description: str | None) -> float:
    """How much two descriptions actually agree, from 0 to 1.

    Jaccard overlap on meaningful words. Deliberately crude and deliberately
    explainable: a score a person cannot reconstruct is not evidence, it is an
    oracle, and an oracle has no place deciding which transaction settles which.
    """
    left, right = _words(bank_description), _words(book_description)
    if not left or not right:
        return 0.0
    overlap = left & right
    if not overlap:
        # "AWS" against "Amazon Web Services" shares no whole word. Fall back to
        # one being contained in the other, which catches abbreviations without
        # inventing a similarity where none exists.
        for short, long in ((left, right), (right, left)):
            for word in short:
                if any(word in other for other in long):
                    return 0.34
        return 0.0
    return len(overlap) / len(left | right)


#: The agent's job here is to *discriminate between candidates*, not to judge
#: absolute similarity. "AWS CLOUD SERVICES" against "Amazon Web Services"
#: shares one meaningful word out of six — a low score in isolation, and a
#: decisive one when the rival candidate shares nothing at all.
#:
#: So the bar is the margin between first and second place. A clear winner is
#: worth putting in front of someone; two candidates that agree equally well
#: are a coin toss, and a coin toss is not advice.
_MINIMUM_MARGIN = 0.1


async def propose_matches(
    session: AsyncSession,
    *,
    business_id: UUID,
    reconciliation_id: UUID,
    window_days: int = 7,
) -> list[UUID]:
    """Draft a match proposal for each line auto-matching could not settle.

    Returns the ids of proposals written. Writes nothing to the reconciliation
    itself — the agent prepares and explains; approving is what acts.
    """
    from amoeba_api.services import reconciliation as reconciliation_service

    view = await reconciliation_service.reconciliation_view(
        session, business_id=business_id, reconciliation_id=reconciliation_id
    )
    if view["status"] != "draft":
        raise _error(
            "reconciliation-closed",
            "This reconciliation is closed",
            "Reopen it before asking the agent to look at it again.",
        )

    bank_lines = view["unmatched_bank_lines"]
    book_lines = view["unmatched_book_lines"]
    created: list[UUID] = []

    for bank in bank_lines:
        candidates = [
            book for book in book_lines
            if Decimal(str(bank["amount"])) == Decimal(str(book["amount"]))
            and abs((bank["transaction_date"] - book["entry_date"]).days) <= window_days
        ]
        # One candidate is auto-matching's job, not the agent's. None means
        # there is nothing in the books to point at.
        if len(candidates) < 2:
            continue

        scored = sorted(
            (
                (description_affinity(bank.get("description"), book.get("description")), book)
                for book in candidates
            ),
            key=lambda pair: pair[0],
            reverse=True,
        )
        best_score, best = scored[0]
        runner_up = scored[1][0]

        # Nothing to say when the best candidate agrees with nothing, or when it
        # is not meaningfully ahead of the next one.
        if best_score <= 0 or (best_score - runner_up) < _MINIMUM_MARGIN:
            continue

        review_item_id = await _hold_for_match(
            session, business_id=business_id, bank=bank, candidate_count=len(candidates)
        )

        days_apart = abs((bank["transaction_date"] - best["entry_date"]).days)
        diagnosis = {
            "action": "match_bank_line",
            "parameters": {
                "bank_transaction_id": str(bank["id"]),
                "journal_line_id": str(best["id"]),
                "reconciliation_id": str(reconciliation_id),
            },
            "rationale": (
                f"{len(candidates)} book lines match {_money(Decimal(str(bank['amount'])))} "
                f"near {bank['transaction_date']}, so this was left unmatched. "
                f"The wording on {best['entry_number']} agrees most closely with the "
                f"statement line, and it is {days_apart} day"
                f"{'s' if days_apart != 1 else ''} apart."
            ),
            "preview": {
                "bank_line": {
                    "id": str(bank["id"]),
                    "transaction_date": bank["transaction_date"].isoformat(),
                    "description": bank.get("description"),
                    "amount": _money(Decimal(str(bank["amount"]))),
                },
                "book_line": {
                    "id": str(best["id"]),
                    "entry_number": best["entry_number"],
                    "entry_date": best["entry_date"].isoformat(),
                    "description": best.get("description"),
                    "amount": _money(Decimal(str(best["amount"]))),
                },
                "rejected": [
                    {
                        "entry_number": book["entry_number"],
                        "description": book.get("description"),
                    }
                    for _score, book in scored[1:]
                ],
            },
            "confidence": min(Decimal("0.95"), Decimal(str(round(best_score, 4)))),
            "pattern_key": pattern_key_for(
                reason_code="unmatched_bank_line",
                source_type="bank_transaction",
                discriminator=None,
            ),
            "source_version": None,
        }

        proposal_id = await _write_proposal(
            session,
            business_id=business_id,
            review_item={
                "id": review_item_id,
                "source_type": "bank_transaction",
                "source_id": bank["id"],
                "reason_code": "unmatched_bank_line",
            },
            diagnosis=diagnosis,
            model=None,
        )
        if proposal_id is not None:
            await session.execute(text("""
                UPDATE amoeba.accounting_proposals
                SET reconciliation_id = :reconciliation_id
                WHERE business_id = :bid AND id = :id
            """), {
                "bid": business_id, "id": proposal_id,
                "reconciliation_id": reconciliation_id,
            })
            created.append(proposal_id)

    return created


async def _hold_for_match(
    session: AsyncSession,
    *,
    business_id: UUID,
    bank: dict[str, Any],
    candidate_count: int,
) -> UUID:
    """Record the hold this proposal answers, reusing an open one if it exists."""
    hold = TaxHoldLike(
        "unmatched_bank_line",
        f"{candidate_count} book lines could settle this statement line. "
        "Matching one of them automatically would be a guess.",
    )
    return await tax_periods.record_review_item(
        session,
        business_id=business_id,
        source_type="bank_transaction",
        source_id=bank["id"],
        hold=hold,
    )
