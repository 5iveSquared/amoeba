SET search_path = amoeba, extensions, public;

-- A heartbeat for scheduled work (the Automations screen).
--
-- The incident this table exists for: Gmail stopped pulling bills, 237 messages
-- piled up, and nobody found out for forty days. No Cloud Scheduler job had
-- ever been created, so `POST /v1/connectors/gmail/scan-all` had never once
-- been called — and because nothing recorded an invocation, there was no
-- difference anywhere in the product between "the sweep ran and found nothing"
-- and "the sweep has never run in the life of this deployment". Every screen
-- looked healthy.
--
-- One row per invocation of a scheduled route. That is the whole idea: "last
-- run" becomes a fact that was written down rather than a thing inferred from
-- the side effects of work that may not have happened.
--
-- ── Not 0018's `automation_runs` ─────────────────────────────────────────────
--
-- 0018 built a scaffold for user-defined automations — `automations`,
-- `automation_versions`, `automation_schedules`, `automation_runs`,
-- `automation_run_steps` — and nothing was ever written to any of them. Its
-- `automation_runs` is a run *of one of those automations*: `automation_id` and
-- `automation_version_id` are both NOT NULL and both point at rows that do not
-- exist and will not, because a Cloud Scheduler job hitting
-- `/v1/connectors/gmail/scan-all` is not a user-defined automation and has no
-- version to name. Hence a separate table under its own name: what this records
-- is the run of a *scheduled job*, which is a different noun. The 0018 tables
-- are left exactly as they are, empty.
--
-- ── Deployment-wide work, per-business results ───────────────────────────────
--
-- A scheduler call is deployment-wide. Cloud Scheduler hits one URL with the
-- deployment's own token, the route runs as `amoeba_worker` with no
-- `app.business_id` set, and it sweeps every tenant in one pass. The results
-- are per business: this mailbox was scanned, that one was skipped.
--
-- 0054 met the same split in the task queue and answered it by keeping
-- `agent_tasks` strictly tenant-scoped and handing the worker two SECURITY
-- DEFINER functions that return business ids and nothing else. The same
-- reasoning, applied to a row that *is* the deployment-wide invocation, points
-- the other way: `business_id` is nullable, NULL means "the whole deployment",
-- and the tenant policy admits those rows to every business rather than hiding
-- them from all of them.
--
-- That nullable column is the trap 0052 documented on `amoeba.tools`: a
-- `business_id = app.business_id` policy makes a NULL-business row invisible to
-- amoeba_app forever, which here would mean every tenant's Automations screen
-- reporting "never run" about jobs that run every fifteen minutes — the exact
-- lie the screen was built to stop telling. Hence `business_id IS NULL OR …`
-- below, stated once, where it cannot be forgotten.
--
-- Nothing writes an attributed (non-NULL) row yet. The column is here because
-- a per-business heartbeat — "your mailbox, specifically, was last scanned at
-- 14:05" — is the obvious next thing to want, and adding it later would mean
-- revisiting this policy under pressure instead of now.
--
-- ── What a row may contain ───────────────────────────────────────────────────
--
-- `summary` is counts, written by `services/scheduled_jobs.py` from the
-- route's own response payload: `{"scanned": 12, "found": 3, "skipped": 0}`.
-- Integers and list lengths only, never a message body, a subject line, an
-- email address or anything else a tenant's mail passed through — a row here is
-- readable by every business in the deployment (see the policy below), so it
-- must hold nothing that belongs to one of them.
--
-- `error` is the failure's own words, truncated. A failed invocation is the
-- single most valuable row this table can hold, so it is written on the failure
-- path as well as the success path.
CREATE TABLE amoeba.scheduled_job_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    --: Which scheduled job ran, from the registry in
    --: `services/scheduled_jobs.py` (`gmail_scan_all`, `agent_tasks_run`, …).
    --: Deliberately not a foreign key: the set of jobs is a property of the
    --: code that serves the routes, and a job added in a release should not need
    --: a migration before its first run can be recorded.
    job_key text NOT NULL,
    --: NULL for a deployment-wide invocation, which is every row today. See
    --: the note above before giving this a value.
    business_id uuid REFERENCES amoeba.businesses(id),
    started_at timestamptz NOT NULL DEFAULT now(),
    --: NULL together with `ok` while a run is in flight, or forever if the
    --: process was killed mid-run. The screen reports that honestly rather than
    --: counting it as a success.
    finished_at timestamptz,
    ok boolean,
    --: Counts, never content. `{}` when the route returned nothing countable.
    summary jsonb NOT NULL DEFAULT '{}'::jsonb,
    error text,
    --: Ties a run to its request in the logs (`X-Request-ID`).
    request_id text,

    CONSTRAINT scheduled_job_runs_job_key_ck CHECK (job_key ~ '^[a-z][a-z0-9_]{2,63}$'),
    CONSTRAINT scheduled_job_runs_error_len_ck CHECK (error IS NULL OR length(error) <= 2000),
    CONSTRAINT scheduled_job_runs_request_id_len_ck
        CHECK (request_id IS NULL OR length(request_id) <= 200),
    -- Finished and judged, or neither. A `finished_at` with no verdict would be
    -- a run the screen could not classify, and "I cannot tell" is the state
    -- this whole table exists to abolish.
    CONSTRAINT scheduled_job_runs_finished_ck CHECK ((finished_at IS NULL) = (ok IS NULL)),
    CONSTRAINT scheduled_job_runs_order_ck
        CHECK (finished_at IS NULL OR finished_at >= started_at)
);

