-- ERP flow lifecycle columns missing from initial schema
SET search_path = amoeba, extensions, public;

-- Orders: quote/sale lifecycle timestamps
ALTER TABLE amoeba.orders
    ADD COLUMN IF NOT EXISTS sent_at          timestamptz,
    ADD COLUMN IF NOT EXISTS quote_valid_until date,
    ADD COLUMN IF NOT EXISTS confirmed_at     timestamptz;

-- Invoices: lifecycle timestamps + customer-facing notes
ALTER TABLE amoeba.invoices
    ADD COLUMN IF NOT EXISTS sent_at        timestamptz,
    ADD COLUMN IF NOT EXISTS paid_at        timestamptz,
    ADD COLUMN IF NOT EXISTS customer_notes text;

-- Grants so amoeba_app role can read/write new columns (DDL grants are table-level, no-op but keeps policy consistent)
GRANT SELECT, INSERT, UPDATE ON TABLE amoeba.orders   TO amoeba_app;
GRANT SELECT, INSERT, UPDATE ON TABLE amoeba.invoices TO amoeba_app;
