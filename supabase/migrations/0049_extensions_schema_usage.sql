SET search_path = amoeba, extensions, public;

-- `0001` granted USAGE on the `amoeba` schema to the application roles but never
-- on `extensions`, where pgcrypto lives. The consequence is narrow and total:
-- any statement calling `extensions.pgp_sym_encrypt` or `pgp_sym_decrypt` fails
-- with "permission denied for schema extensions" the moment it runs under
-- `amoeba_app` or `amoeba_worker` — which is every request that goes through
-- `establish_tenant_context`.
--
-- It stayed hidden because the only caller until now was the Gmail connector,
-- and its two paths both concealed it. The OAuth callback writes tokens on a
-- session that never assumes a role, so encryption worked there; the status
-- endpoint decrypts under `amoeba_app` inside a deliberately broad
-- `except Exception`, which logged the failure and reported the stored row
-- instead. So Gmail token refresh has not worked through the tenant path, and
-- said so only in the logs.
--
-- USAGE on the schema is the whole fix: EXECUTE on the pgcrypto functions is
-- already held by PUBLIC. No table or extension gains any new reachability, and
-- the encryption key itself is still supplied per statement from the
-- application environment, so this grant alone decrypts nothing.
GRANT USAGE ON SCHEMA extensions TO amoeba_app, amoeba_worker;
