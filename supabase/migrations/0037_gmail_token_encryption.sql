SET search_path = amoeba, extensions, public;

-- The migration runner supplies app.token_encryption_key from the deployment
-- secret. If it is absent, leave the backfill untouched; 0038 refuses to drop
-- plaintext rows until an operator reruns migrations with the key configured.
ALTER TABLE amoeba.gmail_connections
    ADD COLUMN IF NOT EXISTS refresh_token_encrypted bytea,
    ADD COLUMN IF NOT EXISTS access_token_encrypted bytea;

DO $$
BEGIN
    IF nullif(current_setting('app.token_encryption_key', true), '') IS NOT NULL THEN
        UPDATE amoeba.gmail_connections
        SET refresh_token_encrypted = extensions.pgp_sym_encrypt(
                refresh_token,
                current_setting('app.token_encryption_key', true),
                'cipher-algo=aes256'
            ),
            access_token_encrypted = extensions.pgp_sym_encrypt(
                access_token,
                current_setting('app.token_encryption_key', true),
                'cipher-algo=aes256'
            )
        WHERE refresh_token_encrypted IS NULL
           OR access_token_encrypted IS NULL;
    END IF;
END
$$;