-- The screen's only hot question, once per job: "the latest row for this job".
-- Also the ordering the pruner below walks.
CREATE INDEX scheduled_job_runs_job_started_idx
    ON amoeba.scheduled_job_runs (job_key, started_at DESC);

-- For the attributed rows a future per-business heartbeat would write. Partial,
-- so it costs nothing while every row is deployment-wide.
CREATE INDEX scheduled_job_runs_business_job_idx
    ON amoeba.scheduled_job_runs (business_id, job_key, started_at DESC)
    WHERE business_id IS NOT NULL;

-- ── Keeping it bounded ───────────────────────────────────────────────────────
--
-- Four jobs, two of them every fifteen minutes, is roughly 200 rows a day
-- forever. There is no cron inside PostgreSQL here to sweep it, and a table
-- that only grows is how a diagnostic turns into a liability, so the writer
-- prunes: `services/scheduled_jobs.record` deletes everything outside the
-- newest `KEEP_PER_JOB` rows for the same (job_key, business_id) immediately
-- after inserting, in the same transaction, using the index above.
--
-- Two properties matter more than the retention number itself:
--
-- * The newest row of a job is never pruned. If pruning could remove a job's
--   last run, a quiet deployment would silently go back to reporting "never
--   run" — the original bug, reintroduced by its own housekeeping.
-- * Pruning is scoped to the group just written, so one chatty job cannot
--   evict another job's history, and deployment-wide rows cannot evict a
--   business's attributed ones.
--
-- Hence DELETE in the worker's grants below. amoeba_app has no DELETE: nothing
-- a person does should be able to erase the record of what the automation did.

DO $$
BEGIN
    EXECUTE 'ALTER TABLE amoeba.scheduled_job_runs ENABLE ROW LEVEL SECURITY';

    -- Read-only for the request role, and scoped: deployment-wide rows plus
    -- this business's own. The NULL branch is what makes the screen work at
    -- all (see the long note above); it is safe because a NULL-business row
    -- carries counts and a job name and nothing tenant-specific.
    EXECUTE 'DROP POLICY IF EXISTS scheduled_job_runs_read_policy ON amoeba.scheduled_job_runs';
    EXECUTE
        'CREATE POLICY scheduled_job_runs_read_policy ON amoeba.scheduled_job_runs '
        'FOR SELECT TO amoeba_app USING ('
        '  business_id IS NULL '
        '  OR business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid'
        ')';

    -- The worker is the only writer, and writes with no business set — the
    -- scheduler routes authenticate with the deployment's token and run as
    -- amoeba_worker across tenants, exactly as 0054's scheduler does. A
    -- tenant-shaped predicate here would reject every row it ever tries to
    -- write, which is how the Gmail sweep once shipped seeing nobody at all.
    EXECUTE 'DROP POLICY IF EXISTS scheduled_job_runs_worker_policy ON amoeba.scheduled_job_runs';
    EXECUTE
        'CREATE POLICY scheduled_job_runs_worker_policy ON amoeba.scheduled_job_runs '
        'FOR ALL TO amoeba_worker USING (true) WITH CHECK (true)';

    EXECUTE 'DROP POLICY IF EXISTS scheduled_job_runs_migrator_policy ON amoeba.scheduled_job_runs';
    EXECUTE
        'CREATE POLICY scheduled_job_runs_migrator_policy ON amoeba.scheduled_job_runs '
        'FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)';
END
$$;

-- Stated rather than assumed, as 0052 and 0054 do: a later REVOKE sweep cannot
-- quietly stop the heartbeat without this file disagreeing.
GRANT SELECT ON amoeba.scheduled_job_runs TO amoeba_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON amoeba.scheduled_job_runs TO amoeba_worker;
GRANT ALL PRIVILEGES ON amoeba.scheduled_job_runs TO amoeba_migrator;

-- And taken back, because granting SELECT alone does not withhold the rest.
-- `0019` left `ALTER DEFAULT PRIVILEGES IN SCHEMA amoeba GRANT SELECT, INSERT,
-- UPDATE ON TABLES TO amoeba_app, amoeba_worker` standing, so this table
-- arrived writable by the request role without anybody deciding that. Nothing a
-- person does should be able to write or erase the record of what the
-- automation did — a heartbeat somebody can edit is not evidence — and the
-- read policy above would have permitted it (RLS restricts rows, not verbs).
REVOKE INSERT, UPDATE, DELETE ON amoeba.scheduled_job_runs FROM amoeba_app;

COMMENT ON TABLE amoeba.scheduled_job_runs IS
    'One row per invocation of a scheduled route. NULL business_id means the '
    'invocation was deployment-wide, which is every row today. No row has ever '
    'existed for a job the deployment never scheduled — that absence is the '
    'answer the Automations screen reports as "never run".';
