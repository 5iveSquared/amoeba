SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.projects (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    project_number text,
    customer_id uuid,
    status text NOT NULL DEFAULT 'active',
    starts_on date,
    ends_on date,
    budget_amount numeric(20,6),
    currency char(3),
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, customer_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.project_tasks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    project_id uuid NOT NULL,
    parent_task_id uuid,
    title text NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'open',
    priority integer NOT NULL DEFAULT 0,
    assigned_user_id uuid REFERENCES amoeba.user_profiles(id),
    planned_hours numeric(20,6),
    due_at timestamptz,
    completed_at timestamptz,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, project_id) REFERENCES amoeba.projects (business_id, id),
    FOREIGN KEY (business_id, parent_task_id)
        REFERENCES amoeba.project_tasks (business_id, id)
);

CREATE TABLE amoeba.task_dependencies (
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    task_id uuid NOT NULL,
    depends_on_task_id uuid NOT NULL,
    dependency_type text NOT NULL DEFAULT 'finish_to_start',
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (business_id, task_id, depends_on_task_id),
    FOREIGN KEY (business_id, task_id)
        REFERENCES amoeba.project_tasks (business_id, id),
    FOREIGN KEY (business_id, depends_on_task_id)
        REFERENCES amoeba.project_tasks (business_id, id),
    CHECK (task_id <> depends_on_task_id)
);

CREATE TABLE amoeba.time_entries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    project_id uuid,
    task_id uuid,
    user_id uuid REFERENCES amoeba.user_profiles(id),
    party_id uuid,
    entry_date date NOT NULL,
    hours numeric(20,6) NOT NULL CHECK (hours >= 0),
    description text,
    billable boolean NOT NULL DEFAULT false,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, project_id) REFERENCES amoeba.projects (business_id, id),
    FOREIGN KEY (business_id, task_id)
        REFERENCES amoeba.project_tasks (business_id, id),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.knowledge_articles (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    parent_article_id uuid,
    title text NOT NULL,
    slug citext,
    body text,
    status text NOT NULL DEFAULT 'draft',
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, parent_article_id)
        REFERENCES amoeba.knowledge_articles (business_id, id)
);

CREATE TABLE amoeba.resource_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    resource_type text,
    resource_id uuid,
    parent_message_id uuid,
    message_type text NOT NULL,
    subject text,
    body_text text,
    body_html_sanitized text,
    author_user_id uuid REFERENCES amoeba.user_profiles(id),
    author_party_id uuid,
    sent_at timestamptz,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, parent_message_id)
        REFERENCES amoeba.resource_messages (business_id, id),
    FOREIGN KEY (business_id, author_party_id)
        REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.resource_message_files (
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    resource_message_id uuid NOT NULL,
    file_object_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (business_id, resource_message_id, file_object_id),
    FOREIGN KEY (business_id, resource_message_id)
        REFERENCES amoeba.resource_messages (business_id, id),
    FOREIGN KEY (business_id, file_object_id)
        REFERENCES amoeba.file_objects (business_id, id)
);

CREATE TABLE amoeba.marketing_lists (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    description text,
    active boolean NOT NULL DEFAULT true,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.marketing_contacts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    party_id uuid,
    email citext,
    display_name text,
    status text NOT NULL DEFAULT 'active',
    global_opt_out boolean NOT NULL DEFAULT false,
    opt_out_at timestamptz,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.marketing_subscriptions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    marketing_list_id uuid NOT NULL,
    marketing_contact_id uuid NOT NULL,
    status text NOT NULL CHECK (status IN ('subscribed','unsubscribed','suppressed')),
    subscribed_at timestamptz,
    unsubscribed_at timestamptz,
    source text,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, marketing_list_id, marketing_contact_id),
    FOREIGN KEY (business_id, marketing_list_id)
        REFERENCES amoeba.marketing_lists (business_id, id),
    FOREIGN KEY (business_id, marketing_contact_id)
        REFERENCES amoeba.marketing_contacts (business_id, id)
);

CREATE TABLE amoeba.marketing_campaigns (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    marketing_list_id uuid,
    status text NOT NULL DEFAULT 'archived',
    subject text,
    content_html_sanitized text,
    scheduled_at timestamptz,
    sent_at timestamptz,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, marketing_list_id)
        REFERENCES amoeba.marketing_lists (business_id, id)
);

CREATE TABLE amoeba.marketing_deliveries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    marketing_campaign_id uuid NOT NULL,
    marketing_contact_id uuid NOT NULL,
    status text NOT NULL,
    sent_at timestamptz,
    delivered_at timestamptz,
    opened_at timestamptz,
    clicked_at timestamptz,
    bounced_at timestamptz,
    error text,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, marketing_campaign_id)
        REFERENCES amoeba.marketing_campaigns (business_id, id),
    FOREIGN KEY (business_id, marketing_contact_id)
        REFERENCES amoeba.marketing_contacts (business_id, id)
);

CREATE TABLE amoeba.signature_templates (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    document_id uuid,
    field_configuration jsonb NOT NULL DEFAULT '[]'::jsonb,
    active boolean NOT NULL DEFAULT true,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, document_id) REFERENCES amoeba.documents (business_id, id)
);

CREATE TABLE amoeba.signature_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    signature_template_id uuid,
    subject text,
    status text NOT NULL DEFAULT 'draft',
    sent_at timestamptz,
    completed_at timestamptz,
    expires_at timestamptz,
    completed_document_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, signature_template_id)
        REFERENCES amoeba.signature_templates (business_id, id),
    FOREIGN KEY (business_id, completed_document_id)
        REFERENCES amoeba.documents (business_id, id)
);

CREATE TABLE amoeba.signature_request_parties (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    signature_request_id uuid NOT NULL,
    party_id uuid,
    email citext,
    role_name text,
    signing_order integer,
    status text NOT NULL DEFAULT 'pending',
    signed_at timestamptz,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, signature_request_id)
        REFERENCES amoeba.signature_requests (business_id, id),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.signature_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    signature_request_id uuid NOT NULL,
    request_party_id uuid,
    event_type text NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    ip_address inet,
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
    event_hash bytea NOT NULL,
    FOREIGN KEY (business_id, signature_request_id)
        REFERENCES amoeba.signature_requests (business_id, id),
    FOREIGN KEY (business_id, request_party_id)
        REFERENCES amoeba.signature_request_parties (business_id, id)
);

CREATE TABLE amoeba.web_visitors (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    website_id uuid NOT NULL,
    pseudonymous_key bytea NOT NULL,
    first_seen_at timestamptz,
    last_seen_at timestamptz,
    source_visitor_id text,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, website_id, pseudonymous_key),
    FOREIGN KEY (business_id, website_id) REFERENCES amoeba.websites (business_id, id)
);

CREATE TABLE amoeba.web_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    website_id uuid NOT NULL,
    web_visitor_id uuid,
    event_type text NOT NULL,
    path text,
    occurred_at timestamptz NOT NULL,
    properties jsonb NOT NULL DEFAULT '{}'::jsonb,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, website_id) REFERENCES amoeba.websites (business_id, id),
    FOREIGN KEY (business_id, web_visitor_id)
        REFERENCES amoeba.web_visitors (business_id, id)
);

