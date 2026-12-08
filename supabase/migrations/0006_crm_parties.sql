SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.parties (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    party_type text NOT NULL CHECK (party_type IN ('person','organization')),
    display_name text NOT NULL,
    legal_name text,
    tax_identifier_encrypted_value_id uuid,
    status text NOT NULL DEFAULT 'active',
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, tax_identifier_encrypted_value_id)
        REFERENCES amoeba.encrypted_values (business_id, id)
);

CREATE TABLE amoeba.party_roles (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    party_id uuid NOT NULL,
    role_key text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, party_id, role_key),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.party_contacts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    party_id uuid NOT NULL,
    contact_type text NOT NULL CHECK (contact_type IN ('email','phone','mobile','website','other')),
    label text,
    value text NOT NULL,
    normalized_value text,
    is_primary boolean NOT NULL DEFAULT false,
    consent_status text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.addresses (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    party_id uuid,
    address_type text,
    line1 text,
    line2 text,
    city text,
    region text,
    postal_code text,
    country_code char(2),
    is_primary boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.tags (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    tag_key text NOT NULL,
    name text NOT NULL,
    color text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, tag_key)
);

CREATE TABLE amoeba.tag_assignments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    tag_id uuid NOT NULL,
    resource_type text NOT NULL,
    resource_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, tag_id, resource_type, resource_id),
    FOREIGN KEY (business_id, tag_id) REFERENCES amoeba.tags (business_id, id)
);

CREATE TABLE amoeba.opportunities (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    party_id uuid,
    title text NOT NULL,
    stage text NOT NULL,
    expected_value numeric(20,6),
    currency char(3),
    probability numeric(5,2),
    expected_close_date date,
    owner_user_id uuid REFERENCES amoeba.user_profiles(id),
    source text,
    notes text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.opportunity_activities (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    opportunity_id uuid NOT NULL,
    activity_type text NOT NULL,
    subject text NOT NULL,
    body text,
    due_at timestamptz,
    completed_at timestamptz,
    assigned_user_id uuid REFERENCES amoeba.user_profiles(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (business_id, opportunity_id)
        REFERENCES amoeba.opportunities (business_id, id)
);

