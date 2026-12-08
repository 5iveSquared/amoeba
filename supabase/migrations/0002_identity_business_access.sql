SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.user_profiles (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    auth_user_id uuid UNIQUE,
    display_name text NOT NULL,
    primary_email citext,
    status text NOT NULL DEFAULT 'invited'
        CHECK (status IN ('invited', 'active', 'suspended', 'deactivated')),
    admitted_at timestamptz,
    terms_accepted_at timestamptz,
    last_seen_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    version integer NOT NULL DEFAULT 1
);

CREATE TABLE amoeba.businesses (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    legal_name text NOT NULL,
    display_name text NOT NULL,
    slug citext NOT NULL,
    business_type text,
    country_code char(2) NOT NULL DEFAULT 'US',
    timezone text NOT NULL DEFAULT 'America/New_York',
    base_currency char(3) NOT NULL DEFAULT 'USD',
    fiscal_year_start_month smallint NOT NULL DEFAULT 1
        CHECK (fiscal_year_start_month BETWEEN 1 AND 12),
    status text NOT NULL DEFAULT 'onboarding'
        CHECK (status IN ('onboarding', 'active', 'suspended', 'archived')),
    agent_autonomy_enabled boolean NOT NULL DEFAULT false,
    onboarding_completed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (id)
);
CREATE UNIQUE INDEX businesses_slug_active_uidx
    ON amoeba.businesses (slug) WHERE archived_at IS NULL;

CREATE TABLE amoeba.business_modules (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    module_key text NOT NULL,
    status text NOT NULL DEFAULT 'disabled'
        CHECK (status IN ('disabled', 'trial', 'enabled', 'suspended')),
    enabled_at timestamptz,
    disabled_at timestamptz,
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);
CREATE UNIQUE INDEX business_modules_active_uidx
    ON amoeba.business_modules (business_id, module_key)
    WHERE archived_at IS NULL;

CREATE TABLE amoeba.business_memberships (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    user_id uuid NOT NULL REFERENCES amoeba.user_profiles(id),
    status text NOT NULL DEFAULT 'invited'
        CHECK (status IN ('invited', 'active', 'suspended', 'removed')),
    joined_at timestamptz,
    removed_at timestamptz,
    invited_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);
CREATE UNIQUE INDEX business_memberships_current_uidx
    ON amoeba.business_memberships (business_id, user_id)
    WHERE status <> 'removed' AND archived_at IS NULL;

CREATE TABLE amoeba.business_roles (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    role_key text NOT NULL,
    name text NOT NULL,
    description text,
    is_system boolean NOT NULL DEFAULT false,
    risk_ceiling text NOT NULL DEFAULT 'low'
        CHECK (risk_ceiling IN ('low', 'medium', 'high')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);
CREATE UNIQUE INDEX business_roles_active_uidx
    ON amoeba.business_roles (business_id, role_key) WHERE archived_at IS NULL;

CREATE TABLE amoeba.permissions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    permission_key text NOT NULL UNIQUE,
    module_key text NOT NULL,
    description text,
    risk_level text NOT NULL
        CHECK (risk_level IN ('low', 'medium', 'high', 'prohibited')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE amoeba.role_permissions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    role_id uuid NOT NULL,
    permission_id uuid NOT NULL REFERENCES amoeba.permissions(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, role_id, permission_id),
    FOREIGN KEY (business_id, role_id)
        REFERENCES amoeba.business_roles (business_id, id)
);

CREATE TABLE amoeba.membership_roles (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    membership_id uuid NOT NULL,
    role_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, membership_id, role_id),
    FOREIGN KEY (business_id, membership_id)
        REFERENCES amoeba.business_memberships (business_id, id),
    FOREIGN KEY (business_id, role_id)
        REFERENCES amoeba.business_roles (business_id, id)
);

CREATE TABLE amoeba.business_invitations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    email citext NOT NULL,
    token_hash bytea NOT NULL,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'accepted', 'revoked', 'expired')),
    expires_at timestamptz NOT NULL,
    accepted_at timestamptz,
    invited_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.business_security_settings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL UNIQUE REFERENCES amoeba.businesses(id),
    require_mfa boolean NOT NULL DEFAULT false,
    session_timeout_minutes integer NOT NULL DEFAULT 480,
    default_agent_mode text NOT NULL DEFAULT 'approval_required'
        CHECK (default_agent_mode IN ('approval_required', 'policy_controlled')),
    allowed_email_domains citext[],
    ip_allowlist cidr[],
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    version integer NOT NULL DEFAULT 1
);

CREATE TABLE amoeba.business_settings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    namespace text NOT NULL,
    settings jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);
CREATE UNIQUE INDEX business_settings_active_uidx
    ON amoeba.business_settings (business_id, namespace)
    WHERE archived_at IS NULL;

CREATE TABLE amoeba.business_subscriptions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    provider text NOT NULL,
    provider_customer_id text,
    provider_subscription_id text,
    plan_key text NOT NULL,
    status text NOT NULL,
    current_period_start timestamptz,
    current_period_end timestamptz,
    cancel_at_period_end boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.usage_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    metric_key text NOT NULL,
    quantity numeric(20,6) NOT NULL,
    occurred_at timestamptz NOT NULL,
    source_type text NOT NULL,
    source_id uuid,
    idempotency_key text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, metric_key, idempotency_key)
);

CREATE TABLE amoeba.business_sequences (
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    sequence_key text NOT NULL,
    prefix text NOT NULL DEFAULT '',
    next_value bigint NOT NULL DEFAULT 1,
    padding smallint NOT NULL DEFAULT 1,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (business_id, sequence_key)
);

