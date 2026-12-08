SET search_path = amoeba, extensions, public;

-- Deployment configuration entered in the app (docs/features/setup-configuration.md).
--
-- Production ran without AMOEBA_GOOGLE_CLIENT_ID, AMOEBA_GOOGLE_CLIENT_SECRET,
-- AMOEBA_FRONTEND_URL or an Anthropic key. "Connect Gmail" therefore sent an
-- empty `client_id` to Google, which answered "Access blocked: Authorization
-- Error — Missing required parameter: client_id", and nothing in Amoeba said
-- what was wrong. Anyone self-hosting meets the same wall with the same
-- silence, so an Owner can now enter these on a Setup screen instead.
--
-- An environment variable still wins whenever it is set, so a deployment that
-- prefers env-only configuration never has a value in this table, and existing
-- deployments keep booting exactly as they did.

-- Deployment-wide, so deliberately no `business_id` and no tenant policy: one
-- Google OAuth client and one Anthropic key serve the whole installation, and a
-- per-business copy would be a second answer to a question with one answer.
-- The values are secrets, so they are encrypted with the same pgcrypto path
-- Gmail's tokens and Stripe's keys take (`services/secrets.py`), and no route
-- ever returns one — only `configured: true|false` and, for the two that are
-- not secret, a masked hint.
CREATE TABLE amoeba.deployment_settings (
    --: The setting's name, matching the environment variable it stands in for
    --: minus the AMOEBA_ prefix (`google_client_id`, `anthropic_api_key`, ...).
    --: One row per setting, hence the natural primary key.
    key text PRIMARY KEY,
    value_encrypted bytea NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    version integer NOT NULL DEFAULT 1,

    CONSTRAINT deployment_settings_key_shape_ck
        CHECK (key ~ '^[a-z][a-z0-9_]{2,63}$'),

    -- `token_encryption_key` and `google_scheduler_token` can never be stored
    -- here, and that is a property of the system rather than a convention the
    -- application is trusted to remember:
    --
    -- * `token_encryption_key` is what encrypts every other row in this table.
    --   Keeping it in the table it protects would make the encryption
    --   decorative — a database dump would carry both the ciphertext and the
    --   key that opens it.
    -- * `google_scheduler_token` authenticates Cloud Scheduler and Pub/Sub
    --   *into* the application, and that check runs before any database read.
    --   A value here could not be consulted in time, and a deployment that
    --   believed it had set one would be running the open endpoints it thought
    --   it had just closed.
    --
    -- Both stay environment-only. The Setup screen shows them as instructions.
    CONSTRAINT deployment_settings_not_env_only_ck
        CHECK (key NOT IN ('token_encryption_key', 'google_scheduler_token'))
);

CREATE TRIGGER deployment_settings_set_updated_at
    BEFORE UPDATE ON amoeba.deployment_settings
    FOR EACH ROW EXECUTE FUNCTION amoeba.set_updated_at();

DO $$
BEGIN
    EXECUTE 'ALTER TABLE amoeba.deployment_settings ENABLE ROW LEVEL SECURITY';

    -- No tenant predicate to write: the table has no business_id. What the
    -- policy still decides is *which roles* may see it at all, and every read
    -- path (the Gmail OAuth flow under amoeba_app, the classifier and the task
    -- worker under amoeba_worker) needs SELECT.
    EXECUTE 'DROP POLICY IF EXISTS deployment_settings_read_policy ON amoeba.deployment_settings';
    EXECUTE
        'CREATE POLICY deployment_settings_read_policy ON amoeba.deployment_settings '
        'FOR SELECT TO amoeba_app, amoeba_worker USING (true)';

    -- Writing is the Setup route, which runs under amoeba_app like every other
    -- request and is gated on `deployment.configure` in the application. The
    -- worker deliberately gets no write policy: a background job has no
    -- business changing the deployment's own configuration.
    EXECUTE 'DROP POLICY IF EXISTS deployment_settings_write_policy ON amoeba.deployment_settings';
    EXECUTE
        'CREATE POLICY deployment_settings_write_policy ON amoeba.deployment_settings '
        'FOR ALL TO amoeba_app USING (true) WITH CHECK (true)';

    EXECUTE 'DROP POLICY IF EXISTS deployment_settings_migrator_policy ON amoeba.deployment_settings';
    EXECUTE
        'CREATE POLICY deployment_settings_migrator_policy ON amoeba.deployment_settings '
        'FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)';
END
$$;

GRANT SELECT ON amoeba.deployment_settings TO amoeba_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON amoeba.deployment_settings TO amoeba_app;
GRANT ALL PRIVILEGES ON amoeba.deployment_settings TO amoeba_migrator;

-- Entering a deployment's Google OAuth client, its Anthropic key or its public
-- URL is a high-risk act: the first two are credentials, and the third decides
-- the callback Google is told to send people back to.
INSERT INTO amoeba.permissions (permission_key, module_key, description, risk_level)
VALUES (
    'deployment.configure',
    'business',
    'Enter the deployment''s Google OAuth client, Anthropic key and public URL',
    'high'
)
ON CONFLICT (permission_key) DO NOTHING;

-- Granted wherever `agents.configure` is already held. Whoever can decide what
-- the agents may do is already the person who would be asked for the key that
-- lets them run, and an upgrade should not leave today's Owners looking at a
-- Setup screen they cannot use.
INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id)
SELECT rp.business_id, rp.role_id, target.id
FROM amoeba.role_permissions rp
JOIN amoeba.permissions source ON source.id = rp.permission_id
CROSS JOIN amoeba.permissions target
WHERE source.permission_key = 'agents.configure'
  AND target.permission_key = 'deployment.configure'
ON CONFLICT DO NOTHING;
