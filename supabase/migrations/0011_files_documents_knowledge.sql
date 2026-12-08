SET search_path = amoeba, extensions, public;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_available_extensions WHERE name = 'vector'
    ) THEN
        CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;
    END IF;
END
$$;

CREATE TABLE amoeba.file_objects (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    gcs_bucket text NOT NULL,
    gcs_object_key text NOT NULL,
    object_generation bigint,
    original_filename text,
    content_type text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
    sha256 bytea NOT NULL,
    encryption_key_resource text,
    malware_scan_status text NOT NULL DEFAULT 'pending'
        CHECK (malware_scan_status IN ('pending','clean','infected','failed')),
    uploaded_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    UNIQUE (business_id, id),
    UNIQUE (gcs_bucket, gcs_object_key, object_generation)
);
CREATE UNIQUE INDEX file_objects_business_sha_uidx
    ON amoeba.file_objects (business_id, sha256) WHERE archived_at IS NULL;

CREATE TABLE amoeba.documents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    title text NOT NULL,
    document_type text NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    current_version_id uuid,
    owner_user_id uuid REFERENCES amoeba.user_profiles(id),
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);

CREATE TABLE amoeba.document_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    document_id uuid NOT NULL,
    version_number integer NOT NULL,
    file_object_id uuid NOT NULL,
    extracted_text text,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    UNIQUE (business_id, id),
    UNIQUE (business_id, document_id, version_number),
    FOREIGN KEY (business_id, document_id) REFERENCES amoeba.documents (business_id, id),
    FOREIGN KEY (business_id, file_object_id)
        REFERENCES amoeba.file_objects (business_id, id)
);
ALTER TABLE amoeba.documents
    ADD CONSTRAINT documents_current_version_fk
    FOREIGN KEY (business_id, current_version_id)
    REFERENCES amoeba.document_versions (business_id, id);

CREATE TABLE amoeba.document_links (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    document_id uuid NOT NULL,
    resource_type text NOT NULL,
    resource_id uuid NOT NULL,
    relationship text NOT NULL DEFAULT 'attachment',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, document_id, resource_type, resource_id, relationship),
    FOREIGN KEY (business_id, document_id) REFERENCES amoeba.documents (business_id, id)
);

CREATE TABLE amoeba.document_extractions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    document_version_id uuid NOT NULL,
    extraction_type text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    provider text,
    result jsonb,
    confidence numeric(8,6),
    started_at timestamptz,
    completed_at timestamptz,
    error jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, document_version_id)
        REFERENCES amoeba.document_versions (business_id, id)
);

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_extension WHERE extname = 'vector'
    ) THEN
        EXECUTE $sql$
            CREATE TABLE amoeba.knowledge_chunks (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
                document_version_id uuid,
                resource_type text,
                resource_id uuid,
                chunk_index integer NOT NULL,
                content text NOT NULL,
                token_count integer,
                embedding extensions.vector(1536),
                embedding_model text,
                metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, id),
                FOREIGN KEY (business_id, document_version_id)
                    REFERENCES amoeba.document_versions (business_id, id)
            )
        $sql$;
    ELSE
        EXECUTE $sql$
            CREATE TABLE amoeba.knowledge_chunks (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
                document_version_id uuid,
                resource_type text,
                resource_id uuid,
                chunk_index integer NOT NULL,
                content text NOT NULL,
                token_count integer,
                embedding double precision[],
                embedding_model text,
                metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, id),
                FOREIGN KEY (business_id, document_version_id)
                    REFERENCES amoeba.document_versions (business_id, id)
            )
        $sql$;
    END IF;
END
$$;

CREATE TABLE amoeba.search_records (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    resource_type text NOT NULL,
    resource_id uuid NOT NULL,
    title text,
    body text,
    search_vector tsvector,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    indexed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, resource_type, resource_id)
);

ALTER TABLE amoeba.product_media
    ADD CONSTRAINT product_media_file_object_fk
    FOREIGN KEY (business_id, file_object_id)
    REFERENCES amoeba.file_objects (business_id, id);

