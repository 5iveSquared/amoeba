SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.products (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    product_type text NOT NULL CHECK (product_type IN ('product','service','digital')),
    name text NOT NULL,
    description text,
    sku text,
    status text NOT NULL DEFAULT 'draft',
    track_inventory boolean NOT NULL DEFAULT false,
    sales_enabled boolean NOT NULL DEFAULT true,
    purchase_enabled boolean NOT NULL DEFAULT false,
    income_account_id uuid,
    expense_account_id uuid,
    inventory_account_id uuid,
    default_tax_code_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, income_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    FOREIGN KEY (business_id, expense_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    FOREIGN KEY (business_id, inventory_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    FOREIGN KEY (business_id, default_tax_code_id)
        REFERENCES amoeba.tax_codes (business_id, id)
);
CREATE UNIQUE INDEX products_sku_active_uidx
    ON amoeba.products (business_id, sku)
    WHERE sku IS NOT NULL AND archived_at IS NULL;

CREATE TABLE amoeba.product_variants (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    product_id uuid NOT NULL,
    name text NOT NULL,
    sku text,
    barcode text,
    attributes jsonb NOT NULL DEFAULT '{}'::jsonb,
    weight numeric(20,6),
    active boolean NOT NULL DEFAULT true,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id)
);

CREATE TABLE amoeba.product_prices (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    product_id uuid NOT NULL,
    variant_id uuid,
    price_type text NOT NULL DEFAULT 'sale',
    currency char(3) NOT NULL,
    amount numeric(20,6) NOT NULL,
    starts_at timestamptz,
    ends_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id)
);

CREATE TABLE amoeba.collections (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    name text NOT NULL,
    slug citext NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'draft',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id)
);
CREATE UNIQUE INDEX collections_slug_active_uidx
    ON amoeba.collections (business_id, slug) WHERE archived_at IS NULL;

CREATE TABLE amoeba.collection_products (
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    collection_id uuid NOT NULL,
    product_id uuid NOT NULL,
    position integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (business_id, collection_id, product_id),
    FOREIGN KEY (business_id, collection_id)
        REFERENCES amoeba.collections (business_id, id),
    FOREIGN KEY (business_id, product_id)
        REFERENCES amoeba.products (business_id, id)
);

CREATE TABLE amoeba.orders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    order_number text NOT NULL,
    customer_id uuid,
    status text NOT NULL DEFAULT 'draft',
    order_date timestamptz,
    currency char(3) NOT NULL,
    exchange_rate numeric(24,12) NOT NULL DEFAULT 1,
    subtotal numeric(20,6) NOT NULL DEFAULT 0,
    discount_total numeric(20,6) NOT NULL DEFAULT 0,
    tax_total numeric(20,6) NOT NULL DEFAULT 0,
    shipping_total numeric(20,6) NOT NULL DEFAULT 0,
    total numeric(20,6) NOT NULL DEFAULT 0,
    billing_address_id uuid,
    shipping_address_id uuid,
    notes text,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, order_number),
    FOREIGN KEY (business_id, customer_id) REFERENCES amoeba.parties (business_id, id),
    FOREIGN KEY (business_id, billing_address_id)
        REFERENCES amoeba.addresses (business_id, id),
    FOREIGN KEY (business_id, shipping_address_id)
        REFERENCES amoeba.addresses (business_id, id)
);

CREATE TABLE amoeba.order_lines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    order_id uuid NOT NULL,
    line_number integer NOT NULL,
    product_id uuid,
    variant_id uuid,
    description text NOT NULL,
    quantity numeric(20,6) NOT NULL DEFAULT 1,
    unit_price numeric(20,6) NOT NULL DEFAULT 0,
    discount_amount numeric(20,6) NOT NULL DEFAULT 0,
    subtotal numeric(20,6) NOT NULL DEFAULT 0,
    tax_amount numeric(20,6) NOT NULL DEFAULT 0,
    total numeric(20,6) NOT NULL DEFAULT 0,
    tax_code_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, order_id, line_number),
    FOREIGN KEY (business_id, order_id) REFERENCES amoeba.orders (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id),
    FOREIGN KEY (business_id, tax_code_id)
        REFERENCES amoeba.tax_codes (business_id, id)
);

CREATE TABLE amoeba.order_status_history (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    order_id uuid NOT NULL,
    from_status text,
    to_status text NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT now(),
    changed_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    reason text,
    FOREIGN KEY (business_id, order_id) REFERENCES amoeba.orders (business_id, id)
);

