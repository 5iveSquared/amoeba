SET search_path = amoeba, extensions, public;

-- The Claude connector can now change the books (D2 (d), 2026-10-29).
--
-- Writes register at `medium`. Every connector agent created before this was
-- created at the old `low` ceiling, which would refuse them all, so existing
-- rows are raised once, here. Once only, and only from `low`: after this a
-- person who sets the ceiling back to `low` has made the connector read-only
-- for their business on purpose, and the application never raises it again.
-- (New grants arrive through `ensure_system_agents`, which only inserts, so a
-- grant someone switched off stays off.)
UPDATE amoeba.agents
SET risk_ceiling = 'medium'
WHERE agent_key = 'claude_connector'
  AND risk_ceiling = 'low';

-- Briefing alerts a person chose to stop seeing.
--
-- One small document per person, like `nav_preferences`: read on every
-- briefing, written only when someone dismisses something.
--
--   {"<item id>": {"fingerprint": "…", "dismissed_at": "…"}, …}
--
-- The item id already names the business, and the fingerprint is what the
-- alert said when it was dismissed: an alert that changes — another bill goes
-- overdue, the amount moves — no longer matches and comes back. Hiding is all
-- it does; nothing about the underlying record changes.
ALTER TABLE amoeba.user_profiles
    ADD COLUMN IF NOT EXISTS briefing_dismissals jsonb;

ALTER TABLE amoeba.user_profiles
    DROP CONSTRAINT IF EXISTS user_profiles_briefing_dismissals_object_ck;
ALTER TABLE amoeba.user_profiles
    ADD CONSTRAINT user_profiles_briefing_dismissals_object_ck
    CHECK (briefing_dismissals IS NULL OR jsonb_typeof(briefing_dismissals) = 'object');
