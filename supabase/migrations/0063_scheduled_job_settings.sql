SET search_path = amoeba, extensions, public;

-- An install-wide on/off switch per scheduled job (the Automations screen).
--
-- One row per job the operator has decided about; no row means "the default"
-- (see `services/scheduled_job_settings.py`, which owns the defaults). Like
-- `scheduled_job_runs` (0057) this is deployment-wide, not tenant-scoped: the
-- schedulers sweep every business in one pass, so there is no business to
-- scope a switch to, and no RLS policy keyed on one.
--
-- `job_key` is deliberately unconstrained and not a foreign key, for 0057's
-- reason: the set of jobs is the registry in code, and a job added in a release
-- must not need a migration before it can be switched.
--
-- `version` is the optimistic-concurrency token. Version 0 is "no row yet" and
-- is never stored; the first write inserts version 1.
CREATE TABLE amoeba.scheduled_job_settings (
    job_key text PRIMARY KEY,
    enabled boolean NOT NULL,
    version integer NOT NULL DEFAULT 1,
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid
);

-- RLS is on because every amoeba table has it (test_schema_contract), but the
-- policies are unscoped on purpose: this is one switch per job for the whole
-- install, so there is no business to scope to. Who may flip a switch is
-- decided by the routes; the database only has to admit the request role.
DO $$
BEGIN
    EXECUTE 'ALTER TABLE amoeba.scheduled_job_settings ENABLE ROW LEVEL SECURITY';

    EXECUTE 'DROP POLICY IF EXISTS scheduled_job_settings_app_policy ON amoeba.scheduled_job_settings';
    EXECUTE
        'CREATE POLICY scheduled_job_settings_app_policy ON amoeba.scheduled_job_settings '
        'FOR ALL TO amoeba_app USING (true) WITH CHECK (true)';

    -- The worker only ever reads whether a job is switched on.
    EXECUTE 'DROP POLICY IF EXISTS scheduled_job_settings_worker_policy ON amoeba.scheduled_job_settings';
    EXECUTE
        'CREATE POLICY scheduled_job_settings_worker_policy ON amoeba.scheduled_job_settings '
        'FOR SELECT TO amoeba_worker USING (true)';

    EXECUTE 'DROP POLICY IF EXISTS scheduled_job_settings_migrator_policy ON amoeba.scheduled_job_settings';
    EXECUTE
        'CREATE POLICY scheduled_job_settings_migrator_policy ON amoeba.scheduled_job_settings '
        'FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)';
END
$$;

GRANT SELECT, INSERT, UPDATE ON amoeba.scheduled_job_settings TO amoeba_app;
GRANT SELECT ON amoeba.scheduled_job_settings TO amoeba_worker;
GRANT ALL PRIVILEGES ON amoeba.scheduled_job_settings TO amoeba_migrator;

-- 0019's default privileges hand INSERT/UPDATE to the worker; take them back.
REVOKE INSERT, UPDATE, DELETE ON amoeba.scheduled_job_settings FROM amoeba_worker;
REVOKE DELETE ON amoeba.scheduled_job_settings FROM amoeba_app;

COMMENT ON TABLE amoeba.scheduled_job_settings IS
    'Install-wide on/off switch per scheduled job. No row means the default in '
    'services/scheduled_job_settings.py. Not tenant-scoped.';
