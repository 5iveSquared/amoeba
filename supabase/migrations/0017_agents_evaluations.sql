SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.agents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    agent_key text NOT NULL,
    name text NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'draft',
    risk_ceiling text NOT NULL DEFAULT 'low'
        CHECK (risk_ceiling IN ('low','medium','high')),
    active_version_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, agent_key)
);

CREATE TABLE amoeba.agent_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    agent_id uuid NOT NULL,
    version_number integer NOT NULL,
    model_provider text NOT NULL,
    model_name text NOT NULL,
    system_prompt text NOT NULL,
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    content_hash bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    UNIQUE (business_id, id),
    UNIQUE (business_id, agent_id, version_number),
    FOREIGN KEY (business_id, agent_id) REFERENCES amoeba.agents (business_id, id)
);
ALTER TABLE amoeba.agents
    ADD CONSTRAINT agents_active_version_fk
    FOREIGN KEY (business_id, active_version_id)
    REFERENCES amoeba.agent_versions (business_id, id);

CREATE TABLE amoeba.tools (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid REFERENCES amoeba.businesses(id),
    tool_key text NOT NULL,
    name text NOT NULL,
    description text,
    tool_type text NOT NULL,
    input_schema jsonb NOT NULL,
    output_schema jsonb,
    risk_level text NOT NULL CHECK (risk_level IN ('low','medium','high','prohibited')),
    implementation_ref text,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX tools_scope_key_uidx
    ON amoeba.tools (coalesce(business_id, '00000000-0000-0000-0000-000000000000'::uuid), tool_key);

CREATE TABLE amoeba.agent_tool_grants (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    agent_id uuid NOT NULL,
    tool_id uuid NOT NULL REFERENCES amoeba.tools(id),
    max_risk_level text NOT NULL,
    conditions jsonb NOT NULL DEFAULT '{}'::jsonb,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, agent_id, tool_id),
    FOREIGN KEY (business_id, agent_id) REFERENCES amoeba.agents (business_id, id)
);

CREATE TABLE amoeba.agent_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    agent_id uuid NOT NULL,
    agent_version_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    trigger_type text NOT NULL,
    trigger_resource_type text,
    trigger_resource_id uuid,
    input jsonb NOT NULL DEFAULT '{}'::jsonb,
    output jsonb,
    started_at timestamptz,
    completed_at timestamptz,
    error jsonb,
    token_usage jsonb NOT NULL DEFAULT '{}'::jsonb,
    cost_amount numeric(20,6),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, agent_id) REFERENCES amoeba.agents (business_id, id),
    FOREIGN KEY (business_id, agent_version_id)
        REFERENCES amoeba.agent_versions (business_id, id)
);

CREATE TABLE amoeba.agent_run_steps (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    agent_run_id uuid NOT NULL,
    step_number integer NOT NULL,
    step_type text NOT NULL,
    status text NOT NULL,
    tool_id uuid REFERENCES amoeba.tools(id),
    input jsonb,
    output jsonb,
    started_at timestamptz,
    completed_at timestamptz,
    error jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, agent_run_id, step_number),
    FOREIGN KEY (business_id, agent_run_id)
        REFERENCES amoeba.agent_runs (business_id, id)
);

CREATE TABLE amoeba.agent_tasks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    agent_id uuid NOT NULL,
    title text NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'queued',
    priority integer NOT NULL DEFAULT 100,
    scheduled_at timestamptz,
    agent_run_id uuid,
    approval_request_id uuid,
    result jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, agent_id) REFERENCES amoeba.agents (business_id, id),
    FOREIGN KEY (business_id, agent_run_id)
        REFERENCES amoeba.agent_runs (business_id, id),
    FOREIGN KEY (business_id, approval_request_id)
        REFERENCES amoeba.approval_requests (business_id, id)
);

CREATE TABLE amoeba.agent_memories (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    agent_id uuid NOT NULL,
    memory_type text NOT NULL,
    memory_key text NOT NULL,
    content jsonb NOT NULL,
    sensitivity text NOT NULL DEFAULT 'internal',
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, agent_id, memory_key),
    FOREIGN KEY (business_id, agent_id) REFERENCES amoeba.agents (business_id, id)
);

CREATE TABLE amoeba.evaluation_suites (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    description text,
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.evaluation_cases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    evaluation_suite_id uuid NOT NULL,
    name text NOT NULL,
    input jsonb NOT NULL,
    expected_behavior jsonb NOT NULL,
    scoring_configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, evaluation_suite_id)
        REFERENCES amoeba.evaluation_suites (business_id, id)
);

CREATE TABLE amoeba.evaluation_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    evaluation_suite_id uuid NOT NULL,
    agent_version_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    started_at timestamptz,
    completed_at timestamptz,
    summary jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, evaluation_suite_id)
        REFERENCES amoeba.evaluation_suites (business_id, id),
    FOREIGN KEY (business_id, agent_version_id)
        REFERENCES amoeba.agent_versions (business_id, id)
);

CREATE TABLE amoeba.evaluation_results (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    evaluation_run_id uuid NOT NULL,
    evaluation_case_id uuid NOT NULL,
    agent_run_id uuid,
    status text NOT NULL,
    score numeric(12,8),
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, evaluation_run_id, evaluation_case_id),
    FOREIGN KEY (business_id, evaluation_run_id)
        REFERENCES amoeba.evaluation_runs (business_id, id),
    FOREIGN KEY (business_id, evaluation_case_id)
        REFERENCES amoeba.evaluation_cases (business_id, id),
    FOREIGN KEY (business_id, agent_run_id)
        REFERENCES amoeba.agent_runs (business_id, id)
);

ALTER TABLE amoeba.approval_requests
    ADD CONSTRAINT approval_requests_agent_fk
    FOREIGN KEY (business_id, requested_by_agent_id)
    REFERENCES amoeba.agents (business_id, id);
ALTER TABLE amoeba.audit_events
    ADD CONSTRAINT audit_events_agent_fk
    FOREIGN KEY (business_id, actor_agent_id)
    REFERENCES amoeba.agents (business_id, id);

