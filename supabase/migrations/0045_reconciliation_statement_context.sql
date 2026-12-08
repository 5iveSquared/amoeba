SET search_path = amoeba, extensions, public;

-- `reconciliations` could not express what it reconciles. It recorded a number,
-- a status and who closed it, but not which bank account, what period, or what
-- closing balance it was tying out against — so the only equation that matters
--
--   statement closing balance
--     − deposits the bank has not recorded
--     + payments not yet cleared
--     = the ledger balance
--
-- had no target on either side. These columns are that target.
ALTER TABLE amoeba.reconciliations
    ADD COLUMN IF NOT EXISTS bank_account_id uuid,
    ADD COLUMN IF NOT EXISTS statement_starts_on date,
    ADD COLUMN IF NOT EXISTS statement_ends_on date,
    ADD COLUMN IF NOT EXISTS statement_opening_balance numeric(20,6),
    ADD COLUMN IF NOT EXISTS statement_closing_balance numeric(20,6),
    ADD COLUMN IF NOT EXISTS reopened_at timestamptz,
    ADD COLUMN IF NOT EXISTS reopened_by_user_id uuid,
    ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();

ALTER TABLE amoeba.reconciliations
    ADD CONSTRAINT reconciliations_bank_account_fk
        FOREIGN KEY (business_id, bank_account_id)
        REFERENCES amoeba.bank_accounts (business_id, id),
    ADD CONSTRAINT reconciliations_reopened_by_fk
        FOREIGN KEY (reopened_by_user_id) REFERENCES amoeba.user_profiles (id),
    ADD CONSTRAINT reconciliations_period_ck
        CHECK (statement_ends_on IS NULL
               OR statement_starts_on IS NULL
               OR statement_ends_on >= statement_starts_on);

-- Reopening is deliberate and audited rather than forbidden: a re-imported
-- statement or a wrong match is an honest mistake, and a system that traps one
-- pushes people into posting fake adjusting entries instead.
ALTER TABLE amoeba.reconciliations
    DROP CONSTRAINT IF EXISTS reconciliations_status_check;

ALTER TABLE amoeba.reconciliations
    ADD CONSTRAINT reconciliations_status_ck
    CHECK (status IN ('draft', 'reconciled', 'reopened'));

ALTER TABLE amoeba.reconciliations
    ADD CONSTRAINT reconciliations_reopened_records_who_ck
    CHECK (status <> 'reopened' OR reopened_by_user_id IS NOT NULL);

-- Whether a journal line is cleared is derived from membership here rather than
-- duplicated onto the line, which keeps one source of truth — but every
-- reconciliation screen asks the question, so it needs an index.
CREATE INDEX IF NOT EXISTS reconciliation_items_journal_line_idx
    ON amoeba.reconciliation_items (business_id, journal_line_id);

CREATE INDEX IF NOT EXISTS reconciliation_items_bank_transaction_idx
    ON amoeba.reconciliation_items (business_id, bank_transaction_id);

CREATE INDEX IF NOT EXISTS bank_transactions_journal_entry_idx
    ON amoeba.bank_transactions (business_id, journal_entry_id);

-- `bank_accounts` and `bank_transactions` predate the blanket RLS migration's
-- coverage of later tables; `reconciliations` and `reconciliation_items` have
-- never held a row, so this is the moment to be sure all four are scoped.
DO $$
DECLARE
    item text;
BEGIN
    FOREACH item IN ARRAY ARRAY[
        'bank_accounts', 'bank_transactions', 'reconciliations', 'reconciliation_items'
    ] LOOP
        EXECUTE format('ALTER TABLE amoeba.%I ENABLE ROW LEVEL SECURITY', item);
        EXECUTE format('DROP POLICY IF EXISTS %I ON amoeba.%I', item || '_tenant_policy', item);
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_app, amoeba_worker '
            'USING (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
            'WITH CHECK (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid)',
            item || '_tenant_policy', item
        );
        EXECUTE format('DROP POLICY IF EXISTS %I ON amoeba.%I', item || '_migrator_policy', item);
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)',
            item || '_migrator_policy', item
        );
    END LOOP;
END
$$;
