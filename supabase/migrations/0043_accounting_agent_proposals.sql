SET search_path = amoeba, extensions, public;

-- ---------------------------------------------------------------------------
-- Agent proposals
-- ---------------------------------------------------------------------------
-- The accounting agent diagnoses a held document and drafts a concrete fix. It
-- never applies one: a human approves, and only then does the fix run.
--
-- A proposal is immutable once written. Correcting one means superseding it
-- with a new proposal, exactly as a posted journal entry is corrected by
-- reversal rather than by edit. That is what makes "who approved this, and
-- what exactly did they approve" answerable months later.
CREATE TABLE amoeba.accounting_proposals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    review_item_id uuid NOT NULL,
    source_type text NOT NULL,
    source_id uuid NOT NULL,

    --- What the agent proposes -------------------------------------------
    action text NOT NULL CHECK (action IN (
        'assign_tax_code',
        'correct_tax_rate',
        'unlock_period',
        'post_as_is'
    )),
    --- The typed arguments the action needs, e.g. {"tax_code_id": "..."}.
    parameters jsonb NOT NULL DEFAULT '{}'::jsonb,
    --- Plain-language explanation shown to the approver.
    rationale text NOT NULL,
    --- The journal and tax lines the fix would produce, so a human approves a
    --- concrete outcome rather than an intention.
    preview jsonb NOT NULL DEFAULT '{}'::jsonb,
    confidence numeric(5,4) CHECK (confidence >= 0 AND confidence <= 1),

    --- Provenance: which model, which prompt, which pattern ---------------
    origin text NOT NULL DEFAULT 'agent'
        CHECK (origin IN ('agent', 'rule')),
    --- Set when a promoted rule produced this proposal rather than the model.
    rule_id uuid,
    model text,
    pattern_key text,

    --- Lifecycle ----------------------------------------------------------
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'superseded', 'applied')),
    --- A proposal reasons over the document as it was. Once that changes the
    --- reasoning may not hold, so a stale proposal expires rather than
    --- lingering as an approvable action.
    expires_at timestamptz NOT NULL,
    source_version integer,

    decided_at timestamptz,
    decided_by_user_id uuid,
    decision_note text,
    applied_at timestamptz,
    superseded_by_id uuid,

    --- Idempotency: the same diagnosis of the same unchanged document must
    --- not produce a second pending proposal, however many times it runs.
    idempotency_key text NOT NULL,

    created_at timestamptz NOT NULL DEFAULT now(),

    UNIQUE (business_id, id),
    UNIQUE (business_id, idempotency_key),
    FOREIGN KEY (business_id, review_item_id)
        REFERENCES amoeba.accounting_review_items (business_id, id),
    FOREIGN KEY (decided_by_user_id) REFERENCES amoeba.user_profiles (id),
    FOREIGN KEY (business_id, superseded_by_id)
        REFERENCES amoeba.accounting_proposals (business_id, id),
    --- A decision must record who made it, so an approved proposal can never
    --- be traced to nobody.
    CHECK (status NOT IN ('approved', 'rejected') OR decided_by_user_id IS NOT NULL)
);

CREATE INDEX accounting_proposals_pending_idx
    ON amoeba.accounting_proposals (business_id, status, created_at DESC);

CREATE INDEX accounting_proposals_source_idx
    ON amoeba.accounting_proposals (business_id, source_type, source_id);

-- Immutability. The lifecycle columns are the only mutable surface; what the
-- agent proposed and why is fixed at insert.
CREATE OR REPLACE FUNCTION amoeba.protect_accounting_proposal()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = amoeba, pg_temp
AS $$
BEGIN
    IF NEW.action IS DISTINCT FROM OLD.action
       OR NEW.parameters IS DISTINCT FROM OLD.parameters
       OR NEW.rationale IS DISTINCT FROM OLD.rationale
       OR NEW.preview IS DISTINCT FROM OLD.preview
       OR NEW.review_item_id IS DISTINCT FROM OLD.review_item_id
       OR NEW.source_id IS DISTINCT FROM OLD.source_id
       OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
       OR NEW.origin IS DISTINCT FROM OLD.origin
    THEN
        RAISE EXCEPTION
            'An accounting proposal is immutable; supersede it with a new one instead';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER accounting_proposals_immutable
    BEFORE UPDATE ON amoeba.accounting_proposals
    FOR EACH ROW EXECUTE FUNCTION amoeba.protect_accounting_proposal();

-- ---------------------------------------------------------------------------
-- Promoted rules — Project 3
-- ---------------------------------------------------------------------------
-- A rule is a human's standing authorisation for one specific pattern. It is
-- how the agent earns autonomy: not by a confidence score, but by a person
-- saying "yes, always do this one".
CREATE TABLE amoeba.accounting_rules (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    --- Identifies the situation this rule answers, e.g.
    --- 'no_tax_code:vendor_bill:<vendor_id>'.
    pattern_key text NOT NULL,
    reason_code text NOT NULL,
    action text NOT NULL,
    parameters jsonb NOT NULL DEFAULT '{}'::jsonb,

    --- The evidence that justified promotion.
    approvals_observed integer NOT NULL DEFAULT 0,
    --- Who authorised the delegation, and when. Never the agent.
    promoted_by_user_id uuid NOT NULL,
    promoted_at timestamptz NOT NULL DEFAULT now(),

    active boolean NOT NULL DEFAULT true,
    revoked_at timestamptz,
    revoked_by_user_id uuid,

    applications_count integer NOT NULL DEFAULT 0,
    last_applied_at timestamptz,

    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),

    UNIQUE (business_id, id),
    UNIQUE (business_id, pattern_key),
    FOREIGN KEY (promoted_by_user_id) REFERENCES amoeba.user_profiles (id),
    FOREIGN KEY (revoked_by_user_id) REFERENCES amoeba.user_profiles (id)
);

CREATE INDEX accounting_rules_active_idx
    ON amoeba.accounting_rules (business_id, active, pattern_key);

ALTER TABLE amoeba.accounting_proposals
    ADD CONSTRAINT accounting_proposals_rule_fk
    FOREIGN KEY (business_id, rule_id)
    REFERENCES amoeba.accounting_rules (business_id, id);

-- ---------------------------------------------------------------------------
-- RLS
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    item text;
BEGIN
    FOREACH item IN ARRAY ARRAY['accounting_proposals', 'accounting_rules'] LOOP
        EXECUTE format('ALTER TABLE amoeba.%I ENABLE ROW LEVEL SECURITY', item);
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_app, amoeba_worker '
            'USING (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
            'WITH CHECK (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid)',
            item || '_tenant_policy', item
        );
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)',
            item || '_migrator_policy', item
        );
    END LOOP;
END
$$;
