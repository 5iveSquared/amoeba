SET search_path = amoeba, extensions, public;

-- The automatic payment reminders (docs/features/agent-runtime.md, the one
-- deliberate exception to "agents never send without approval").
--
-- `POST /v1/connectors/gmail/send-reminders` runs as amoeba_worker with no
-- business set. `invoices`, `parties`, `party_contacts`, `vendor_bills` and
-- `audit_events` are all RLS-scoped to `app.business_id` for amoeba_worker as
-- well as amoeba_app (0019), so the reminder query asked "which invoices are
-- due?" of every business at once and was answered "none" — no automatic
-- reminder has ever been sent.
--
-- As in 0054, the worker is not given the tables. It is given one question —
-- which businesses could send reminders at all — answered with ids and nothing
-- else. Each business's invoices are then read, mailed and marked under that
-- business's own tenant context as amoeba_app, exactly as its own request would.

CREATE OR REPLACE FUNCTION amoeba.gmail_reminder_businesses()
RETURNS TABLE (business_id uuid)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
    SELECT b.id
    FROM amoeba.businesses AS b
    WHERE b.archived_at IS NULL
      AND b.status IN ('onboarding', 'active')
      -- Reminders go out from the business's own mailbox; without a live
      -- connection there is nothing to send them with.
      AND EXISTS (
          SELECT 1
          FROM amoeba.gmail_connections AS gc
          WHERE gc.business_id = b.id
            AND gc.is_active
      )
    ORDER BY b.id
$$;

REVOKE ALL ON FUNCTION amoeba.gmail_reminder_businesses() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION amoeba.gmail_reminder_businesses() TO amoeba_worker;
