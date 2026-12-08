CREATE SCHEMA IF NOT EXISTS extensions;
CREATE SCHEMA IF NOT EXISTS amoeba;

CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA extensions;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'amoeba_app') THEN
        CREATE ROLE amoeba_app NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'amoeba_worker') THEN
        CREATE ROLE amoeba_worker NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'amoeba_migrator') THEN
        CREATE ROLE amoeba_migrator NOLOGIN;
    END IF;
END
$$;

REVOKE ALL ON SCHEMA amoeba FROM PUBLIC;
GRANT USAGE ON SCHEMA amoeba TO amoeba_app, amoeba_worker, amoeba_migrator;

CREATE OR REPLACE FUNCTION amoeba.set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = now();
    NEW.version = OLD.version + 1;
    RETURN NEW;
END
$$;

