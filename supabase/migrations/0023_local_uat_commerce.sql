SET search_path = amoeba, extensions, public;

ALTER TABLE amoeba.parties
    ADD COLUMN IF NOT EXISTS notes text;

ALTER TABLE amoeba.order_lines
    ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS archived_at timestamptz,
    ADD COLUMN IF NOT EXISTS version integer NOT NULL DEFAULT 1;

ALTER TABLE amoeba.invoice_lines
    ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS archived_at timestamptz,
    ADD COLUMN IF NOT EXISTS version integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS discount_amount numeric(20,6) NOT NULL DEFAULT 0;

ALTER TABLE amoeba.vendor_bill_lines
    ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS archived_at timestamptz,
    ADD COLUMN IF NOT EXISTS version integer NOT NULL DEFAULT 1;

ALTER TABLE amoeba.orders
    ADD COLUMN IF NOT EXISTS created_by_user_id uuid
        REFERENCES amoeba.user_profiles(id);

ALTER TABLE amoeba.invoices
    ADD COLUMN IF NOT EXISTS created_by_user_id uuid
        REFERENCES amoeba.user_profiles(id);

ALTER TABLE amoeba.vendor_bills
    ADD COLUMN IF NOT EXISTS created_by_user_id uuid
        REFERENCES amoeba.user_profiles(id);

ALTER TABLE amoeba.order_lines
    DROP CONSTRAINT IF EXISTS order_lines_business_id_order_id_line_number_key;
CREATE UNIQUE INDEX IF NOT EXISTS order_lines_active_line_number_uidx
    ON amoeba.order_lines (business_id, order_id, line_number)
    WHERE archived_at IS NULL;

ALTER TABLE amoeba.invoice_lines
    DROP CONSTRAINT IF EXISTS invoice_lines_business_id_invoice_id_line_number_key;
CREATE UNIQUE INDEX IF NOT EXISTS invoice_lines_active_line_number_uidx
    ON amoeba.invoice_lines (business_id, invoice_id, line_number)
    WHERE archived_at IS NULL;

ALTER TABLE amoeba.vendor_bill_lines
    DROP CONSTRAINT IF EXISTS vendor_bill_lines_business_id_vendor_bill_id_line_number_key;
CREATE UNIQUE INDEX IF NOT EXISTS vendor_bill_lines_active_line_number_uidx
    ON amoeba.vendor_bill_lines (business_id, vendor_bill_id, line_number)
    WHERE archived_at IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS party_contacts_primary_active_uidx
    ON amoeba.party_contacts (business_id, party_id, contact_type)
    WHERE is_primary AND archived_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS addresses_primary_active_uidx
    ON amoeba.addresses (business_id, party_id)
    WHERE is_primary AND archived_at IS NULL;

DROP TRIGGER IF EXISTS order_lines_set_updated_at ON amoeba.order_lines;
CREATE TRIGGER order_lines_set_updated_at
    BEFORE UPDATE ON amoeba.order_lines
    FOR EACH ROW EXECUTE FUNCTION amoeba.set_updated_at();
DROP TRIGGER IF EXISTS invoice_lines_set_updated_at ON amoeba.invoice_lines;
CREATE TRIGGER invoice_lines_set_updated_at
    BEFORE UPDATE ON amoeba.invoice_lines
    FOR EACH ROW EXECUTE FUNCTION amoeba.set_updated_at();
DROP TRIGGER IF EXISTS vendor_bill_lines_set_updated_at ON amoeba.vendor_bill_lines;
CREATE TRIGGER vendor_bill_lines_set_updated_at
    BEFORE UPDATE ON amoeba.vendor_bill_lines
    FOR EACH ROW EXECUTE FUNCTION amoeba.set_updated_at();

INSERT INTO amoeba.permissions (
    id,
    permission_key,
    module_key,
    description,
    risk_level
)
SELECT
    gen_random_uuid(),
    seed.permission_key,
    seed.module_key,
    seed.description,
    seed.risk_level
FROM (
    VALUES
        ('vendors.write', 'crm', 'Create and update vendors', 'medium'),
        ('invoices.write', 'invoicing', 'Create and update invoices', 'medium'),
        ('vendor_bills.write', 'accounting', 'Create and update vendor bills', 'medium')
) AS seed(permission_key, module_key, description, risk_level)
ON CONFLICT (permission_key) DO UPDATE
SET module_key = EXCLUDED.module_key,
    description = EXCLUDED.description,
    risk_level = EXCLUDED.risk_level;

GRANT SELECT, INSERT, UPDATE ON TABLE
    amoeba.parties,
    amoeba.party_contacts,
    amoeba.addresses,
    amoeba.orders,
    amoeba.order_lines,
    amoeba.invoices,
    amoeba.invoice_lines,
    amoeba.vendor_bills,
    amoeba.vendor_bill_lines,
    amoeba.permissions
TO amoeba_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA amoeba TO amoeba_app;
