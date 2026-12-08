SET search_path = amoeba, extensions, public;

-- Granting a permission is an INSERT and `amoeba_app` could already do that.
-- Revoking one is a DELETE, which it could not — so permissions could be handed
-- out through the application but never taken back, which is the wrong half of
-- the pair to be missing.
--
-- This matters more since writes stopped being gated on the environment: the
-- permission set is now the only thing standing between a member and the books,
-- and an administrator who cannot remove a grant has no way to correct a
-- mistake except a database console.
GRANT DELETE ON amoeba.role_permissions TO amoeba_app;
