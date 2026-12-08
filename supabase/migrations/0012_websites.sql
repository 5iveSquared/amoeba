SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.websites (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    slug citext NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    primary_domain_id uuid,
    theme_configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    repository_url text,
    default_branch text,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);
CREATE UNIQUE INDEX websites_slug_active_uidx
    ON amoeba.websites (business_id, slug) WHERE archived_at IS NULL;

CREATE TABLE amoeba.website_domains (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    website_id uuid NOT NULL,
    hostname citext NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    is_primary boolean NOT NULL DEFAULT false,
    verification_token_hash bytea,
    verified_at timestamptz,
    tls_status text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (hostname),
    FOREIGN KEY (business_id, website_id) REFERENCES amoeba.websites (business_id, id)
);
ALTER TABLE amoeba.websites
    ADD CONSTRAINT websites_primary_domain_fk
    FOREIGN KEY (business_id, primary_domain_id)
    REFERENCES amoeba.website_domains (business_id, id);

CREATE TABLE amoeba.website_pages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    website_id uuid NOT NULL,
    title text NOT NULL,
    slug citext NOT NULL,
    page_type text NOT NULL DEFAULT 'standard',
    status text NOT NULL DEFAULT 'draft',
    current_draft_version_id uuid,
    published_version_id uuid,
    seo_title text,
    seo_description text,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, website_id) REFERENCES amoeba.websites (business_id, id)
);
CREATE UNIQUE INDEX website_pages_slug_active_uidx
    ON amoeba.website_pages (business_id, website_id, slug)
    WHERE archived_at IS NULL;

CREATE TABLE amoeba.website_page_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    website_page_id uuid NOT NULL,
    version_number integer NOT NULL,
    content jsonb NOT NULL,
    content_hash bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    UNIQUE (business_id, id),
    UNIQUE (business_id, website_page_id, version_number),
    FOREIGN KEY (business_id, website_page_id)
        REFERENCES amoeba.website_pages (business_id, id)
);
ALTER TABLE amoeba.website_pages
    ADD CONSTRAINT website_pages_current_draft_fk
    FOREIGN KEY (business_id, current_draft_version_id)
    REFERENCES amoeba.website_page_versions (business_id, id),
    ADD CONSTRAINT website_pages_published_fk
    FOREIGN KEY (business_id, published_version_id)
    REFERENCES amoeba.website_page_versions (business_id, id);

CREATE TABLE amoeba.website_sections (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    website_page_version_id uuid NOT NULL,
    section_key text NOT NULL,
    section_type text NOT NULL,
    position integer NOT NULL,
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, website_page_version_id, section_key),
    FOREIGN KEY (business_id, website_page_version_id)
        REFERENCES amoeba.website_page_versions (business_id, id)
);

CREATE TABLE amoeba.website_publications (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    website_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    commit_sha text,
    manifest jsonb NOT NULL DEFAULT '{}'::jsonb,
    published_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, website_id) REFERENCES amoeba.websites (business_id, id)
);

CREATE TABLE amoeba.deployments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    website_id uuid NOT NULL,
    publication_id uuid,
    environment text NOT NULL,
    provider text NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    external_deployment_id text,
    commit_sha text,
    deployment_url text,
    started_at timestamptz,
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, website_id) REFERENCES amoeba.websites (business_id, id),
    FOREIGN KEY (business_id, publication_id)
        REFERENCES amoeba.website_publications (business_id, id)
);

CREATE TABLE amoeba.deployment_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    deployment_id uuid NOT NULL,
    event_type text NOT NULL,
    status text,
    message text,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (business_id, deployment_id)
        REFERENCES amoeba.deployments (business_id, id)
);

