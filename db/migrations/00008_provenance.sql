-- +goose Up
CREATE TYPE match_method    AS ENUM ('exact_id','url','scored','manual');
CREATE TYPE review_decision AS ENUM ('pending','merge','split','reject');

-- The merge lives here, not in a destructive column update.
CREATE TABLE event_source_link (
  event_id        bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE,
  source_event_id bigint NOT NULL REFERENCES source_event(id) ON DELETE CASCADE,
  is_primary      boolean NOT NULL DEFAULT false,
  match_score     numeric CHECK (match_score BETWEEN 0 AND 1),
  match_method    match_method NOT NULL,
  linked_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (event_id, source_event_id)
);
CREATE INDEX esl_source_event_ix ON event_source_link (source_event_id);
CREATE UNIQUE INDEX esl_one_primary_uix ON event_source_link (event_id) WHERE is_primary;

-- Human edits. Always win over recomputation, so a hand-fixed title is not
-- silently reverted by the next re-crawl.
CREATE TABLE event_override (
  id         bigserial PRIMARY KEY,
  event_id   bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE,
  field      text NOT NULL,
  value      jsonb,
  actor      text NOT NULL,
  reason     text,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (event_id, field)
);

-- So unmerging doesn't break permalinks, saved searches or shared links.
-- GET /v1/events/:id 301s through this.
CREATE TABLE event_alias (
  old_id     bigint PRIMARY KEY,
  new_id     bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE,
  reason     text,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (old_id <> new_id)
);

CREATE TABLE event_merge_log (
  id          bigserial PRIMARY KEY,
  survivor_id bigint NOT NULL,
  loser_id    bigint NOT NULL,
  action      text NOT NULL CHECK (action IN ('merge','split')),
  score       numeric,
  features    jsonb,
  actor       text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE merge_candidate (
  id          bigserial PRIMARY KEY,
  a_event_id  bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE,
  b_event_id  bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE,
  score       numeric NOT NULL,
  features    jsonb NOT NULL,          -- per-signal contributions, for explainability
  decision    review_decision NOT NULL DEFAULT 'pending',
  decided_by  text,
  decided_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CHECK (a_event_id < b_event_id)      -- canonical ordering: one row per pair
);
CREATE UNIQUE INDEX merge_candidate_pair_uix ON merge_candidate (a_event_id, b_event_id);
CREATE INDEX merge_candidate_pending_ix ON merge_candidate (score DESC)
  WHERE decision = 'pending';

-- +goose Down
DROP TABLE merge_candidate;
DROP TABLE event_merge_log;
DROP TABLE event_alias;
DROP TABLE event_override;
DROP TABLE event_source_link;
DROP TYPE review_decision;
DROP TYPE match_method;
