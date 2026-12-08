SET search_path = amoeba, extensions, public;

CREATE TABLE amoeba.warehouses (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    code text NOT NULL,
    name text NOT NULL,
    status text NOT NULL DEFAULT 'active',
    address_id uuid,
    imported_read_only boolean NOT NULL DEFAULT false,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, address_id) REFERENCES amoeba.addresses (business_id, id)
);
CREATE UNIQUE INDEX warehouses_code_active_uidx
    ON amoeba.warehouses (business_id, code) WHERE archived_at IS NULL;

CREATE TABLE amoeba.inventory_locations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    warehouse_id uuid,
    parent_location_id uuid,
    name text NOT NULL,
    location_type text NOT NULL
        CHECK (location_type IN ('internal','vendor','customer','inventory','production','transit','scrap')),
    path text,
    status text NOT NULL DEFAULT 'active',
    imported_read_only boolean NOT NULL DEFAULT false,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, warehouse_id) REFERENCES amoeba.warehouses (business_id, id),
    FOREIGN KEY (business_id, parent_location_id)
        REFERENCES amoeba.inventory_locations (business_id, id)
);

CREATE TABLE amoeba.inventory_balances (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    location_id uuid NOT NULL,
    product_id uuid NOT NULL,
    variant_id uuid,
    lot_reference text,
    quantity numeric(20,6) NOT NULL DEFAULT 0,
    reserved_quantity numeric(20,6) NOT NULL DEFAULT 0,
    as_of timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, location_id)
        REFERENCES amoeba.inventory_locations (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id)
);
CREATE UNIQUE INDEX inventory_balances_dimension_uidx
    ON amoeba.inventory_balances (
        business_id,
        location_id,
        product_id,
        coalesce(variant_id, '00000000-0000-0000-0000-000000000000'::uuid),
        coalesce(lot_reference, '')
    );

CREATE TABLE amoeba.inventory_movements (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    movement_number text NOT NULL,
    movement_type text NOT NULL
        CHECK (movement_type IN ('receipt','delivery','transfer','production_consume','production_output','adjustment','return','scrap')),
    status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','confirmed','done','cancelled')),
    source_location_id uuid,
    destination_location_id uuid,
    party_id uuid,
    order_id uuid,
    purchase_order_id uuid,
    manufacturing_order_id uuid,
    scheduled_at timestamptz,
    completed_at timestamptz,
    reference text,
    imported_read_only boolean NOT NULL DEFAULT false,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, movement_number),
    FOREIGN KEY (business_id, source_location_id)
        REFERENCES amoeba.inventory_locations (business_id, id),
    FOREIGN KEY (business_id, destination_location_id)
        REFERENCES amoeba.inventory_locations (business_id, id),
    FOREIGN KEY (business_id, party_id) REFERENCES amoeba.parties (business_id, id),
    FOREIGN KEY (business_id, order_id) REFERENCES amoeba.orders (business_id, id),
    FOREIGN KEY (business_id, purchase_order_id)
        REFERENCES amoeba.purchase_orders (business_id, id)
);

CREATE TABLE amoeba.inventory_movement_lines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    inventory_movement_id uuid NOT NULL,
    line_number integer NOT NULL,
    product_id uuid NOT NULL,
    variant_id uuid,
    quantity_planned numeric(20,6) NOT NULL DEFAULT 0,
    quantity_done numeric(20,6) NOT NULL DEFAULT 0,
    unit_cost numeric(20,6),
    lot_reference text,
    source_location_id uuid,
    destination_location_id uuid,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, inventory_movement_id, line_number),
    FOREIGN KEY (business_id, inventory_movement_id)
        REFERENCES amoeba.inventory_movements (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id),
    FOREIGN KEY (business_id, source_location_id)
        REFERENCES amoeba.inventory_locations (business_id, id),
    FOREIGN KEY (business_id, destination_location_id)
        REFERENCES amoeba.inventory_locations (business_id, id)
);

