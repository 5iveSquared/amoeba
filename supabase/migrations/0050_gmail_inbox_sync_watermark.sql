SET search_path = amoeba, extensions, public;

-- `scan_inbox` read the 50 most recent inbox messages and stopped. For a
-- mailbox receiving five or six messages a day that is a nine-day window, with
-- no way to reach further back — so a receipt from three weeks ago was
-- permanently invisible to the product, and re-syncing could never find it.
--
-- This column is the memory that makes paging worthwhile: the first sync walks
-- back a chosen period, records how far it got, and every later sync reads only
-- what has arrived since. Without it, reaching back would mean re-reading and
-- re-classifying the same months of mail on every single sync.
--
-- NULL means never synced, which is what makes the first scan use the caller's
-- lookback rather than silently treating "no watermark" as "nothing to do".
ALTER TABLE amoeba.gmail_connections
    ADD COLUMN IF NOT EXISTS inbox_synced_through timestamptz;

COMMENT ON COLUMN amoeba.gmail_connections.inbox_synced_through IS
    'High-water mark for inbox scanning. NULL means no scan has completed yet.';
