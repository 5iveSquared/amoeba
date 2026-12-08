-- vendor_bill_payments: tracks each individual payment against a bill for AP sub-ledger reconciliation
CREATE TABLE IF NOT EXISTS amoeba.vendor_bill_payments (
    id                UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id       UUID        NOT NULL REFERENCES amoeba.businesses(id),
    vendor_bill_id    UUID        NOT NULL,
    journal_entry_id  UUID,
    amount            NUMERIC(18,6) NOT NULL CHECK (amount > 0),
    payment_date      DATE        NOT NULL,
    payment_method    TEXT        NOT NULL DEFAULT 'bank_transfer',
    reference         TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (business_id, vendor_bill_id)
        REFERENCES amoeba.vendor_bills(business_id, id)
);

CREATE INDEX IF NOT EXISTS vendor_bill_payments_bill_idx
    ON amoeba.vendor_bill_payments(business_id, vendor_bill_id);

-- Grants follow the schema convention (see 0019 and 0033): the API reaches
-- tenant tables only after `SET LOCAL ROLE amoeba_app`, so the application
-- roles are the grantees. The Supabase-managed `authenticated` / `service_role`
-- roles are deliberately NOT granted here: 0019 revokes them from every table
-- in this schema on purpose, and they do not exist in a plain PostgreSQL
-- cluster, which made this migration abort before it created anything.
GRANT SELECT, INSERT ON amoeba.vendor_bill_payments TO amoeba_app;
GRANT SELECT, INSERT ON amoeba.vendor_bill_payments TO amoeba_worker;
GRANT ALL PRIVILEGES ON amoeba.vendor_bill_payments TO amoeba_migrator;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON amoeba.vendor_bill_payments FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON amoeba.vendor_bill_payments FROM authenticated;
    END IF;
END
$$;
