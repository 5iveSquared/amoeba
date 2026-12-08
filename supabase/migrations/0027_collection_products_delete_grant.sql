SET search_path = amoeba, extensions, public;

-- collection_products is a plain many-to-many join table with no
-- archived_at/version lifecycle columns, unlike domain document tables.
-- Replacing a product's category assignments is expected to use real
-- DELETE + INSERT rather than soft-delete.
GRANT DELETE ON TABLE amoeba.collection_products TO amoeba_app;
