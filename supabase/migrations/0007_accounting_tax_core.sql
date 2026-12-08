SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.ledger_accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    account_code text NOT NULL,
    name text NOT NULL,
    account_type text NOT NULL,
    normal_balance text NOT NULL CHECK (normal_balance IN ('debit','credit')),
    parent_account_id uuid,
    currency char(3),
    reconcile boolean NOT NULL DEFAULT false,
    active boolean NOT NULL DEFAULT true,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, account_code),
    FOREIGN KEY (business_id, parent_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id)
);

CREATE TABLE amoeba.accounting_journals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    journal_code text NOT NULL,
    name text NOT NULL,
    journal_type text NOT NULL,
    default_debit_account_id uuid,
    default_credit_account_id uuid,
    currency char(3),
    active boolean NOT NULL DEFAULT true,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, journal_code),
    FOREIGN KEY (business_id, default_debit_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    FOREIGN KEY (business_id, default_credit_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id)
);

CREATE TABLE amoeba.fiscal_periods (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    starts_on date NOT NULL,
    ends_on date NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','soft_closed','closed')),
    closed_at timestamptz,
    closed_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, starts_on, ends_on),
    CHECK (ends_on >= starts_on)
);

CREATE TABLE amoeba.journal_entries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    journal_id uuid NOT NULL,
    fiscal_period_id uuid,
    entry_number text NOT NULL,
    entry_date date NOT NULL,
    status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','posted','cancelled','reversed')),
    reference text,
    description text,
    currency char(3) NOT NULL,
    exchange_rate numeric(24,12) NOT NULL DEFAULT 1,
    source_type text,
    source_id uuid,
    reversal_of_entry_id uuid,
    posted_at timestamptz,
    posted_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, entry_number),
    FOREIGN KEY (business_id, journal_id)
        REFERENCES amoeba.accounting_journals (business_id, id),
    FOREIGN KEY (business_id, fiscal_period_id)
        REFERENCES amoeba.fiscal_periods (business_id, id),
    FOREIGN KEY (business_id, reversal_of_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id)
);

CREATE TABLE amoeba.journal_lines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    journal_entry_id uuid NOT NULL,
    line_number integer NOT NULL,
    ledger_account_id uuid NOT NULL,
    party_id uuid,
    description text,
    debit numeric(20,6) NOT NULL DEFAULT 0 CHECK (debit >= 0),
    credit numeric(20,6) NOT NULL DEFAULT 0 CHECK (credit >= 0),
    amount_currency numeric(20,6),
    currency char(3),
    due_date date,
    reconciliation_reference text,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, journal_entry_id, line_number),
    CHECK (NOT (debit > 0 AND credit > 0)),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id),
    FOREIGN KEY (business_id, ledger_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    FOREIGN KEY (business_id, party_id)
        REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.posting_rules (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    rule_key text NOT NULL,
    source_type text NOT NULL,
    configuration jsonb NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, rule_key)
);

CREATE TABLE amoeba.tax_codes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    tax_code text NOT NULL,
    name text NOT NULL,
    tax_type text NOT NULL,
    scope text,
    account_id uuid,
    active boolean NOT NULL DEFAULT true,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, tax_code),
    FOREIGN KEY (business_id, account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id)
);

CREATE TABLE amoeba.tax_rates (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    tax_code_id uuid NOT NULL,
    name text NOT NULL,
    rate numeric(12,8) NOT NULL,
    price_included boolean NOT NULL DEFAULT false,
    effective_from date,
    effective_to date,
    active boolean NOT NULL DEFAULT true,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, tax_code_id)
        REFERENCES amoeba.tax_codes (business_id, id)
);

CREATE TABLE amoeba.vendor_bills (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    vendor_id uuid NOT NULL,
    bill_number text NOT NULL,
    vendor_reference text,
    status text NOT NULL DEFAULT 'draft',
    bill_date date,
    due_date date,
    currency char(3) NOT NULL,
    exchange_rate numeric(24,12) NOT NULL DEFAULT 1,
    subtotal numeric(20,6) NOT NULL DEFAULT 0,
    tax_total numeric(20,6) NOT NULL DEFAULT 0,
    total numeric(20,6) NOT NULL DEFAULT 0,
    amount_paid numeric(20,6) NOT NULL DEFAULT 0,
    amount_due numeric(20,6) NOT NULL DEFAULT 0,
    journal_entry_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, bill_number),
    FOREIGN KEY (business_id, vendor_id) REFERENCES amoeba.parties (business_id, id),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id)
);

CREATE TABLE amoeba.vendor_bill_lines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    vendor_bill_id uuid NOT NULL,
    line_number integer NOT NULL,
    description text NOT NULL,
    product_id uuid,
    quantity numeric(20,6) NOT NULL DEFAULT 1,
    unit_price numeric(20,6) NOT NULL DEFAULT 0,
    subtotal numeric(20,6) NOT NULL DEFAULT 0,
    tax_amount numeric(20,6) NOT NULL DEFAULT 0,
    expense_account_id uuid,
    tax_code_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, vendor_bill_id, line_number),
    FOREIGN KEY (business_id, vendor_bill_id)
        REFERENCES amoeba.vendor_bills (business_id, id),
    FOREIGN KEY (business_id, expense_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    FOREIGN KEY (business_id, tax_code_id)
        REFERENCES amoeba.tax_codes (business_id, id)
);

