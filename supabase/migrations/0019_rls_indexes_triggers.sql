SET search_path = amoeba, extensions, public;

ALTER TABLE amoeba.businesses ENABLE ROW LEVEL SECURITY;
CREATE POLICY businesses_tenant_policy
    ON amoeba.businesses
    FOR ALL
    TO amoeba_app, amoeba_worker
    USING (id = nullif(current_setting('app.business_id', true), '')::uuid)
    WITH CHECK (id = nullif(current_setting('app.business_id', true), '')::uuid);
CREATE POLICY businesses_migrator_policy
    ON amoeba.businesses
    FOR ALL
    TO amoeba_migrator
    USING (true)
    WITH CHECK (true);

DO $$
DECLARE
    item record;
BEGIN
    FOR item IN
        SELECT c.table_name
        FROM information_schema.columns c
        WHERE c.table_schema = 'amoeba'
          AND c.column_name = 'business_id'
          AND c.table_name NOT LIKE '\_%' ESCAPE '\'
    LOOP
        EXECUTE format('ALTER TABLE amoeba.%I ENABLE ROW LEVEL SECURITY', item.table_name);
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_app, amoeba_worker '
            'USING (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
            'WITH CHECK (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid)',
            item.table_name || '_tenant_policy',
            item.table_name
        );
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)',
            item.table_name || '_migrator_policy',
            item.table_name
        );
    END LOOP;
END
$$;

DO $$
DECLARE
    item record;
BEGIN
    FOR item IN
        SELECT table_name
        FROM information_schema.columns
        WHERE table_schema = 'amoeba' AND column_name = 'business_id'
        GROUP BY table_name
    LOOP
        EXECUTE format(
            'CREATE INDEX IF NOT EXISTS %I ON amoeba.%I (business_id)',
            item.table_name || '_business_idx',
            item.table_name
        );
    END LOOP;
END
$$;

DO $$
DECLARE
    item record;
BEGIN
    FOR item IN
        SELECT u.table_name
        FROM information_schema.columns u
        JOIN information_schema.columns v
          ON v.table_schema = u.table_schema
         AND v.table_name = u.table_name
         AND v.column_name = 'version'
        WHERE u.table_schema = 'amoeba'
          AND u.column_name = 'updated_at'
          AND u.table_name NOT LIKE '\_%' ESCAPE '\'
    LOOP
        EXECUTE format(
            'CREATE TRIGGER %I BEFORE UPDATE ON amoeba.%I '
            'FOR EACH ROW EXECUTE FUNCTION amoeba.set_updated_at()',
            item.table_name || '_set_updated_at',
            item.table_name
        );
    END LOOP;
END
$$;

CREATE OR REPLACE FUNCTION amoeba.post_journal_entry(p_entry_id uuid)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = amoeba, pg_catalog
AS $$
DECLARE
    entry_business_id uuid;
    entry_status text;
    total_debit numeric(20,6);
    total_credit numeric(20,6);
    line_count bigint;
BEGIN
    SELECT business_id, status
    INTO entry_business_id, entry_status
    FROM amoeba.journal_entries
    WHERE id = p_entry_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Journal entry % not found', p_entry_id
            USING ERRCODE = 'P0002';
    END IF;
    IF entry_status <> 'draft' THEN
        RAISE EXCEPTION 'Only draft journal entries may be posted';
    END IF;

    SELECT count(*), coalesce(sum(debit), 0), coalesce(sum(credit), 0)
    INTO line_count, total_debit, total_credit
    FROM amoeba.journal_lines
    WHERE business_id = entry_business_id
      AND journal_entry_id = p_entry_id;

    IF line_count < 2 OR total_debit <= 0 OR total_debit <> total_credit THEN
        RAISE EXCEPTION
            'Journal entry is not balanced: lines %, debit %, credit %',
            line_count, total_debit, total_credit
            USING ERRCODE = '23514';
    END IF;

    UPDATE amoeba.journal_entries
    SET status = 'posted',
        posted_at = now()
    WHERE id = p_entry_id;
END
$$;

CREATE OR REPLACE FUNCTION amoeba.reject_row_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION '% rows are immutable', TG_TABLE_NAME;
END
$$;

CREATE OR REPLACE FUNCTION amoeba.protect_posted_journal_line()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    parent_status text;
BEGIN
    SELECT status
    INTO parent_status
    FROM amoeba.journal_entries
    WHERE business_id = OLD.business_id
      AND id = OLD.journal_entry_id;
    IF parent_status = 'posted' THEN
        RAISE EXCEPTION 'Posted journal lines are immutable';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$;

CREATE OR REPLACE FUNCTION amoeba.protect_posted_journal_entry()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.status = 'posted' THEN
        RAISE EXCEPTION 'Posted journal entries are immutable; create a reversal';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$;

