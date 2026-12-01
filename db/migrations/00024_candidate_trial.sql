-- +goose Up
-- Trial extract and primary-source test for a candidate site (PLAN.md 5.3.1,
-- steps 3 and 4). These rows are never source_event rows and never reach the
-- map: they only decide whether a site is worth crawling.
CREATE TABLE candidate_trial (
  site_id          bigint PRIMARY KEY REFERENCES candidate_site(id) ON DELETE CASCADE,
  trialled_at      timestamptz NOT NULL DEFAULT now(),
  -- events=found future events, no_events=read the pages and found none,
  -- llm_unavailable=needed the local model and it was not reachable,
  -- error=nothing could be read.
  outcome          text NOT NULL CHECK (outcome IN ('events', 'no_events', 'llm_unavailable', 'error')),
  -- ics, jsonld or llm_listing; NULL when nothing was found.
  method           text,
  requests         integer NOT NULL DEFAULT 0,
  events_found     integer NOT NULL DEFAULT 0,
  primary_only     integer NOT NULL DEFAULT 0,
  matched          integer NOT NULL DEFAULT 0,
  matched_sources  text[] NOT NULL DEFAULT '{}',
  -- Share of the model's proposed events that survived the guards; NULL off the LLM path.
  confidence       numeric,
  pages            jsonb NOT NULL DEFAULT '[]'::jsonb,
  error            text
);

CREATE TABLE candidate_trial_event (
  id            bigserial PRIMARY KEY,
  site_id       bigint NOT NULL REFERENCES candidate_site(id) ON DELETE CASCADE,
  title         text NOT NULL,
  starts_local  timestamp NOT NULL,
  date_only     boolean NOT NULL,
  -- The page printed no year, so it was taken as the next future occurrence.
  year_inferred boolean NOT NULL DEFAULT false,
  url           text,
  venue_name    text,
  method        text NOT NULL,
  primary_only  boolean NOT NULL,
  -- [{event_id, title, score, sources}] for the held events it matched.
  matches       jsonb NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX candidate_trial_event_site_ix ON candidate_trial_event (site_id);

ALTER TABLE candidate_site
  ADD COLUMN decision_reason text,
  ADD COLUMN spot_check boolean NOT NULL DEFAULT false;

COMMENT ON COLUMN candidate_site.decision_reason IS
  'Why the auto rule decided, or why it left the site undecided.';
COMMENT ON COLUMN candidate_site.spot_check IS
  'An auto-approved site sampled for a human to audit the rule.';

-- +goose Down
ALTER TABLE candidate_site DROP COLUMN spot_check, DROP COLUMN decision_reason;
DROP TABLE candidate_trial_event;
DROP TABLE candidate_trial;
