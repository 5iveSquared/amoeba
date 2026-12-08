SET search_path = amoeba, extensions, public;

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
