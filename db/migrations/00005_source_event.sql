-- +goose Up
CREATE TYPE extraction_method AS ENUM
  ('api','feed','ical','jsonld','microdata','adapter','llm_local','llm_hosted','manual');
CREATE TYPE observation_status AS ENUM ('active','cancelled','delisted','rejected');

-- One observation of one event from one page. IMMUTABLE once written;
-- re-parsing writes a new row. This is what makes unmerge possible.
CREATE TABLE source_event (
  id               bigserial PRIMARY KEY,
  page_id          bigint NOT NULL REFERENCES fetched_page(id) ON DELETE CASCADE,

  -- Content-derived, so it survives a listicle being reordered. A positional
  -- key (url#3) would mint fresh duplicates on every crawl.
  within_page_key  bytea NOT NULL,
  source_native_id text,

  payload          jsonb NOT NULL,
  extraction_method extraction_method NOT NULL,
  model_id         text,
  prompt_version   text,
  parse_cost_usd   numeric(10,6) NOT NULL DEFAULT 0,

  -- P(parsed fields match the page). Calibrated and validatable against the
  -- golden set; NOT P(the event happens), which is not well-posed.
  extraction_confidence numeric CHECK (extraction_confidence BETWEEN 0 AND 1),

  status           observation_status NOT NULL DEFAULT 'active',
  first_seen_at    timestamptz NOT NULL DEFAULT now(),
  last_seen_at     timestamptz NOT NULL DEFAULT now(),
  disappeared_at   timestamptz,

  UNIQUE (page_id, within_page_key)
);
CREATE INDEX source_event_page_ix   ON source_event (page_id);
CREATE INDEX source_event_native_ix ON source_event (source_native_id)
  WHERE source_native_id IS NOT NULL;

COMMENT ON COLUMN source_event.status IS
  'delisted != cancelled: a 404 is usually a slug change, so it decays '
  'confidence rather than marking the event cancelled (PLAN.md 1.2).';

-- +goose Down
DROP TABLE source_event;
DROP TYPE observation_status;
DROP TYPE extraction_method;
