SET search_path = amoeba, extensions, public;

-- A Stripe API key is a credential that can read every payment a business has
-- ever taken, and — depending on which key is pasted — move its money. It is
-- stored the same way Gmail's tokens are: encrypted with pgcrypto under
-- AMOEBA_TOKEN_ENCRYPTION_KEY, which lives only in the application environment,
-- so a database dump on its own is not a working credential.
--
-- The key itself is never readable through the API. `key_last4` exists so a
-- person can tell which key is connected without the system ever handing it
-- back, and `key_kind` records whether Stripe can move money with it, because
-- that is the question a person actually needs answered on a settings screen.
CREATE TABLE amoeba.stripe_connections (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),

    api_key_encrypted bytea NOT NULL,
    --: Last four characters only. Enough to identify a key against the list in
    --: the Stripe dashboard, useless to anyone who steals it.
    key_last4 text NOT NULL,
    --: `restricted` keys (rk_) carry only the permissions granted to them and
    --: cannot create charges, refunds or payouts. `secret` keys (sk_) can do
    --: anything the account can. Recorded from the key's own prefix, which
    --: Stripe guarantees, rather than inferred by probing.
    key_kind text NOT NULL,
    --: `test` or `live`, also from the prefix. Connecting a test key to a real
    --: business is a mistake worth showing rather than discovering when the
    --: books come up empty.
    key_mode text NOT NULL,

    --: What Stripe said this key belongs to, captured at verification so the
    --: screen can show a name a person recognises instead of an account id.
    stripe_account_id text,
    account_name text,
    --: The read scopes the key was actually observed to have. A restricted key
    --: missing `payouts` will not sync payouts, and saying so at connect time
    --: is far kinder than a sync that silently returns nothing.
    granted_reads text[] NOT NULL DEFAULT '{}',

    status text NOT NULL DEFAULT 'active',
    --: Why a connection stopped working, in Stripe's own words. A revoked key
    --: and a network blip need different responses from a person.
    last_error text,

    verified_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    disconnected_at timestamptz,

    CONSTRAINT stripe_connections_key_kind_ck
        CHECK (key_kind IN ('restricted', 'secret')),
    CONSTRAINT stripe_connections_key_mode_ck
        CHECK (key_mode IN ('test', 'live')),
    -- Mirrors the Gmail connector's vocabulary so both connectors mean the same
    -- thing by the same word.
    CONSTRAINT stripe_connections_status_ck
        CHECK (status IN ('active', 'needs_reauth', 'disconnected')),
    CONSTRAINT stripe_connections_last4_ck
        CHECK (char_length(key_last4) = 4)
);

-- One live connection per business. A second key for the same business is a
-- replacement, not an addition, and two would make "which key did that sync
-- use" unanswerable. Disconnected rows are kept for the audit trail and are
-- excluded from the constraint.
CREATE UNIQUE INDEX stripe_connections_one_per_business_idx
    ON amoeba.stripe_connections (business_id)
    WHERE status <> 'disconnected';

CREATE INDEX stripe_connections_status_idx ON amoeba.stripe_connections (status);

DO $$
BEGIN
    EXECUTE 'ALTER TABLE amoeba.stripe_connections ENABLE ROW LEVEL SECURITY';

    EXECUTE 'DROP POLICY IF EXISTS stripe_connections_tenant_policy ON amoeba.stripe_connections';
    EXECUTE
        'CREATE POLICY stripe_connections_tenant_policy ON amoeba.stripe_connections '
        'FOR ALL TO amoeba_app, amoeba_worker '
        'USING (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
        'WITH CHECK (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid)';

    EXECUTE 'DROP POLICY IF EXISTS stripe_connections_migrator_policy ON amoeba.stripe_connections';
    EXECUTE
        'CREATE POLICY stripe_connections_migrator_policy ON amoeba.stripe_connections '
        'FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)';
END
$$;

GRANT SELECT, INSERT, UPDATE, DELETE ON amoeba.stripe_connections
    TO amoeba_app, amoeba_worker;
