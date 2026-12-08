SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.encrypted_values (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    purpose text NOT NULL,
    ciphertext bytea NOT NULL,
    encrypted_data_key bytea NOT NULL,
    kms_key_resource text NOT NULL,
    algorithm text NOT NULL DEFAULT 'AES-256-GCM',
    nonce bytea NOT NULL,
    auth_tag bytea NOT NULL,
    key_version text,
    created_at timestamptz NOT NULL DEFAULT now(),
    rotated_at timestamptz,
    archived_at timestamptz,
    UNIQUE (business_id, id)
);

