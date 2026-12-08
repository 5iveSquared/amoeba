SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.automations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    automation_key text NOT NULL,
    name text NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'draft',
    active_version_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, automation_key)
);

CREATE TABLE amoeba.automation_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    automation_id uuid NOT NULL,
    version_number integer NOT NULL,
    trigger_definition jsonb NOT NULL,
    workflow_definition jsonb NOT NULL,
    content_hash bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    UNIQUE (business_id, id),
    UNIQUE (business_id, automation_id, version_number),
    FOREIGN KEY (business_id, automation_id)
        REFERENCES amoeba.automations (business_id, id)
);
ALTER TABLE amoeba.automations
    ADD CONSTRAINT automations_active_version_fk
    FOREIGN KEY (business_id, active_version_id)
    REFERENCES amoeba.automation_versions (business_id, id);

CREATE TABLE amoeba.automation_schedules (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    automation_id uuid NOT NULL,
    schedule_type text NOT NULL,
    cron_expression text,
    timezone text NOT NULL DEFAULT 'UTC',
    next_run_at timestamptz,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, automation_id)
        REFERENCES amoeba.automations (business_id, id)
);

CREATE TABLE amoeba.automation_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    automation_id uuid NOT NULL,
    automation_version_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    trigger_type text NOT NULL,
    trigger_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    started_at timestamptz,
    completed_at timestamptz,
    error jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, automation_id)
        REFERENCES amoeba.automations (business_id, id),
    FOREIGN KEY (business_id, automation_version_id)
        REFERENCES amoeba.automation_versions (business_id, id)
);

CREATE TABLE amoeba.automation_run_steps (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    automation_run_id uuid NOT NULL,
    step_number integer NOT NULL,
    step_type text NOT NULL,
    status text NOT NULL,
    input jsonb,
    output jsonb,
    started_at timestamptz,
    completed_at timestamptz,
    error jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, automation_run_id, step_number),
    FOREIGN KEY (business_id, automation_run_id)
        REFERENCES amoeba.automation_runs (business_id, id)
);

CREATE TABLE amoeba.notifications (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    recipient_user_id uuid REFERENCES amoeba.user_profiles(id),
    notification_type text NOT NULL,
    title text NOT NULL,
    body text,
    resource_type text,
    resource_id uuid,
    read_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.notification_deliveries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    notification_id uuid NOT NULL,
    channel text NOT NULL,
    destination text,
    status text NOT NULL DEFAULT 'queued',
    provider_message_id text,
    attempted_at timestamptz,
    delivered_at timestamptz,
    error jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, notification_id)
        REFERENCES amoeba.notifications (business_id, id)
);

