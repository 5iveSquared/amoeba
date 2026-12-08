SET search_path = amoeba, extensions, public;

-- Undoing a match has to remove the item, and `amoeba_app` — the role every
-- request runs as — holds SELECT, INSERT and UPDATE on this schema and nothing
-- else. Without DELETE here, unmatching fails at the database with a permission
-- error and the reconciliation screen has no way back from a wrong match.
--
-- This is granted on `reconciliation_items` alone and deliberately not on the
-- tables it points at. A reconciliation item records that a person considered
-- one statement line and one book line to be the same event; withdrawing that
-- opinion should leave nothing behind. The statement line and the journal line
-- are the evidence, they are unaffected, and they remain undeletable.
--
-- The tenant policy on this table is FOR ALL, so it already covers DELETE: a
-- request can only remove items belonging to its own business.
GRANT DELETE ON TABLE amoeba.reconciliation_items TO amoeba_app;
GRANT DELETE ON TABLE amoeba.reconciliation_items TO amoeba_worker;
