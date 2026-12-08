SET search_path = amoeba, extensions, public;

CREATE INDEX IF NOT EXISTS orders_workspace_keyset_active_idx
    ON amoeba.orders (
        business_id,
        (COALESCE(order_date, created_at)) DESC,
        id DESC
    )
    WHERE archived_at IS NULL;
