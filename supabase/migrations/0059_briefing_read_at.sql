SET search_path = amoeba, extensions, public;

-- A reload is the same visit, not a new one.
--
-- The briefing's "since you last looked" window starts at `last_seen_at`, and
-- reading the briefing moved it to now. So refreshing the home screen — to
-- look at something again, or just switching back to the tab — emptied the
-- list you were reading: the window became "since a second ago".
--
-- Two timestamps say what one could not:
--
--   last_seen_at      where the window starts — only moves when a visit ends
--   briefing_read_at  when the briefing was last read — moves every time
--
-- Within the returning-visit window (see `services/briefing.py`) a read is a
-- continuation: `briefing_read_at` moves, `last_seen_at` does not, and the
-- same window is shown again. After it, the visit is over and `last_seen_at`
-- catches up, so coming back tomorrow covers everything since today.
ALTER TABLE amoeba.user_profiles
    ADD COLUMN IF NOT EXISTS briefing_read_at timestamptz;
