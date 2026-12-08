SET search_path = amoeba, extensions, public;

-- The tax and accounting-agent routes added in 0042/0043 gate their writes on
-- `accounting.write`, but the key was never added to the catalogue — so every
-- one of them refused with "the active membership does not have the required
-- permission", including for an operator who had every other write grant.
--
-- It is deliberately separate from `vendor_bills.write`. Locking a tax period,
-- approving an agent proposal, and granting the agent a standing rule are not
-- the same authority as editing a bill, and should be grantable on their own.
INSERT INTO amoeba.permissions (permission_key, module_key, description, risk_level)
VALUES (
    'accounting.write',
    'accounting',
    'Lock and unlock tax periods, decide accounting agent proposals, and grant or revoke agent rules',
    'high'
)
ON CONFLICT (permission_key) DO NOTHING;

-- Grant it wherever `vendor_bills.write` is already held, so an existing
-- accounting operator is not locked out of the new screens by an upgrade.
INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id)
SELECT rp.business_id, rp.role_id, target.id
FROM amoeba.role_permissions rp
JOIN amoeba.permissions source ON source.id = rp.permission_id
CROSS JOIN amoeba.permissions target
WHERE source.permission_key = 'vendor_bills.write'
  AND target.permission_key = 'accounting.write'
ON CONFLICT DO NOTHING;
