SET search_path = amoeba, extensions, public;

-- Keep vendor payment journal entries tenant-scoped and prevent orphaned or
-- cross-business references. Existing rows are validated during migration.
ALTER TABLE amoeba.vendor_bill_payments
    ADD CONSTRAINT vendor_bill_payments_journal_entry_fk
    FOREIGN KEY (business_id, journal_entry_id)
    REFERENCES amoeba.journal_entries (business_id, id);