CREATE TABLE amoeba.inventory_valuation_links (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    inventory_movement_line_id uuid,
    journal_entry_id uuid,
    journal_line_id uuid,
    quantity numeric(20,6) NOT NULL,
    unit_cost numeric(20,6) NOT NULL,
    value numeric(20,6) NOT NULL,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, inventory_movement_line_id)
        REFERENCES amoeba.inventory_movement_lines (business_id, id),
    FOREIGN KEY (business_id, journal_entry_id)
        REFERENCES amoeba.journal_entries (business_id, id),
    FOREIGN KEY (business_id, journal_line_id)
        REFERENCES amoeba.journal_lines (business_id, id)
);

CREATE TABLE amoeba.bills_of_materials (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    bom_number text NOT NULL,
    product_id uuid NOT NULL,
    variant_id uuid,
    quantity numeric(20,6) NOT NULL DEFAULT 1,
    bom_type text NOT NULL DEFAULT 'manufacture'
        CHECK (bom_type IN ('manufacture','kit')),
    status text NOT NULL DEFAULT 'active',
    imported_read_only boolean NOT NULL DEFAULT false,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, bom_number),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id)
);

CREATE TABLE amoeba.bill_of_material_lines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    bill_of_material_id uuid NOT NULL,
    line_number integer NOT NULL,
    component_product_id uuid NOT NULL,
    component_variant_id uuid,
    quantity numeric(20,6) NOT NULL,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    UNIQUE (business_id, bill_of_material_id, line_number),
    FOREIGN KEY (business_id, bill_of_material_id)
        REFERENCES amoeba.bills_of_materials (business_id, id),
    FOREIGN KEY (business_id, component_product_id)
        REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, component_variant_id)
        REFERENCES amoeba.product_variants (business_id, id)
);

CREATE TABLE amoeba.manufacturing_orders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    manufacturing_order_number text NOT NULL,
    bill_of_material_id uuid,
    product_id uuid NOT NULL,
    variant_id uuid,
    quantity_planned numeric(20,6) NOT NULL,
    quantity_produced numeric(20,6) NOT NULL DEFAULT 0,
    status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','confirmed','in_progress','done','cancelled')),
    scheduled_at timestamptz,
    started_at timestamptz,
    completed_at timestamptz,
    imported_read_only boolean NOT NULL DEFAULT false,
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    archived_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (business_id, id),
    UNIQUE (business_id, manufacturing_order_number),
    FOREIGN KEY (business_id, bill_of_material_id)
        REFERENCES amoeba.bills_of_materials (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id)
);

CREATE TABLE amoeba.manufacturing_order_components (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    manufacturing_order_id uuid NOT NULL,
    product_id uuid NOT NULL,
    variant_id uuid,
    quantity_planned numeric(20,6) NOT NULL,
    quantity_consumed numeric(20,6) NOT NULL DEFAULT 0,
    inventory_movement_line_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, manufacturing_order_id)
        REFERENCES amoeba.manufacturing_orders (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id),
    FOREIGN KEY (business_id, inventory_movement_line_id)
        REFERENCES amoeba.inventory_movement_lines (business_id, id)
);

CREATE TABLE amoeba.manufacturing_order_outputs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    business_id uuid NOT NULL REFERENCES amoeba.businesses(id),
    manufacturing_order_id uuid NOT NULL,
    product_id uuid NOT NULL,
    variant_id uuid,
    quantity_planned numeric(20,6) NOT NULL,
    quantity_produced numeric(20,6) NOT NULL DEFAULT 0,
    inventory_movement_line_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, id),
    FOREIGN KEY (business_id, manufacturing_order_id)
        REFERENCES amoeba.manufacturing_orders (business_id, id),
    FOREIGN KEY (business_id, product_id) REFERENCES amoeba.products (business_id, id),
    FOREIGN KEY (business_id, variant_id)
        REFERENCES amoeba.product_variants (business_id, id),
    FOREIGN KEY (business_id, inventory_movement_line_id)
        REFERENCES amoeba.inventory_movement_lines (business_id, id)
);

ALTER TABLE amoeba.inventory_movements
    ADD CONSTRAINT inventory_movements_manufacturing_order_fk
    FOREIGN KEY (business_id, manufacturing_order_id)
    REFERENCES amoeba.manufacturing_orders (business_id, id);
