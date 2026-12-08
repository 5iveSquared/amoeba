SET search_path = amoeba, extensions, public;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM amoeba.gmail_connections
        WHERE (refresh_token <> '' AND refresh_token_encrypted IS NULL)
           OR (access_token <> '' AND access_token_encrypted IS NULL)
    ) THEN
        RAISE EXCEPTION
            'Gmail token encryption is incomplete; configure AMOEBA_TOKEN_ENCRYPTION_KEY and rerun migration 0037 before 0038';
    END IF;
END
$$;

ALTER TABLE amoeba.gmail_connections
    DROP COLUMN refresh_token,
    DROP COLUMN access_token;
