SET search_path = amoeba, extensions, public;

-- The agent task queue (docs/features/agent-runtime.md, "Triggers and the task
-- queue — workstream T").
--
-- `agent_tasks` has existed since 0017, with RLS from 0019/0036 and
-- SELECT/INSERT/UPDATE for amoeba_app and amoeba_worker from 0019. What it
-- lacked is everything that makes it a queue: what to run, how to recognise the
-- same event twice, and what happened the last time it was tried.
--
-- ── agent_key, not only agent_id ─────────────────────────────────────────────
--
-- A task names its agent by `agent_key` and `agent_id` becomes nullable. Events
-- start arriving before the agents that will handle them exist: the overdue
-- invoice sweep queues work for `collections`, which ships in Wave 3. With
-- `agent_id NOT NULL` that event has nowhere to go but the floor. Keyed by
-- `agent_key`, the task is recorded now, marked `skipped` with the reason when
-- no such agent is registered, and the same event is revived the next time it
-- is enqueued once the agent exists — no migration, no backfill. `agent_id` is
-- filled in when a run actually starts, so the foreign key still ties every
-- task that ran to the agent row that ran it.
--
-- The dedupe key is unique per (business, agent_key): "invoice X became
-- overdue on date D" is one piece of work for collections however many times
-- the daily sweep notices it.

ALTER TABLE amoeba.agent_tasks
    ADD COLUMN IF NOT EXISTS agent_key text,
    ADD COLUMN IF NOT EXISTS dedupe_key text,
    --: What the agent is asked to do, as data. Handed to `run_agent` as its
    --: `input`; never interpolated into a prompt.
    ADD COLUMN IF NOT EXISTS input jsonb NOT NULL DEFAULT '{}'::jsonb,
    --: Runs started for this task. A task paused by an agent's status or the
    --: budget does not spend an attempt.
    ADD COLUMN IF NOT EXISTS attempts integer NOT NULL DEFAULT 0,
    --: When a `queued` (retrying) or `waiting` task is next eligible. NULL means
    --: `scheduled_at`, or immediately.
    ADD COLUMN IF NOT EXISTS next_attempt_at timestamptz,
    ADD COLUMN IF NOT EXISTS last_error text,
    ADD COLUMN IF NOT EXISTS started_at timestamptz,
    ADD COLUMN IF NOT EXISTS completed_at timestamptz;

-- Rows written before this migration (none are expected: nothing wrote this
-- table until now) keep a key and an identity of their own.
UPDATE amoeba.agent_tasks t
SET agent_key = a.agent_key
FROM amoeba.agents a
WHERE t.agent_key IS NULL AND a.business_id = t.business_id AND a.id = t.agent_id;
UPDATE amoeba.agent_tasks SET agent_key = 'unknown' WHERE agent_key IS NULL;
UPDATE amoeba.agent_tasks SET dedupe_key = 'task:' || id::text WHERE dedupe_key IS NULL;

ALTER TABLE amoeba.agent_tasks
    ALTER COLUMN agent_key SET NOT NULL,
    ALTER COLUMN dedupe_key SET NOT NULL,
    ALTER COLUMN agent_id DROP NOT NULL;

UPDATE amoeba.agent_tasks
SET status = 'queued'
WHERE status NOT IN ('queued', 'running', 'waiting', 'completed', 'failed', 'skipped', 'cancelled');

ALTER TABLE amoeba.agent_tasks
    ADD CONSTRAINT agent_tasks_status_ck CHECK (
        status IN ('queued', 'running', 'waiting', 'completed', 'failed', 'skipped', 'cancelled')
    ),
    ADD CONSTRAINT agent_tasks_attempts_ck CHECK (attempts >= 0),
    ADD CONSTRAINT agent_tasks_agent_key_ck CHECK (length(agent_key) BETWEEN 1 AND 100),
    ADD CONSTRAINT agent_tasks_dedupe_key_ck CHECK (length(dedupe_key) BETWEEN 1 AND 300),
    ADD CONSTRAINT agent_tasks_dedupe_uq UNIQUE (business_id, agent_key, dedupe_key);

-- The scheduler's question: which tasks are due, oldest first.
CREATE INDEX IF NOT EXISTS agent_tasks_due_idx
    ON amoeba.agent_tasks (
        business_id, (COALESCE(next_attempt_at, scheduled_at, created_at))
    )
    WHERE status IN ('queued', 'waiting');
-- The Tasks screen: newest first, optionally by status or agent.
CREATE INDEX IF NOT EXISTS agent_tasks_business_created_idx
    ON amoeba.agent_tasks (business_id, created_at DESC);

-- ── Cross-tenant discovery, and only that ────────────────────────────────────
--
-- The scheduler runs as amoeba_worker with no business set, and every table it
-- would need to ask "who has work?" is RLS-scoped to `app.business_id` — so a
-- plain query answers "nobody" (the bug the Gmail sweep once shipped with).
-- Rather than open `agent_tasks` or `businesses` to the worker wholesale, these
-- two functions return business ids and nothing else. Each business's tasks are
-- then read, claimed and run with that business set, under amoeba_app, exactly
-- as one of its own requests would be.

CREATE OR REPLACE FUNCTION amoeba.agent_task_due_businesses(
    p_running_stale_before timestamptz,
    p_limit integer
)
RETURNS TABLE (business_id uuid)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
    SELECT t.business_id
    FROM amoeba.agent_tasks AS t
    JOIN amoeba.businesses AS b ON b.id = t.business_id
    WHERE b.archived_at IS NULL
      AND b.status IN ('onboarding', 'active')
      AND (
            (t.status IN ('queued', 'waiting')
             AND COALESCE(t.next_attempt_at, t.scheduled_at, t.created_at) <= now())
         OR (t.status = 'running' AND t.updated_at < p_running_stale_before)
      )
    GROUP BY t.business_id
    ORDER BY min(COALESCE(t.next_attempt_at, t.scheduled_at, t.created_at)), t.business_id
    LIMIT greatest(p_limit, 0)
$$;

CREATE OR REPLACE FUNCTION amoeba.agent_task_sweep_businesses()
RETURNS TABLE (business_id uuid)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
    SELECT b.id
    FROM amoeba.businesses AS b
    WHERE b.archived_at IS NULL
      AND b.status IN ('onboarding', 'active')
    ORDER BY b.id
$$;

REVOKE ALL ON FUNCTION amoeba.agent_task_due_businesses(timestamptz, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION amoeba.agent_task_sweep_businesses() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION amoeba.agent_task_due_businesses(timestamptz, integer) TO amoeba_worker;
GRANT EXECUTE ON FUNCTION amoeba.agent_task_sweep_businesses() TO amoeba_worker;

-- Restated rather than assumed, as 0052 does for the runtime's tables: RLS on,
-- and the grants the queue depends on.
ALTER TABLE amoeba.agent_tasks ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON amoeba.agent_tasks TO amoeba_app, amoeba_worker;
GRANT ALL PRIVILEGES ON amoeba.agent_tasks TO amoeba_migrator;
