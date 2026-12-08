SET search_path = amoeba, extensions, public;

-- These tables were introduced after the original blanket RLS migration.
DO $$
DECLARE
    item text;
BEGIN
    FOREACH item IN ARRAY ARRAY['tax_periods', 'tax_transactions'] LOOP
        EXECUTE format('ALTER TABLE amoeba.%I ENABLE ROW LEVEL SECURITY', item);
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_app, amoeba_worker '
            'USING (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid) '
            'WITH CHECK (business_id = nullif(current_setting(''app.business_id'', true), '''')::uuid)',
            item || '_tenant_policy', item
        );
        EXECUTE format(
            'CREATE POLICY %I ON amoeba.%I FOR ALL TO amoeba_migrator USING (true) WITH CHECK (true)',
            item || '_migrator_policy', item
        );
    END LOOP;
END
$$;
