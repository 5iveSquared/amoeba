SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.approval_policies (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    policy_key text NOT NULL,
    name text NOT NULL,
    resource_type text NOT NULL,
    action_key text NOT NULL,
    minimum_risk text NOT NULL CHECK (minimum_risk IN ('low','medium','high')),
    conditions jsonb NOT NULL DEFAULT '{}'::jsonb,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.approval_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    policy_id uuid,
    resource_type text NOT NULL,
    resource_id uuid,
    action_key text NOT NULL,
    risk_level text NOT NULL CHECK (risk_level IN ('low','medium','high')),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','approved','rejected','cancelled','expired')),
    requested_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    requested_by_agent_id uuid,
    request_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    expires_at timestamptz,
    resolved_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, policy_id)
        REFERENCES amoeba.approval_policies (business_id, id)
);

CREATE TABLE amoeba.approval_steps (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    approval_request_id uuid NOT NULL,
    step_number integer NOT NULL,
    required_role_key text,
    required_approvals integer NOT NULL DEFAULT 1,
    status text NOT NULL DEFAULT 'pending',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, approval_request_id, step_number),
    FOREIGN KEY (business_id, approval_request_id)
        REFERENCES amoeba.approval_requests (business_id, id)
);

CREATE TABLE amoeba.approval_decisions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    approval_request_id uuid NOT NULL,
    approval_step_id uuid,
    decided_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    decision text NOT NULL CHECK (decision IN ('approved','rejected')),
    reason text,
    decided_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (business_id, approval_request_id)
        REFERENCES amoeba.approval_requests (business_id, id),
    FOREIGN KEY (business_id, approval_step_id)
        REFERENCES amoeba.approval_steps (business_id, id)
);

CREATE TABLE amoeba.audit_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid REFERENCES amoeba.businesses(id),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    actor_type text NOT NULL,
    actor_user_id uuid REFERENCES amoeba.user_profiles(id),
    actor_agent_id uuid,
    action_key text NOT NULL,
    resource_type text,
    resource_id uuid,
    risk_level text NOT NULL DEFAULT 'low',
    request_id text,
    ip_address inet,
    user_agent text,
    before_state jsonb,
    after_state jsonb,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    previous_hash bytea,
    event_hash bytea NOT NULL
);

CREATE TABLE amoeba.security_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid REFERENCES amoeba.businesses(id),
    user_id uuid REFERENCES amoeba.user_profiles(id),
    event_type text NOT NULL,
    severity text NOT NULL CHECK (severity IN ('info','low','medium','high','critical')),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    ip_address inet,
    details jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE amoeba.retention_policies (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    resource_type text NOT NULL,
    retention_days integer NOT NULL CHECK (retention_days >= 0),
    legal_hold boolean NOT NULL DEFAULT false,
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, resource_type)
);

CREATE TABLE amoeba.erasure_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    subject_type text NOT NULL,
    subject_id uuid,
    status text NOT NULL DEFAULT 'requested'
        CHECK (status IN ('requested','reviewing','approved','processing','completed','rejected')),
    requested_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    approved_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    scope jsonb NOT NULL DEFAULT '{}'::jsonb,
    requested_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb
);
