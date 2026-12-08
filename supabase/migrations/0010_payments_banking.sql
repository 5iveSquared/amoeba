SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.payments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    payment_number text NOT NULL,
    party_id uuid,
    direction text NOT NULL CHECK (direction IN ('inbound','outbound')),
    status text NOT NULL DEFAULT 'pending',
    payment_date date,
    currency char(3) NOT NULL,
    amount numeric(20,6) NOT NULL,
    exchange_rate numeric(24,12) NOT NULL DEFAULT 1,
    provider text,
    provider_payment_id text,
    journal_entry_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, payment_number),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id)
);

CREATE TABLE amoeba.payment_allocations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    payment_id uuid NOT NULL,
    invoice_id uuid,
    vendor_bill_id uuid,
    amount numeric(20,6) NOT NULL CHECK (amount >= 0),
    allocated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    CHECK ((invoice_id IS NOT NULL)::integer + (vendor_bill_id IS NOT NULL)::integer = 1),
    FOREIGN KEY (business_id, payment_id) REFERENCES amoeba.payments (business_id, id),
    FOREIGN KEY (business_id, invoice_id) REFERENCES amoeba.invoices (business_id, id),
    FOREIGN KEY (business_id, vendor_bill_id)
        REFERENCES amoeba.vendor_bills (business_id, id)
);

CREATE TABLE amoeba.refunds (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    refund_number text NOT NULL,
    payment_id uuid,
    invoice_id uuid,
    status text NOT NULL DEFAULT 'pending',
    currency char(3) NOT NULL,
    amount numeric(20,6) NOT NULL CHECK (amount >= 0),
    reason text,
    provider_refund_id text,
    journal_entry_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, refund_number),
    FOREIGN KEY (business_id, payment_id) REFERENCES amoeba.payments (business_id, id),
    FOREIGN KEY (business_id, invoice_id) REFERENCES amoeba.invoices (business_id, id),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id)
);

CREATE TABLE amoeba.bank_accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    account_name text NOT NULL,
    bank_name text,
    masked_account_number text,
    currency char(3) NOT NULL,
    ledger_account_id uuid NOT NULL,
    connector_instance_id uuid,
    status text NOT NULL DEFAULT 'active',
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, ledger_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id)
);

CREATE TABLE amoeba.bank_transactions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    bank_account_id uuid NOT NULL,
    external_id text,
    transaction_date date NOT NULL,
    posted_at timestamptz,
    description text,
    amount numeric(20,6) NOT NULL,
    currency char(3) NOT NULL,
    status text NOT NULL DEFAULT 'posted',
    counterparty_name text,
    journal_entry_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, bank_account_id)
        REFERENCES amoeba.bank_accounts (business_id, id),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id)
);
CREATE UNIQUE INDEX bank_transactions_external_uidx
    ON amoeba.bank_transactions (business_id, bank_account_id, external_id)
    WHERE external_id IS NOT NULL;

CREATE TABLE amoeba.reconciliations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    reconciliation_number text NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    reconciled_at timestamptz,
    reconciled_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, reconciliation_number)
);

CREATE TABLE amoeba.reconciliation_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    reconciliation_id uuid NOT NULL,
    bank_transaction_id uuid,
    journal_line_id uuid,
    amount numeric(20,6) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, reconciliation_id)
        REFERENCES amoeba.reconciliations (business_id, id),
    FOREIGN KEY (business_id, bank_transaction_id)
        REFERENCES amoeba.bank_transactions (business_id, id),
    FOREIGN KEY (business_id, journal_line_id)
        REFERENCES amoeba.journal_lines (business_id, id)
);

