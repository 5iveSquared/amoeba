SET search_path = amoeba, extensions, public;

ALTER TABLE amoeba.audit_events
    ADD COLUMN IF NOT EXISTS append_sequence bigint,
    ADD COLUMN IF NOT EXISTS hash_format text;

DROP TRIGGER IF EXISTS audit_events_immutable ON amoeba.audit_events;

DO $$
DECLARE
    audit_business record;
    event_count bigint;
    root_count bigint;
    tail_count bigint;
    reachable_count bigint;
BEGIN
    FOR audit_business IN
        SELECT business_id
        FROM amoeba.audit_events
        GROUP BY business_id
    LOOP
        SELECT count(*)
        INTO event_count
        FROM amoeba.audit_events
        WHERE business_id IS NOT DISTINCT FROM audit_business.business_id;

        SELECT count(*)
        INTO root_count
        FROM amoeba.audit_events
        WHERE business_id IS NOT DISTINCT FROM audit_business.business_id
          AND previous_hash IS NULL;
        IF root_count <> 1 THEN
            RAISE EXCEPTION 'Legacy audit history must have exactly one root';
        END IF;

        IF EXISTS (
            SELECT 1
            FROM amoeba.audit_events
            WHERE business_id IS NOT DISTINCT FROM audit_business.business_id
            GROUP BY event_hash
            HAVING count(*) > 1
        ) THEN
            RAISE EXCEPTION 'Legacy audit history has duplicate event hashes';
        END IF;

        IF EXISTS (
            SELECT 1
            FROM amoeba.audit_events AS child
            LEFT JOIN amoeba.audit_events AS parent
              ON parent.business_id IS NOT DISTINCT FROM child.business_id
             AND parent.event_hash = child.previous_hash
            WHERE child.business_id IS NOT DISTINCT FROM audit_business.business_id
              AND child.previous_hash IS NOT NULL
              AND parent.id IS NULL
        ) THEN
            RAISE EXCEPTION 'Legacy audit history has a missing predecessor';
        END IF;

        IF EXISTS (
            SELECT 1
            FROM amoeba.audit_events
            WHERE business_id IS NOT DISTINCT FROM audit_business.business_id
              AND previous_hash IS NOT NULL
            GROUP BY previous_hash
            HAVING count(*) > 1
        ) THEN
            RAISE EXCEPTION 'Legacy audit history has a fork';
        END IF;

        SELECT count(*)
        INTO tail_count
        FROM amoeba.audit_events AS parent
        WHERE parent.business_id IS NOT DISTINCT FROM audit_business.business_id
          AND NOT EXISTS (
              SELECT 1
              FROM amoeba.audit_events AS child
              WHERE child.business_id IS NOT DISTINCT FROM parent.business_id
                AND child.previous_hash = parent.event_hash
          );
        IF tail_count <> 1 THEN
            RAISE EXCEPTION 'Legacy audit history must have exactly one tail';
        END IF;

        WITH RECURSIVE audit_chain AS (
            SELECT id, event_hash
            FROM amoeba.audit_events
            WHERE business_id IS NOT DISTINCT FROM audit_business.business_id
              AND previous_hash IS NULL
            UNION ALL
            SELECT child.id, child.event_hash
            FROM amoeba.audit_events AS child
            JOIN audit_chain AS parent
              ON child.business_id IS NOT DISTINCT FROM audit_business.business_id
             AND child.previous_hash = parent.event_hash
        )
        SELECT count(*)
        INTO reachable_count
        FROM audit_chain;
        IF reachable_count <> event_count THEN
            RAISE EXCEPTION 'Legacy audit history is disconnected or cyclic';
        END IF;
    END LOOP;
END
$$;

WITH RECURSIVE audit_chain AS (
    SELECT id, business_id, event_hash, 1::bigint AS append_sequence
    FROM amoeba.audit_events
    WHERE previous_hash IS NULL
    UNION ALL
    SELECT child.id,
           child.business_id,
           child.event_hash,
           parent.append_sequence + 1
    FROM amoeba.audit_events AS child
    JOIN audit_chain AS parent
      ON child.business_id IS NOT DISTINCT FROM parent.business_id
     AND child.previous_hash = parent.event_hash
)
UPDATE amoeba.audit_events AS audit_event
SET append_sequence = audit_chain.append_sequence,
    hash_format = 'amoeba.audit-event/legacy-v0'
FROM audit_chain
WHERE audit_event.id = audit_chain.id
  AND (audit_event.append_sequence IS NULL OR audit_event.hash_format IS NULL);

ALTER TABLE amoeba.audit_events
    ALTER COLUMN append_sequence SET NOT NULL,
    ALTER COLUMN hash_format SET NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS audit_events_business_append_sequence_uidx
    ON amoeba.audit_events (business_id, append_sequence);

CREATE TRIGGER audit_events_immutable
    BEFORE UPDATE OR DELETE ON amoeba.audit_events
    FOR EACH ROW EXECUTE FUNCTION amoeba.reject_row_mutation();
