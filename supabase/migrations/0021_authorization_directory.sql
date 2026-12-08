CREATE OR REPLACE FUNCTION amoeba.authorized_business_directory(
    p_user_id uuid,
    p_business_id uuid DEFAULT NULL
)
RETURNS TABLE (
    membership_id uuid,
    business_id uuid,
    legal_name text,
    display_name text,
    slug text,
    business_type text,
    country_code text,
    timezone text,
    base_currency text,
    status text
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
    SELECT
        bm.id AS membership_id,
        b.id AS business_id,
        b.legal_name,
        b.display_name,
        b.slug::text,
        b.business_type,
        b.country_code::text,
        b.timezone,
        b.base_currency::text,
        b.status
    FROM amoeba.business_memberships AS bm
    JOIN amoeba.businesses AS b ON b.id = bm.business_id
    WHERE bm.user_id = p_user_id
      AND bm.status = 'active'
      AND bm.archived_at IS NULL
      AND b.archived_at IS NULL
      AND (p_business_id IS NULL OR bm.business_id = p_business_id)
    ORDER BY b.display_name, b.id
$$;

REVOKE ALL ON FUNCTION amoeba.authorized_business_directory(uuid, uuid)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION amoeba.authorized_business_directory(uuid, uuid)
    TO amoeba_app;
