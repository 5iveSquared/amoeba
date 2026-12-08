SET search_path = amoeba, extensions, public;

-- Ask Amoeba conversations (docs/features/agent-runtime.md, "Ask Amoeba").
--
-- No new table. Each turn of a conversation is an `agent_runs` row for the
-- `ask_amoeba` agent, and the run's input already records who asked
-- (`acting_user_id`) and, for Ask, which conversation it belongs to
-- (`request.conversation_id`). Keeping turns as runs means a question and its
-- answer carry the same trace, cost and budget accounting as every other agent
-- run, with no second copy to drift from it.
--
-- `agent_runs` is already a tenant table: RLS (0019) limits every read to
-- `app.business_id`, and 0052 restates amoeba_app's and amoeba_worker's
-- SELECT/INSERT/UPDATE. Which *person* may read a conversation is decided in
-- the query (`acting_user_id` must be the caller), on top of that.
--
-- What was missing is a way to find a conversation's turns without scanning
-- the business's runs. The index covers exactly the lookup the API makes:
-- business, conversation, asker — and only rows that belong to a conversation.
CREATE INDEX IF NOT EXISTS agent_runs_ask_conversation_idx
    ON amoeba.agent_runs (
        business_id,
        (input #>> '{request,conversation_id}'),
        (input ->> 'acting_user_id'),
        created_at
    )
    WHERE input #>> '{request,conversation_id}' IS NOT NULL;
