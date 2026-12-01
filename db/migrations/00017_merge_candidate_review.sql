-- +goose Up
-- The dedup review list, as a view, so a
-- candidate pair can be eyeballed from psql without running the CLI:
--
--   SELECT * FROM merge_candidate_review LIMIT 20;
--
-- Stage-2 dedup runs in SHADOW MODE: it writes `merge_candidate` and merges
-- nothing. The deliverable is therefore this list, not a smaller event count,
-- and it has to be readable by a human who did not write the scorer: both
-- titles, both venues, both start times, the score and the per-signal
-- breakdown, highest score first.
--
-- Read out of `features` rather than joined back to `event`: `features` holds
-- the snapshot the pair was actually scored on, while `event` is a pure
-- projection that gets rebuilt on every recompute, so a row
-- decided last week could otherwise no longer be explained. `signals` is
-- carried through verbatim for the same reason: the contributions are what
-- make a score reviewable, and they are already per-feature in the jsonb.
CREATE VIEW merge_candidate_review AS
SELECT
    mc.id,
    mc.score,
    mc.decision,
    mc.decided_by,
    mc.decided_at,
    (mc.features -> 'available_signals')::int            AS available_signals,
    (mc.features -> 'auto_merge_eligible')::boolean      AS auto_merge_eligible,
    mc.a_event_id,
    mc.features #>> '{a,title}'                          AS a_title,
    mc.features #>> '{a,venue_name}'                     AS a_venue,
    (mc.features #>> '{a,first_start_utc}')::timestamptz AS a_first_start,
    mc.b_event_id,
    mc.features #>> '{b,title}'                          AS b_title,
    mc.features #>> '{b,venue_name}'                     AS b_venue,
    (mc.features #>> '{b,first_start_utc}')::timestamptz AS b_first_start,
    (mc.features #>> '{anchor,delta_minutes}')::numeric  AS anchor_delta_minutes,
    mc.features -> 'signals'                             AS signals,
    mc.created_at
FROM merge_candidate mc
ORDER BY mc.score DESC, mc.id;

-- Goose strips `--` to end of line even inside a string literal, so a dashed
-- aside must not share a line with the closing quote (00015 gets away with it
-- by wrapping).
COMMENT ON VIEW merge_candidate_review IS
  'Human-readable dedup candidate list. Detection only: nothing in the '
  'pipeline merges events (see locale_pipeline.dedup.merge). A score is an '
  'ordering over pairs to review, not a calibrated probability: no labelled '
  'duplicate pairs exist yet (PLAN.md 3.3).';

-- +goose Down
DROP VIEW IF EXISTS merge_candidate_review;
