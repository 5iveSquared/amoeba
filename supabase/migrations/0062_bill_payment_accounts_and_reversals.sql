SET search_path = amoeba, extensions, public;

-- Bill payments say which bank they came from, and can be undone.
--
-- A bill payment always credited the first cash-type ledger account, whatever
-- bank actually paid it: a $6.99 Google charge paid from Bluevine landed in
-- Cash, leaving Cash at -$6.99 and the Bluevine statement line with nothing
-- to match. Invoice payments already take a `bank_account_id`; bill payments
-- now do too, and the payment row keeps it so a reader can see where it went.
ALTER TABLE amoeba.vendor_bill_payments
    ADD COLUMN IF NOT EXISTS bank_account_id uuid;

-- And nothing could undo a payment. A paid bill cannot be voided, and a
-- posted journal entry cannot be edited, so a payment recorded against the
-- wrong account, date or amount was permanent. A reversal posts the payment's
-- mirror image and is recorded here, append-only like the payments themselves:
-- one row per reversed payment, never updated, never deleted. A payment is
-- reversed when it has a row here.
CREATE TABLE IF NOT EXISTS amoeba.vendor_bill_payment_reversals (
    id                     uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id            uuid        NOT NULL REFERENCES amoeba.businesses(id),
    vendor_bill_payment_id uuid        NOT NULL UNIQUE REFERENCES amoeba.vendor_bill_payments(id),
    journal_entry_id       uuid        NOT NULL,
    reversal_date          date        NOT NULL,
    reason                 text        NOT NULL CHECK (length(btrim(reason)) > 0),
    reversed_by_user_id    uuid,
    created_at             timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id)
);

GRANT SELECT, INSERT ON amoeba.vendor_bill_payment_reversals TO amoeba_app;
GRANT SELECT, INSERT ON amoeba.vendor_bill_payment_reversals TO amoeba_worker;
GRANT ALL PRIVILEGES ON amoeba.vendor_bill_payment_reversals TO amoeba_migrator;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON amoeba.vendor_bill_payment_reversals FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON amoeba.vendor_bill_payment_reversals FROM authenticated;
    END IF;
END
$$;

ALTER TABLE amoeba.vendor_bill_payment_reversals ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS vendor_bill_payment_reversals_tenant_policy
    ON amoeba.vendor_bill_payment_reversals;
CREATE POLICY vendor_bill_payment_reversals_tenant_policy
    ON amoeba.vendor_bill_payment_reversals
    FOR ALL TO amoeba_app, amoeba_worker
    USING (business_id = nullif(current_setting('app.business_id', true), '')::uuid)
    WITH CHECK (business_id = nullif(current_setting('app.business_id', true), '')::uuid);

DROP POLICY IF EXISTS vendor_bill_payment_reversals_migrator_policy
    ON amoeba.vendor_bill_payment_reversals;
CREATE POLICY vendor_bill_payment_reversals_migrator_policy
    ON amoeba.vendor_bill_payment_reversals
    FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true);
