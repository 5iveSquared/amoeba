SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.tax_review_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    resource_type text NOT NULL,
    resource_id uuid,
    issue_type text NOT NULL,
    severity text NOT NULL,
    status text NOT NULL DEFAULT 'open',
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    resolved_at timestamptz,
    resolved_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE amoeba.tax_documents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    document_id uuid NOT NULL,
    tax_year integer NOT NULL,
    document_type text NOT NULL,
    status text NOT NULL DEFAULT 'received',
    extracted_values jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, document_id) REFERENCES amoeba.documents (business_id, id)
);

CREATE TABLE amoeba.tax_packages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    tax_year integer NOT NULL,
    package_type text NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    export_file_object_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, export_file_object_id)
        REFERENCES amoeba.file_objects (business_id, id)
);

CREATE TABLE amoeba.tax_package_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    tax_package_id uuid NOT NULL,
    resource_type text NOT NULL,
    resource_id uuid,
    item_key text NOT NULL,
    value jsonb NOT NULL,
    review_status text NOT NULL DEFAULT 'pending',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, tax_package_id)
        REFERENCES amoeba.tax_packages (business_id, id)
);

CREATE TABLE amoeba.report_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    report_type text NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    parameters jsonb NOT NULL DEFAULT '{}'::jsonb,
    artifact_file_object_id uuid,
    started_at timestamptz,
    completed_at timestamptz,
    error jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, artifact_file_object_id)
        REFERENCES amoeba.file_objects (business_id, id)
);

