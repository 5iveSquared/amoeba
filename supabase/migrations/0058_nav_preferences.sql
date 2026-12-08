SET search_path = amoeba, extensions, public;

-- The sidebar's arrangement belongs to the person, not to the browser.
--
-- It was kept in localStorage, which rendered instantly but meant a second
-- browser — or a cleared store — knew nothing about it. The workspace payload
-- is already fetched on load, so the preference can ride along in it and cost
-- no extra round trip, while the browser copy stays as a first-paint cache.
--
-- One column, not a table: this is a single small document owned by one row,
-- read on every workspace load and written only when a person rearranges
-- their own sidebar.
--
--   {"order": [{"view": "home", "group": "Core"}, …],
--    "collapsed": ["Books", "Tax"]}
--
-- It is a *preference*, never a permission: nothing about what a person may
-- see or do is decided by it. A view listed here that no longer exists is
-- dropped when the sidebar merges it, and a view missing from it keeps its
-- default placement, so shipping a new screen never hides it.
ALTER TABLE amoeba.user_profiles
    ADD COLUMN IF NOT EXISTS nav_preferences jsonb;

-- Shape, not content: the application validates the entries themselves (and
-- caps how many), but an object is the only thing worth storing here.
ALTER TABLE amoeba.user_profiles
    DROP CONSTRAINT IF EXISTS user_profiles_nav_preferences_object_ck;
ALTER TABLE amoeba.user_profiles
    ADD CONSTRAINT user_profiles_nav_preferences_object_ck
    CHECK (nav_preferences IS NULL OR jsonb_typeof(nav_preferences) = 'object');
