SET search_path = amoeba, extensions, public;

INSERT INTO amoeba.source_systems (
    id,
    system_key,
    system_type,
    name,
    source_version,
    status
)
VALUES (
    '6e5d9cde-f041-5b25-a23a-cb2cd5ca0af9',
    'odoo_import',
    'odoo',
    'Odoo import',
    '17',
    'active'
)
ON CONFLICT (system_key) DO UPDATE
SET source_version = EXCLUDED.source_version,
    updated_at = now();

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
        ('businesses.read', 'business', 'Read business settings', 'low'),
        ('memberships.manage', 'business', 'Manage business memberships', 'high'),
        ('customers.read', 'crm', 'Read customers', 'low'),
        ('customers.write', 'crm', 'Create and update customers', 'medium'),
        ('orders.write', 'commerce', 'Create and update orders', 'medium'),
        ('invoices.send', 'invoicing', 'Send an invoice', 'medium'),
        ('ledger.post', 'accounting', 'Post a journal entry', 'high'),
        ('inventory.read', 'inventory', 'Read inventory history', 'low'),
        ('inventory.adjust', 'inventory', 'Create inventory adjustments', 'high'),
        ('manufacturing.read', 'manufacturing', 'Read manufacturing history', 'low'),
        ('manufacturing.execute', 'manufacturing', 'Execute manufacturing operations', 'high'),
        ('payments.refund', 'payments', 'Issue a refund', 'high'),
        ('agents.configure', 'agents', 'Configure agents', 'high'),
        ('autonomy.toggle', 'agents', 'Change the autonomy kill switch', 'high'),
        ('connectors.secrets.use', 'integrations', 'Use connector credentials', 'high'),
        ('deployments.publish', 'deployments', 'Publish a production deployment', 'high'),
        ('audit.export', 'audit', 'Export audit evidence', 'medium')
) AS seed(permission_key, module_key, description, risk_level)
ON CONFLICT (permission_key) DO UPDATE
SET module_key = EXCLUDED.module_key,
    description = EXCLUDED.description,
    risk_level = EXCLUDED.risk_level;

