-- Let the Supabase owner enter `amoeba_worker`, as 0022 lets it enter
-- `amoeba_app`. Gmail push, the scheduled sweeps, the task runner and the job
-- heartbeat all run under `SET LOCAL ROLE amoeba_worker`; on Supabase the app
-- logs in as `postgres`, which is not a superuser, so without this every one of
-- them fails with "permission denied to set role". SET TRUE lets the owner take
-- the role on purpose; INHERIT FALSE keeps its privileges out of every other
-- statement.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN
        EXECUTE
            'GRANT amoeba_worker TO postgres WITH INHERIT FALSE, SET TRUE';
    END IF;
END
$$;
