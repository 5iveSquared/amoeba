SET search_path = amoeba, extensions, public;

-- Agent runtime (docs/features/agent-runtime.md).
--
-- The agent tables themselves have existed since 0017 and were granted
-- SELECT/INSERT/UPDATE to amoeba_app and amoeba_worker by 0019. What was missing
-- is the thing that makes running agents safe to leave switched on: a spending
-- cap per business.
--
-- Tools are deliberately *not* seeded here. `amoeba.tools` has a nullable
-- business_id, and 0019's tenant policy is `business_id = app.business_id`, so a
-- global row (business_id NULL) is invisible to amoeba_app and amoeba_worker —
-- and a grant pointing at a row the runtime cannot read is a grant that never
-- works. The registry lives in Python (`services/agent_runtime/registry.py`),
-- and `ensure_system_agents` writes one row per tool *per business*, where RLS
-- already lets the business see its own. A tool added in code therefore appears
-- the next time the business opens its agents, with no migration to forget.
--
-- Status vocabularies need no change: `agent_runs.status` and
-- `agent_run_steps.status` are unconstrained text, so `budget_exceeded` and
-- `awaiting_approval` are values the runtime writes, not values the schema has
-- to learn.

-- A business's monthly AI spend ceiling.
--
-- No row means the default of 50.00 applies; a row exists once somebody has
-- chosen a different number. The cap is in the business's accounting sense of
-- money — numeric, never float — and compared against the sum of
-- `agent_runs.cost_amount` since the start of the current calendar month (UTC).
CREATE TABLE amoeba.ai_budgets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    --: US dollars, because that is what model providers bill in. Converting a
    --: provider invoice into the business's base currency would make the cap
    --: move with exchange rates, which nobody setting "$50 a month" means.
    monthly_cap numeric(20,6) NOT NULL DEFAULT 50.00,
    currency text NOT NULL DEFAULT 'USD',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    version integer NOT NULL DEFAULT 1,

    CONSTRAINT ai_budgets_one_per_business UNIQUE (business_id),
    CONSTRAINT ai_budgets_cap_non_negative_ck CHECK (monthly_cap >= 0),
    CONSTRAINT ai_budgets_currency_ck CHECK (currency = 'USD')
);

CREATE TRIGGER ai_budgets_set_updated_at BEFORE UPDATE ON amoeba.ai_budgets
    FOR EACH ROW EXECUTE FUNCTION amoeba.set_updated_at();

DO $$
BEGIN
    EXECUTE 'ALTER TABLE amoeba.ai_budgets ENABLE ROW LEVEL SECURITY';

    EXECUTE 'DROP POLICY IF EXISTS ai_budgets_tenant_policy ON amoeba.ai_budgets';
    EXECUTE
        'CREATE POLICY ai_budgets_tenant_policy ON amoeba.ai_budgets '
        'FOR ALL TO amoeba_app, amoeba_worker '
        'USING (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
        'WITH CHECK (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid)';

    EXECUTE 'DROP POLICY IF EXISTS ai_budgets_migrator_policy ON amoeba.ai_budgets';
    EXECUTE
        'CREATE POLICY ai_budgets_migrator_policy ON amoeba.ai_budgets '
        'FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)';
END
$$;

GRANT SELECT, INSERT, UPDATE ON amoeba.ai_budgets TO amoeba_app, amoeba_worker;
GRANT ALL PRIVILEGES ON amoeba.ai_budgets TO amoeba_migrator;

-- Restated rather than assumed. 0019 granted these on every table that existed
-- then, which includes all of them; saying so here means a later REVOKE sweep
-- cannot silently take the runtime down without this file disagreeing.
GRANT SELECT, INSERT, UPDATE ON
    amoeba.agents,
    amoeba.agent_versions,
    amoeba.agent_runs,
    amoeba.agent_run_steps,
    amoeba.agent_tool_grants,
    amoeba.tools,
    amoeba.approval_requests,
    amoeba.approval_steps
TO amoeba_app, amoeba_worker;

-- The spend query and the run history both read "this business's runs, newest
-- first"; the budget check runs before every model call.
CREATE INDEX IF NOT EXISTS agent_runs_business_created_idx
    ON amoeba.agent_runs (business_id, created_at DESC);
CREATE INDEX IF NOT EXISTS agent_runs_agent_created_idx
    ON amoeba.agent_runs (business_id, agent_id, created_at DESC);
