SET search_path = amoeba, extensions, public;

-- Fixed-window abuse counters for the unauthenticated storefront endpoints.
--
-- This table deliberately has no business_id. `scope_key` is an opaque bucket
-- identifier — a client IP for per-caller limits, a business id for per-shop
-- limits — and the row carries nothing but a counter, so the tenant policy
-- pattern from 0019 would make per-IP buckets unaddressable without leaking
-- anything if it did apply. RLS is still enabled so the table is not an
-- exception to the schema-wide posture; the policies below are permissive for
-- the application roles only.
CREATE TABLE IF NOT EXISTS amoeba.rate_limit_buckets (
    scope_key text NOT NULL,
    window_start timestamptz NOT NULL,
    request_count integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scope_key, window_start)
);

ALTER TABLE amoeba.rate_limit_buckets ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS rate_limit_buckets_app_policy ON amoeba.rate_limit_buckets;
CREATE POLICY rate_limit_buckets_app_policy
    ON amoeba.rate_limit_buckets
    FOR ALL
    TO amoeba_app, amoeba_worker
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS rate_limit_buckets_migrator_policy ON amoeba.rate_limit_buckets;
CREATE POLICY rate_limit_buckets_migrator_policy
    ON amoeba.rate_limit_buckets
    FOR ALL
    TO amoeba_migrator
    USING (true)
    WITH CHECK (true);

-- DELETE is required: the limiter prunes a scope's expired windows in the same
-- statement that increments the current one, which keeps the table proportional
-- to the number of currently active callers rather than to total traffic.
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE amoeba.rate_limit_buckets TO amoeba_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE amoeba.rate_limit_buckets TO amoeba_worker;

-- Supports an out-of-band sweep of abandoned scopes that never return.
CREATE INDEX IF NOT EXISTS rate_limit_buckets_window_start_idx
    ON amoeba.rate_limit_buckets (window_start);
