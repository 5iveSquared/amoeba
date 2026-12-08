SET search_path = amoeba, extensions, public;

-- Phase 4 of reconciliation: let the accounting agent propose a match.
--
-- This deliberately extends the machinery that already exists rather than
-- building a second one. A proposed match becomes an `accounting_proposals`
-- row and a hold in `accounting_review_items`, so it inherits immutability,
-- expiry, idempotency, human approval, and promotion to a standing rule
-- without any of that being written again.

-- A bank line nobody has matched is a reason to hold, in the same sense that a
-- missing tax code is: a document the books cannot yet account for.
ALTER TABLE amoeba.accounting_review_items
    DROP CONSTRAINT IF EXISTS accounting_review_items_reason_code_check;

ALTER TABLE amoeba.accounting_review_items
    ADD CONSTRAINT accounting_review_items_reason_code_ck
    CHECK (reason_code IN (
        'period_locked',
        'no_tax_code',
        'no_effective_rate',
        'ambiguous_rate',
        'tax_inclusive_unsupported',
        'no_tax_account',
        -- A statement line with no counterpart in the books.
        'unmatched_bank_line',
        -- A posted line the bank has never confirmed. Distinct from the above
        -- because the remedy is the opposite: chase the bank, not the books.
        'unmatched_book_line'
    ));

ALTER TABLE amoeba.accounting_proposals
    DROP CONSTRAINT IF EXISTS accounting_proposals_action_check;

ALTER TABLE amoeba.accounting_proposals
    ADD CONSTRAINT accounting_proposals_action_ck
    CHECK (action IN (
        'assign_tax_code',
        'correct_tax_rate',
        'unlock_period',
        'post_as_is',
        -- Link a statement line to the journal line it settles.
        'match_bank_line'
    ));

-- A proposal names the reconciliation it belongs to, so approving one can
-- write the item without the approver having to say where it goes.
ALTER TABLE amoeba.accounting_proposals
    ADD COLUMN IF NOT EXISTS reconciliation_id uuid;

ALTER TABLE amoeba.accounting_proposals
    ADD CONSTRAINT accounting_proposals_reconciliation_fk
        FOREIGN KEY (business_id, reconciliation_id)
        REFERENCES amoeba.reconciliations (business_id, id);

-- Finding the open hold for one bank line is the hot path when the agent runs
-- over a statement with hundreds of rows.
CREATE INDEX IF NOT EXISTS accounting_review_items_reason_source_idx
    ON amoeba.accounting_review_items (business_id, reason_code, source_id)
    WHERE status = 'open';
