SET search_path = amoeba, extensions, public;

-- Single-use, short-lived `state` values for the Gmail OAuth connect flow.
--
-- The `state` parameter used to be the raw business UUID, which made it
-- guessable, unsigned, and unbound to the session that started the flow: any
-- caller who reached the (necessarily unauthenticated) callback with a valid
-- authorization code and a business id could bind a mailbox to that business.
-- A row here replaces that. `nonce` is 32 bytes of `secrets.token_urlsafe`
-- entropy, it is consumed exactly once, and it expires ten minutes after it is
-- minted; the callback reads `business_id` and `profile_id` from the row it
-- consumed rather than from anything in the request.
--
-- RLS posture: the callback is unauthenticated by construction — Google
-- redirects the browser to it — so the row must be resolvable *before* a
-- tenant is known. It is the thing that establishes which tenant the request
-- belongs to. The `business_id = current_setting('app.business_id')` policy
-- that 0019 applies to tenant tables would therefore make every row
-- unreadable at the one moment it matters. RLS is still enabled so this table
-- is not an exception to the schema-wide posture; the policies below follow
-- the same permissive-for-application-roles shape as
-- `amoeba.rate_limit_buckets` in 0033, and are safe for the same reason: the
-- row is addressable only by a secret the application minted.
CREATE TABLE IF NOT EXISTS amoeba.oauth_states (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    profile_id uuid NOT NULL REFERENCES amoeba.user_profiles(id),
    nonce text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    consumed_at timestamptz
);

ALTER TABLE amoeba.oauth_states ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS oauth_states_app_policy ON amoeba.oauth_states;
CREATE POLICY oauth_states_app_policy
    ON amoeba.oauth_states
    FOR ALL
    TO amoeba_app, amoeba_worker
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS oauth_states_migrator_policy ON amoeba.oauth_states;
CREATE POLICY oauth_states_migrator_policy
    ON amoeba.oauth_states
    FOR ALL
    TO amoeba_migrator
    USING (true)
    WITH CHECK (true);

-- DELETE is required: minting a new state prunes states that can no longer be
-- redeemed, so the table stays proportional to the number of flows currently
-- in progress rather than to every connect attempt ever made.
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE amoeba.oauth_states TO amoeba_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE amoeba.oauth_states TO amoeba_worker;

-- The callback looks a row up by nonce; the UNIQUE constraint already indexes
-- that path. This one supports the prune.
CREATE INDEX IF NOT EXISTS oauth_states_created_at_idx
    ON amoeba.oauth_states (created_at);

CREATE INDEX IF NOT EXISTS oauth_states_business_idx
    ON amoeba.oauth_states (business_id);
