-- The sanctioned runner (./scripts/local_db.sh migrate) already applies this
-- whole file inside one transaction, so it is safe by default. The
-- DROP COLUMN / regenerate pair below must not be interrupted mid-flight --
-- a hand run must therefore use `psql -1 -f` (single-transaction mode), not
-- plain `-f`, or a failure between the DROP and the re-add would leave the
-- table with no is_active column at all.
SET search_path = amoeba, extensions, public;

-- Gmail connections need to distinguish "expired, reconnect me" from "never
-- connected" and from "the user deliberately disconnected". Previously all
-- three collapsed into is_active = false, so the UI showed the same
-- never-connected state for every one of them.
--
-- status is the single source of truth. is_active is regenerated as a computed
-- column so the existing `WHERE is_active = true` read sites keep working
-- unchanged, while there is only one column anyone can write.

ALTER TABLE amoeba.gmail_connections
    ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'needs_reauth', 'disconnected')),
    ADD COLUMN IF NOT EXISTS needs_reauth_at timestamptz;

-- One-time classification of rows that predate the column. A deliberate
-- disconnect clears refresh_token; an expiry leaves it. refresh_token is
-- NOT NULL (0029), so this compares directly rather than via COALESCE. This
-- heuristic is used here and never again.
UPDATE amoeba.gmail_connections
SET status = CASE
        WHEN is_active THEN 'active'
        WHEN refresh_token <> '' THEN 'needs_reauth'
        ELSE 'disconnected'
    END,
    -- updated_at is the best available lower bound for when a backfilled
    -- connection actually went bad -- same precedent as classified_at in
    -- 0034. Rows landing in the other two states leave this NULL.
    needs_reauth_at = CASE
        WHEN NOT is_active AND refresh_token <> '' THEN updated_at
        ELSE NULL
    END
WHERE status = 'active';

ALTER TABLE amoeba.gmail_connections DROP COLUMN IF EXISTS is_active;
ALTER TABLE amoeba.gmail_connections
    ADD COLUMN IF NOT EXISTS is_active boolean
        GENERATED ALWAYS AS (status = 'active') STORED;

CREATE INDEX IF NOT EXISTS gmail_connections_status_idx
    ON amoeba.gmail_connections (status);
