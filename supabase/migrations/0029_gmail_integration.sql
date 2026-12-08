SET search_path = amoeba, extensions, public;

CREATE TABLE IF NOT EXISTS amoeba.gmail_connections (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL UNIQUE REFERENCES amoeba.businesses(id),
    connected_by_profile_id uuid REFERENCES amoeba.user_profiles(id),
    gmail_address text NOT NULL,
    refresh_token text NOT NULL,
    access_token text NOT NULL DEFAULT '',
    token_expires_at timestamptz,
    pubsub_watch_expiry timestamptz,
    last_history_id text,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS amoeba.gmail_sender_trust (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    sender_email text NOT NULL,
    approve_count integer NOT NULL DEFAULT 0,
    dismiss_count integer NOT NULL DEFAULT 0,
    is_trusted boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, sender_email)
);

CREATE TABLE IF NOT EXISTS amoeba.email_inbox_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    gmail_message_id text NOT NULL,
    sender_email text NOT NULL,
    sender_name text,
    subject text,
    received_at timestamptz,
    classification text CHECK (classification IN ('bill', 'invoice', 'receipt')),
    confidence numeric(4,3),
    extracted_vendor text,
    extracted_amount numeric(20,6),
    extracted_currency text,
    extracted_due_date date,
    status text NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review','auto_drafted','approved','dismissed')),
    draft_invoice_id uuid,
    reviewed_by_profile_id uuid REFERENCES amoeba.user_profiles(id),
    reviewed_at timestamptz,
    last_reminder_sent_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, gmail_message_id)
);

ALTER TABLE amoeba.invoices ADD COLUMN IF NOT EXISTS last_reminder_sent_at timestamptz;

-- Role permissions for Gmail tables
GRANT SELECT, INSERT, UPDATE ON TABLE amoeba.gmail_connections TO amoeba_app;
GRANT SELECT, INSERT, UPDATE ON TABLE amoeba.gmail_sender_trust TO amoeba_app;
GRANT SELECT, INSERT, UPDATE ON TABLE amoeba.email_inbox_items TO amoeba_app;

-- Indexes for gmail_sender_trust
CREATE INDEX IF NOT EXISTS gmail_sender_trust_business_trusted_idx
    ON amoeba.gmail_sender_trust (business_id, is_trusted);

-- Indexes for email_inbox_items
CREATE INDEX IF NOT EXISTS email_inbox_items_business_status_idx
    ON amoeba.email_inbox_items (business_id, status);

CREATE INDEX IF NOT EXISTS email_inbox_items_business_created_idx
    ON amoeba.email_inbox_items (business_id, created_at DESC);