CREATE TABLE amoeba.invoices (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    invoice_number text NOT NULL,
    customer_id uuid NOT NULL,
    order_id uuid,
    status text NOT NULL DEFAULT 'draft',
    issue_date date,
    due_date date,
    currency char(3) NOT NULL,
    exchange_rate numeric(24,12) NOT NULL DEFAULT 1,
    subtotal numeric(20,6) NOT NULL DEFAULT 0,
    tax_total numeric(20,6) NOT NULL DEFAULT 0,
    total numeric(20,6) NOT NULL DEFAULT 0,
    amount_paid numeric(20,6) NOT NULL DEFAULT 0,
    amount_due numeric(20,6) NOT NULL DEFAULT 0,
    journal_entry_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, invoice_number),
    FOREIGN KEY (business_id, customer_id) REFERENCES amoeba.parties (business_id, id),
    FOREIGN KEY (business_id, order_id) REFERENCES amoeba.orders (business_id, id),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id)
);

CREATE TABLE amoeba.invoice_lines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    invoice_id uuid NOT NULL,
    line_number integer NOT NULL,
    order_line_id uuid,
    product_id uuid,
    variant_id uuid,
    description text NOT NULL,
    quantity numeric(20,6) NOT NULL DEFAULT 1,
    unit_price numeric(20,6) NOT NULL DEFAULT 0,
    subtotal numeric(20,6) NOT NULL DEFAULT 0,
    tax_amount numeric(20,6) NOT NULL DEFAULT 0,
    total numeric(20,6) NOT NULL DEFAULT 0,
    revenue_account_id uuid,
    tax_code_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, invoice_id, line_number),
    FOREIGN KEY (business_id, invoice_id) REFERENCES amoeba.invoices (business_id, id),
    FOREIGN KEY (business_id, order_line_id)
        REFERENCES amoeba.order_lines (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id),
    FOREIGN KEY (business_id, revenue_account_id)
        REFERENCES amoeba.ledger_accounts (business_id, id),
    FOREIGN KEY (business_id, tax_code_id)
        REFERENCES amoeba.tax_codes (business_id, id)
);

CREATE TABLE amoeba.invoice_revisions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    invoice_id uuid NOT NULL,
    revision_number integer NOT NULL,
    snapshot jsonb NOT NULL,
    reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    UNIQUE (business_id, invoice_id, revision_number),
    FOREIGN KEY (business_id, invoice_id) REFERENCES amoeba.invoices (business_id, id)
);

CREATE TABLE amoeba.invoice_status_history (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    invoice_id uuid NOT NULL,
    from_status text,
    to_status text NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT now(),
    changed_by_user_id uuid REFERENCES amoeba.user_profiles(id),
    reason text,
    FOREIGN KEY (business_id, invoice_id) REFERENCES amoeba.invoices (business_id, id)
);

CREATE TABLE amoeba.product_media (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    product_id uuid NOT NULL,
    variant_id uuid,
    file_object_id uuid,
    media_type text NOT NULL,
    alt_text text,
    position integer NOT NULL DEFAULT 0,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id)
);

CREATE TABLE amoeba.purchase_orders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    purchase_order_number text NOT NULL,
    vendor_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    order_date date,
    expected_date date,
    currency char(3) NOT NULL,
    exchange_rate numeric(24,12) NOT NULL DEFAULT 1,
    subtotal numeric(20,6) NOT NULL DEFAULT 0,
    tax_total numeric(20,6) NOT NULL DEFAULT 0,
    total numeric(20,6) NOT NULL DEFAULT 0,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, purchase_order_number),
    FOREIGN KEY (business_id, vendor_id) REFERENCES amoeba.parties (business_id, id)
);

CREATE TABLE amoeba.purchase_order_lines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    purchase_order_id uuid NOT NULL,
    line_number integer NOT NULL,
    product_id uuid,
    variant_id uuid,
    description text NOT NULL,
    quantity numeric(20,6) NOT NULL DEFAULT 1,
    received_quantity numeric(20,6) NOT NULL DEFAULT 0,
    unit_price numeric(20,6) NOT NULL DEFAULT 0,
    subtotal numeric(20,6) NOT NULL DEFAULT 0,
    tax_amount numeric(20,6) NOT NULL DEFAULT 0,
    tax_code_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, purchase_order_id, line_number),
    FOREIGN KEY (business_id, purchase_order_id)
        REFERENCES amoeba.purchase_orders (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id),
    FOREIGN KEY (business_id, tax_code_id)
        REFERENCES amoeba.tax_codes (business_id, id)
);

ALTER TABLE amoeba.vendor_bill_lines
    ADD CONSTRAINT vendor_bill_lines_product_fk
    FOREIGN KEY (business_id, product_id)
    REFERENCES amoeba.products (business_id, id);

