SET search_path = amoeba, extensions, public;

-- Provenance for model-produced inbox rows.
--
-- `email_inbox_items` records what the classifier concluded but nothing about
-- how it concluded it. That is a gap specific to this table: every value in
-- `classification`, `extracted_amount`, `extracted_vendor` and
-- `extracted_due_date` is a model's reading of an email written by someone
-- outside the business, and a human is asked to approve those values into a
-- payable. When a drafted bill looks wrong, the reviewer currently has no way
-- to tell a misreading from a prompt injection from a model change — the
-- evidence was discarded the moment the row was written.
--
-- `classifier_model` records which model id produced the row, so a regression
-- can be attributed to a specific version rather than guessed at.
-- `classifier_raw` keeps the response verbatim (bounded by the service at 4k
-- characters), which is the only artefact that shows an injection attempt for
-- what it was.
--
-- `classified_at` is separate from `created_at` on purpose: a manual sync
-- re-classifies rows whose extraction was incomplete, so "when was this row
-- first seen" and "when did a model last speak about it" are different
-- questions. The manual scan uses the second one to stop re-asking about the
-- same message on every sync.
ALTER TABLE amoeba.email_inbox_items
    ADD COLUMN IF NOT EXISTS classifier_model text,
    ADD COLUMN IF NOT EXISTS classifier_raw jsonb,
    ADD COLUMN IF NOT EXISTS classified_at timestamptz;

COMMENT ON COLUMN amoeba.email_inbox_items.classifier_model IS
    'Pinned model id that produced this classification.';
COMMENT ON COLUMN amoeba.email_inbox_items.classifier_raw IS
    'Verbatim model response, as {"response": text}. Untrusted; for audit only.';
COMMENT ON COLUMN amoeba.email_inbox_items.classified_at IS
    'When a model last classified this row. Distinct from created_at.';

-- Backfill so the re-classification window has a defined starting point for
-- rows written before this migration. Their model id is genuinely unknown and
-- stays NULL rather than being guessed at; `created_at` is the best available
-- lower bound for when they were classified.
UPDATE amoeba.email_inbox_items
SET classified_at = created_at
WHERE classified_at IS NULL
  AND classification IS NOT NULL;
