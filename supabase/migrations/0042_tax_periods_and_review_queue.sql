SET search_path = amoeba, extensions, public;

-- ---------------------------------------------------------------------------
-- Signed tax transactions
-- ---------------------------------------------------------------------------
-- 0040 constrained every amount to >= 0, which makes a reversal impossible to
-- record: voiding a bill has to negate the tax it originally reported, and the
-- check forbade it. Sign consistency replaces non-negativity, so a reversal is
-- simply a negated row and a period's net tax stays a plain SUM.
ALTER TABLE amoeba.tax_transactions
    DROP CONSTRAINT IF EXISTS tax_transactions_check,
    DROP CONSTRAINT IF EXISTS tax_transactions_check1;

ALTER TABLE amoeba.tax_transactions
    ADD CONSTRAINT tax_transactions_sign_consistency_ck CHECK (
        (taxable_amount >= 0 AND tax_amount >= 0 AND recoverable_amount >= 0)
        OR
        (taxable_amount <= 0 AND tax_amount <= 0 AND recoverable_amount <= 0)
    ),
    ADD CONSTRAINT tax_transactions_recoverable_within_tax_ck
        CHECK (abs(recoverable_amount) <= abs(tax_amount));

-- ---------------------------------------------------------------------------
-- Lockable tax periods
-- ---------------------------------------------------------------------------
-- A period is created on demand from the document's own date, so a missing
-- period never blocks anyone. `locked` is the deliberate human control, and it
-- is reversible — that is the whole point of a lock rather than a freeze.
-- `under_review`, `frozen` and `filed` stay in the vocabulary for the Tax Prep
-- workflow and are not reachable yet.
ALTER TABLE amoeba.tax_periods
    DROP CONSTRAINT IF EXISTS tax_periods_status_check;

ALTER TABLE amoeba.tax_periods
    ADD CONSTRAINT tax_periods_status_ck
    CHECK (status IN ('open', 'locked', 'under_review', 'frozen', 'filed'));

ALTER TABLE amoeba.tax_periods
    ADD COLUMN IF NOT EXISTS locked_at timestamptz,
    ADD COLUMN IF NOT EXISTS locked_by_user_id uuid;

-- Two periods must not both claim the same date for one jurisdiction, or
-- "which period is this in" stops having a single answer.
CREATE UNIQUE INDEX IF NOT EXISTS tax_periods_no_overlap_idx
    ON amoeba.tax_periods (business_id, COALESCE(jurisdiction, ''), starts_on, ends_on);

-- ---------------------------------------------------------------------------
-- The review queue
-- ---------------------------------------------------------------------------
-- Anything that cannot be posted cleanly lands here instead of being refused.
-- One document can be held for several reasons at once, and the queue spans
-- bills and invoices uniformly, so this is its own table rather than a status
-- on each document. It is also the surface the accounting agent will work.
CREATE TABLE amoeba.accounting_review_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    source_type text NOT NULL,
    source_id uuid NOT NULL,
    source_line_id uuid,
    reason_code text NOT NULL CHECK (reason_code IN (
        'period_locked',
        'no_tax_code',
        'no_effective_rate',
        'ambiguous_rate',
        'tax_inclusive_unsupported',
        'no_tax_account'
    )),
    detail text NOT NULL,
    status text NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'resolved', 'dismissed')),
    resolution text,
    resolved_at timestamptz,
    resolved_by_user_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    -- `user_profiles` is global rather than tenant-scoped, so this is a plain
    -- single-column reference; membership is what ties a profile to a business.
    FOREIGN KEY (resolved_by_user_id) REFERENCES amoeba.user_profiles (id)
);

CREATE INDEX accounting_review_items_open_idx
    ON amoeba.accounting_review_items (business_id, status, created_at DESC);

CREATE INDEX accounting_review_items_source_idx
    ON amoeba.accounting_review_items (business_id, source_type, source_id);

ALTER TABLE amoeba.accounting_review_items ENABLE ROW LEVEL SECURITY;

CREATE POLICY accounting_review_items_tenant_policy
    ON amoeba.accounting_review_items FOR ALL TO amoeba_app, amoeba_worker
    USING (business_id = nullif(current_setting('app.business_id', true), '')::uuid)
    WITH CHECK (business_id = nullif(current_setting('app.business_id', true), '')::uuid);

CREATE POLICY accounting_review_items_migrator_policy
    ON amoeba.accounting_review_items FOR ALL TO amoeba_migrator
    USING (true) WITH CHECK (true);
