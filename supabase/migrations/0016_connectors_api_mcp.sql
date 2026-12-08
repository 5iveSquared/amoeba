SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.connector_definitions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    connector_key text NOT NULL UNIQUE,
    name text NOT NULL,
    category text NOT NULL,
    auth_type text NOT NULL,
    configuration_schema jsonb NOT NULL DEFAULT '{}'::jsonb,
    capabilities jsonb NOT NULL DEFAULT '[]'::jsonb,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE amoeba.connector_instances (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    connector_definition_id uuid NOT NULL REFERENCES amoeba.connector_definitions(id),
    name text NOT NULL,
    status text NOT NULL DEFAULT 'disconnected',
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    last_connected_at timestamptz,
    last_error jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.connector_credentials (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    connector_instance_id uuid NOT NULL,
    credential_key text NOT NULL,
    encrypted_value_id uuid NOT NULL,
    expires_at timestamptz,
    rotated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, connector_instance_id, credential_key),
    FOREIGN KEY (business_id, connector_instance_id)
        REFERENCES amoeba.connector_instances (business_id, id),
    FOREIGN KEY (business_id, encrypted_value_id)
        REFERENCES amoeba.encrypted_values (business_id, id)
);

CREATE TABLE amoeba.connector_sync_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    connector_instance_id uuid NOT NULL,
    sync_type text NOT NULL,
    direction text NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    cursor_before jsonb,
    cursor_after jsonb,
    records_read bigint NOT NULL DEFAULT 0,
    records_written bigint NOT NULL DEFAULT 0,
    records_failed bigint NOT NULL DEFAULT 0,
    started_at timestamptz,
    completed_at timestamptz,
    error jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, connector_instance_id)
        REFERENCES amoeba.connector_instances (business_id, id)
);

CREATE TABLE amoeba.external_object_mappings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    connector_instance_id uuid NOT NULL,
    external_object_type text NOT NULL,
    external_object_id text NOT NULL,
    target_resource_type text NOT NULL,
    target_resource_id uuid NOT NULL,
    external_updated_at timestamptz,
    content_hash bytea,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, connector_instance_id, external_object_type, external_object_id),
    FOREIGN KEY (business_id, connector_instance_id)
        REFERENCES amoeba.connector_instances (business_id, id)
);

CREATE TABLE amoeba.mcp_servers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    transport text NOT NULL,
    endpoint text NOT NULL,
    status text NOT NULL DEFAULT 'disabled',
    encrypted_auth_value_id uuid,
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, encrypted_auth_value_id)
        REFERENCES amoeba.encrypted_values (business_id, id)
);

CREATE TABLE amoeba.mcp_tools (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    mcp_server_id uuid NOT NULL,
    tool_key text NOT NULL,
    name text NOT NULL,
    description text,
    input_schema jsonb NOT NULL,
    risk_level text NOT NULL CHECK (risk_level IN ('low','medium','high','prohibited')),
    enabled boolean NOT NULL DEFAULT false,
    discovered_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, mcp_server_id, tool_key),
    FOREIGN KEY (business_id, mcp_server_id)
        REFERENCES amoeba.mcp_servers (business_id, id)
);

CREATE TABLE amoeba.api_clients (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    status text NOT NULL DEFAULT 'active',
    scopes text[] NOT NULL DEFAULT '{}',
    rate_limit_per_minute integer,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.api_keys (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    api_client_id uuid NOT NULL,
    key_prefix text NOT NULL,
    secret_hash bytea NOT NULL,
    status text NOT NULL DEFAULT 'active',
    expires_at timestamptz,
    last_used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, api_client_id)
        REFERENCES amoeba.api_clients (business_id, id)
);

CREATE TABLE amoeba.webhook_endpoints (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    url text NOT NULL,
    event_types text[] NOT NULL,
    encrypted_signing_secret_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'active',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, encrypted_signing_secret_id)
        REFERENCES amoeba.encrypted_values (business_id, id)
);

CREATE TABLE amoeba.webhook_deliveries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    webhook_endpoint_id uuid NOT NULL,
    outbox_event_id uuid,
    status text NOT NULL DEFAULT 'queued',
    attempt_count integer NOT NULL DEFAULT 0,
    request_body jsonb NOT NULL,
    response_status integer,
    response_body text,
    next_attempt_at timestamptz,
    delivered_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, webhook_endpoint_id)
        REFERENCES amoeba.webhook_endpoints (business_id, id)
);

CREATE TABLE amoeba.api_request_logs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid REFERENCES amoeba.businesses(id),
    api_client_id uuid,
    request_id text NOT NULL,
    method text NOT NULL,
    path text NOT NULL,
    response_status integer NOT NULL,
    duration_ms integer NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    FOREIGN KEY (business_id, api_client_id)
        REFERENCES amoeba.api_clients (business_id, id)
);

ALTER TABLE amoeba.bank_accounts
    ADD CONSTRAINT bank_accounts_connector_instance_fk
    FOREIGN KEY (business_id, connector_instance_id)
    REFERENCES amoeba.connector_instances (business_id, id);

