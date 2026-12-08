SET search_path = amoeba, extensions, public;

-- Keep the runtime ledger vocabulary aligned with the application taxonomy.
ALTER TABLE amoeba.ledger_accounts
    ADD CONSTRAINT ledger_accounts_account_type_ck
    CHECK (account_type IN (
        'asset_receivable', 'asset_cash', 'asset_current',
        'asset_prepayments', 'asset_fixed', 'asset_non_current',
        'liability_payable', 'liability_credit_card', 'liability_current',
        'liability_non_current', 'equity', 'equity_unaffected', 'income',
        'income_other', 'expense', 'expense_depreciation',
        'expense_direct_cost', 'off_balance'
    ));

ALTER TABLE amoeba.ledger_accounts
    ADD CONSTRAINT ledger_accounts_normal_balance_ck
    CHECK (
        account_type = 'off_balance' OR normal_balance = CASE
            WHEN account_type LIKE 'asset%' OR account_type LIKE 'expense%' THEN 'debit'
            ELSE 'credit'
        END
    );

-- Tax codes describe reporting direction and account routing explicitly. The
-- legacy account_id remains for importer compatibility while new workflows use
-- the direction-specific accounts below.
ALTER TABLE amoeba.tax_codes
    ADD COLUMN direction text NOT NULL DEFAULT 'neutral'
        CHECK (direction IN ('input', 'output', 'neutral')),
    ADD COLUMN jurisdiction text,
    ADD COLUMN recoverability_percent numeric(5,2) NOT NULL DEFAULT 100
        CHECK (recoverability_percent >= 0 AND recoverability_percent <= 100),
    ADD COLUMN input_tax_account_id uuid,
    ADD COLUMN output_tax_account_id uuid,
    ADD COLUMN nonrecoverable_tax_account_id uuid,
    ADD COLUMN reporting_category text;

UPDATE amoeba.tax_codes
SET direction = CASE
    WHEN lower(tax_type) IN ('purchase', 'purchases', 'input') THEN 'input'
    WHEN lower(tax_type) IN ('sale', 'sales', 'output') THEN 'output'
    ELSE 'neutral'
END;

ALTER TABLE amoeba.tax_codes
    ADD CONSTRAINT tax_codes_input_account_fk
        FOREIGN KEY (business_id, input_tax_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    ADD CONSTRAINT tax_codes_output_account_fk
        FOREIGN KEY (business_id, output_tax_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    ADD CONSTRAINT tax_codes_nonrecoverable_account_fk
        FOREIGN KEY (business_id, nonrecoverable_tax_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id);

CREATE TABLE amoeba.tax_periods (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    tax_year integer NOT NULL,
    period_code text NOT NULL,
    starts_on date NOT NULL,
    ends_on date NOT NULL,
    status text NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'under_review', 'frozen', 'filed')),
    basis text NOT NULL DEFAULT 'accrual'
        CHECK (basis IN ('accrual', 'cash')),
    jurisdiction text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, period_code),
    CHECK (ends_on >= starts_on)
);

CREATE TABLE amoeba.tax_transactions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    tax_period_id uuid NOT NULL,
    source_type text NOT NULL,
    source_id uuid NOT NULL,
    journal_entry_id uuid,
    journal_line_id uuid,
    tax_code_id uuid,
    direction text NOT NULL CHECK (direction IN ('input', 'output', 'neutral')),
    taxable_amount numeric(20,6) NOT NULL DEFAULT 0,
    tax_amount numeric(20,6) NOT NULL DEFAULT 0,
    recoverable_amount numeric(20,6) NOT NULL DEFAULT 0,
    currency char(3) NOT NULL,
    transaction_date date NOT NULL,
    reporting_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, tax_period_id)
        REFERENCES amoeba.tax_periods (business_id, id),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id),
    FOREIGN KEY (business_id, journal_line_id)
        REFERENCES amoeba.journal_lines (business_id, id),
    FOREIGN KEY (business_id, tax_code_id)
        REFERENCES amoeba.tax_codes (business_id, id),
    CHECK (taxable_amount >= 0 AND tax_amount >= 0 AND recoverable_amount >= 0),
    CHECK (recoverable_amount <= tax_amount)
);

CREATE INDEX tax_transactions_period_idx
    ON amoeba.tax_transactions (business_id, tax_period_id, transaction_date);
