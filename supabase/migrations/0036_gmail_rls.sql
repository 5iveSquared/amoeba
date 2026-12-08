SET search_path = amoeba, extensions, public;

-- Gmail data is tenant data.  The webhook and scheduler are authenticated
-- machine callers and deliberately assume amoeba_worker below; the normal
-- application role remains tenant-scoped by app.business_id.
DO $$
DECLARE
    item text;
BEGIN
    FOREACH item IN ARRAY ARRAY[
        'gmail_connections', 'gmail_sender_trust', 'email_inbox_items'
    ] LOOP
        EXECUTE format('ALTER TABLE amoeba.%I ENABLE ROW LEVEL SECURITY', item);
        EXECUTE format(
            'DROP POLICY IF EXISTS %I ON amoeba.%I',
            item || '_tenant_policy', item
        );
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_app USING '
            '(business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
            'WITH CHECK '
            '(business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid)',
            item || '_tenant_policy', item
        );
        EXECUTE format(
            'DROP POLICY IF EXISTS %I ON amoeba.%I',
            item || '_worker_policy', item
        );
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_worker USING (true) WITH CHECK (true)',
            item || '_worker_policy', item
        );
        EXECUTE format(
            'DROP POLICY IF EXISTS %I ON amoeba.%I',
            item || '_migrator_policy', item
        );
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)',
            item || '_migrator_policy', item
        );
    END LOOP;
END
$$;

-- Extend the same invariant to tables introduced after the original RLS
-- migration. Tables without business_id are shared system/reference tables;
-- they are still protected from PUBLIC and readable only through the app,
-- worker, or migrator roles.
DO $$
DECLARE
    item record;
    has_business_id boolean;
BEGIN
    FOR item IN
        SELECT c.relname AS table_name
        FROM pg_class AS c
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'amoeba'
          AND c.relkind = 'r'
          AND c.relname NOT LIKE '\_%' ESCAPE '\'
    LOOP
        SELECT EXISTS (
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'amoeba'
              AND table_name = item.table_name
              AND column_name = 'business_id'
        ) INTO has_business_id;

        EXECUTE format('ALTER TABLE amoeba.%I ENABLE ROW LEVEL SECURITY', item.table_name);
        EXECUTE format('DROP POLICY IF EXISTS %I ON amoeba.%I', item.table_name || '_app_policy', item.table_name);
        IF item.table_name = 'businesses' THEN
            EXECUTE format(
                'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_app USING '
                '(id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
                'WITH CHECK '
                '(id = nullif(current_setting(''app.business_id'', true), '''')::uuid)',
                item.table_name || '_app_policy', item.table_name
            );
        ELSIF has_business_id THEN
            EXECUTE format(
                'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_app USING '
                '(business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
                'WITH CHECK '
                '(business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid)',
                item.table_name || '_app_policy', item.table_name
            );
        ELSE
            EXECUTE format(
                'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_app USING (true) WITH CHECK (true)',
                item.table_name || '_app_policy', item.table_name
            );
        END IF;
    END LOOP;
END
$$;

-- The webhook and scheduler use amoeba_worker only after their machine
-- authentication succeeds. They are the two intentional cross-tenant jobs;
-- all user requests use amoeba_app and a tenant setting.
COMMENT ON TABLE amoeba.gmail_connections IS
    'Tenant-scoped under amoeba_app; authenticated scheduler/webhook use amoeba_worker.';
COMMENT ON TABLE amoeba.gmail_sender_trust IS
    'Tenant-scoped under amoeba_app; authenticated scheduler/webhook use amoeba_worker.';
COMMENT ON TABLE amoeba.email_inbox_items IS
    'Tenant-scoped under amoeba_app; authenticated scheduler/webhook use amoeba_worker.';
