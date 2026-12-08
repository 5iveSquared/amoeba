SET search_path = amoeba, extensions, public;

INSERT INTO amoeba.permissions (
    id,
    permission_key,
    module_key,
    description,
    risk_level
)
SELECT
    gen_random_uuid(),
    seed.permission_key,
    seed.module_key,
    seed.description,
    seed.risk_level
FROM (
    VALUES
        ('products.write', 'catalog', 'Create and update products and services', 'medium'),
        ('collections.write', 'catalog', 'Create and update product categories', 'low')
) AS seed(permission_key, module_key, description, risk_level)
ON CONFLICT (permission_key) DO UPDATE
SET module_key = EXCLUDED.module_key,
    description = EXCLUDED.description,
    risk_level = EXCLUDED.risk_level;
