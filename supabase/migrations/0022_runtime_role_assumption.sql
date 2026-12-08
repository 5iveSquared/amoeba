DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN
        EXECUTE
            'GRANT amoeba_app TO postgres WITH INHERIT FALSE, SET TRUE';
    END IF;
END
$$;
