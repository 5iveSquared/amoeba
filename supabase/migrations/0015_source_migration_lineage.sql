SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.source_systems (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    system_key text NOT NULL UNIQUE,
    system_type text NOT NULL,
    name text NOT NULL,
    source_version text,
    status text NOT NULL DEFAULT 'active',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE amoeba.source_archives (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_system_id uuid NOT NULL REFERENCES amoeba.source_systems(id),
    archive_type text NOT NULL
        CHECK (archive_type IN ('database_dump','filestore','manifest','reconciliation_report')),
    gcs_bucket text NOT NULL,
    gcs_object_key text NOT NULL,
    content_type text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
    sha256 bytea NOT NULL,
    kms_key_resource text,
    captured_at timestamptz NOT NULL,
    retention_locked_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (gcs_bucket, gcs_object_key)
);

CREATE TABLE amoeba.migration_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_system_id uuid NOT NULL REFERENCES amoeba.source_systems(id),
    status text NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned','running','validating','succeeded','failed','rolled_back')),
    mapping_version text NOT NULL,
    started_at timestamptz,
    finished_at timestamptz,
    started_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    summary jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE amoeba.migration_run_archives (
    migration_run_id uuid NOT NULL REFERENCES amoeba.migration_runs(id),
    source_archive_id uuid NOT NULL REFERENCES amoeba.source_archives(id),
    archive_role text NOT NULL
        CHECK (archive_role IN ('input','manifest','validation_output','final_report')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (migration_run_id, source_archive_id, archive_role)
);

CREATE TABLE amoeba.migration_record_mappings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    migration_run_id uuid NOT NULL REFERENCES amoeba.migration_runs(id),
    source_system_id uuid NOT NULL REFERENCES amoeba.source_systems(id),
    source_company_id text,
    source_table text NOT NULL,
    source_record_id text NOT NULL,
    target_business_id uuid REFERENCES amoeba.businesses(id),
    target_resource_type text,
    target_resource_id uuid,
    source_row_hash bytea NOT NULL,
    migration_status text NOT NULL
        CHECK (migration_status IN ('mapped','imported','skipped','quarantined','failed')),
    reason_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX migration_record_mappings_identity_uidx
    ON amoeba.migration_record_mappings (
        source_system_id,
        source_table,
        source_record_id,
        coalesce(target_business_id, '00000000-0000-0000-0000-000000000000'::uuid),
        coalesce(target_resource_type, '')
    );

CREATE TABLE amoeba.migration_table_dispositions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    migration_run_id uuid NOT NULL REFERENCES amoeba.migration_runs(id),
    source_table text NOT NULL,
    source_row_count bigint NOT NULL,
    disposition text NOT NULL
        CHECK (disposition IN ('native_import','archive_only','excluded_empty','excluded_sensitive','quarantined')),
    target_resource_types text[] NOT NULL DEFAULT '{}',
    reason text NOT NULL,
    reviewed_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    reviewed_at timestamptz,
    UNIQUE (migration_run_id, source_table)
);

CREATE TABLE amoeba.migration_file_mappings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    migration_run_id uuid NOT NULL REFERENCES amoeba.migration_runs(id),
    source_system_id uuid NOT NULL REFERENCES amoeba.source_systems(id),
    source_attachment_id text NOT NULL,
    source_store_name text NOT NULL,
    source_checksum bytea NOT NULL,
    target_business_id uuid REFERENCES amoeba.businesses(id),
    target_file_object_id uuid,
    migration_status text NOT NULL,
    reason_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (target_business_id, target_file_object_id)
        REFERENCES amoeba.file_objects (business_id, id)
);
CREATE UNIQUE INDEX migration_file_mappings_identity_uidx
    ON amoeba.migration_file_mappings (
        source_system_id,
        source_attachment_id,
        coalesce(target_business_id, '00000000-0000-0000-0000-000000000000'::uuid)
    );

CREATE TABLE amoeba.migration_reconciliation_results (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    migration_run_id uuid NOT NULL REFERENCES amoeba.migration_runs(id),
    business_id uuid REFERENCES amoeba.businesses(id),
    check_key text NOT NULL,
    check_category text NOT NULL,
    severity text NOT NULL,
    status text NOT NULL CHECK (status IN ('passed','failed','warning')),
    expected_value jsonb,
    actual_value jsonb,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    checked_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (migration_run_id, business_id, check_key)
);