CREATE OR REPLACE FUNCTION amoeba.protect_imported_read_only()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF current_user = 'amoeba_migrator'
       AND current_setting('app.migration_mode', true) = 'on' THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    IF OLD.imported_read_only THEN
        RAISE EXCEPTION 'Imported % history is read-only', TG_TABLE_NAME;
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$;

CREATE OR REPLACE FUNCTION amoeba.protect_completed_inventory_movement()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF current_user = 'amoeba_migrator'
       AND current_setting('app.migration_mode', true) = 'on' THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    IF OLD.imported_read_only OR OLD.status = 'done' THEN
        RAISE EXCEPTION 'Completed or imported inventory movements are immutable';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$;

CREATE TRIGGER audit_events_immutable
    BEFORE UPDATE OR DELETE ON amoeba.audit_events
    FOR EACH ROW EXECUTE FUNCTION amoeba.reject_row_mutation();
CREATE TRIGGER security_events_immutable
    BEFORE UPDATE OR DELETE ON amoeba.security_events
    FOR EACH ROW EXECUTE FUNCTION amoeba.reject_row_mutation();
CREATE TRIGGER signature_events_immutable
    BEFORE UPDATE OR DELETE ON amoeba.signature_events
    FOR EACH ROW EXECUTE FUNCTION amoeba.reject_row_mutation();
CREATE TRIGGER posted_journal_entries_immutable
    BEFORE UPDATE OR DELETE ON amoeba.journal_entries
    FOR EACH ROW EXECUTE FUNCTION amoeba.protect_posted_journal_entry();
CREATE TRIGGER posted_journal_lines_immutable
    BEFORE UPDATE OR DELETE ON amoeba.journal_lines
    FOR EACH ROW EXECUTE FUNCTION amoeba.protect_posted_journal_line();
CREATE TRIGGER inventory_movements_immutable
    BEFORE UPDATE OR DELETE ON amoeba.inventory_movements
    FOR EACH ROW EXECUTE FUNCTION amoeba.protect_completed_inventory_movement();
CREATE TRIGGER warehouses_imported_immutable
    BEFORE UPDATE OR DELETE ON amoeba.warehouses
    FOR EACH ROW EXECUTE FUNCTION amoeba.protect_imported_read_only();
CREATE TRIGGER inventory_locations_imported_immutable
    BEFORE UPDATE OR DELETE ON amoeba.inventory_locations
    FOR EACH ROW EXECUTE FUNCTION amoeba.protect_imported_read_only();
CREATE TRIGGER bills_of_materials_imported_immutable
    BEFORE UPDATE OR DELETE ON amoeba.bills_of_materials
    FOR EACH ROW EXECUTE FUNCTION amoeba.protect_imported_read_only();
CREATE TRIGGER manufacturing_orders_imported_immutable
    BEFORE UPDATE OR DELETE ON amoeba.manufacturing_orders
    FOR EACH ROW EXECUTE FUNCTION amoeba.protect_imported_read_only();

CREATE INDEX journal_entries_business_date_idx
    ON amoeba.journal_entries (business_id, entry_date, status);
CREATE INDEX journal_lines_business_account_idx
    ON amoeba.journal_lines (business_id, ledger_account_id);
CREATE INDEX orders_business_status_date_idx
    ON amoeba.orders (business_id, status, order_date);
CREATE INDEX invoices_business_status_due_idx
    ON amoeba.invoices (business_id, status, due_date);
CREATE INDEX inventory_movements_business_status_schedule_idx
    ON amoeba.inventory_movements (business_id, status, scheduled_at);
CREATE INDEX manufacturing_orders_business_status_schedule_idx
    ON amoeba.manufacturing_orders (business_id, status, scheduled_at);
CREATE INDEX resource_messages_resource_idx
    ON amoeba.resource_messages (business_id, resource_type, resource_id);
CREATE INDEX web_events_website_occurred_idx
    ON amoeba.web_events (business_id, website_id, occurred_at);
CREATE INDEX search_records_vector_gin_idx
    ON amoeba.search_records USING gin (search_vector);

GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA amoeba TO amoeba_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA amoeba TO amoeba_worker;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA amoeba TO amoeba_migrator;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA amoeba
    TO amoeba_app, amoeba_worker, amoeba_migrator;

ALTER DEFAULT PRIVILEGES IN SCHEMA amoeba
    GRANT SELECT, INSERT, UPDATE ON TABLES TO amoeba_app, amoeba_worker;
ALTER DEFAULT PRIVILEGES IN SCHEMA amoeba
    GRANT ALL PRIVILEGES ON TABLES TO amoeba_migrator;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON ALL TABLES IN SCHEMA amoeba FROM anon;
        REVOKE USAGE ON SCHEMA amoeba FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON ALL TABLES IN SCHEMA amoeba FROM authenticated;
        REVOKE USAGE ON SCHEMA amoeba FROM authenticated;
    END IF;
END
$$;
