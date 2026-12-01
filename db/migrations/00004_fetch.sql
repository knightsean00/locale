-- +goose Up
CREATE TYPE fetch_url_kind AS ENUM ('listing','detail','sitemap','feed','unknown');

-- Split from source_event so ONE page can yield MANY events: listicles, venue
-- /programme/ pages, PDF flyers: exactly what the LLM tier exists for.
CREATE TABLE fetched_page (
  id             bigserial PRIMARY KEY,
  source_id      bigint NOT NULL REFERENCES source(id) ON DELETE CASCADE,
  url_canonical  text NOT NULL,
  url_hash       bytea NOT NULL,

  raw_hash       bytea,   -- sha256 of raw bytes: fast "nothing changed at all" gate
  -- sha256 over normalised extracted fields, NOT page text. Page text carries
  -- "in 3 days" / "14 people viewing" / CSRF tokens and never repeats, so a raw
  -- text hash makes the skip never fire and silently 5x's cost.
  projection_hash bytea,

  raw_ref        text,    -- object-storage key
  etag           text,
  last_modified  text,
  http_status    int,
  fetched_at     timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now(),

  -- Per-source, not global: two sources may legitimately rel=canonical alike.
  UNIQUE (source_id, url_hash)
);
CREATE INDEX fetched_page_source_ix ON fetched_page (source_id, fetched_at DESC);

CREATE TABLE fetch_queue (
  id             bigserial PRIMARY KEY,
  source_id      bigint NOT NULL REFERENCES source(id) ON DELETE CASCADE,
  url            text NOT NULL,
  url_hash       bytea NOT NULL,
  url_kind       fetch_url_kind NOT NULL DEFAULT 'unknown',
  priority       int NOT NULL DEFAULT 0,
  scheduled_for  timestamptz NOT NULL DEFAULT now(),
  attempts       int NOT NULL DEFAULT 0,
  last_status    int,
  last_error     text,
  locked_by      text,
  locked_at      timestamptz,
  UNIQUE (source_id, url_hash)
);
-- Postgres IS the queue: SELECT ... FOR UPDATE SKIP LOCKED.
CREATE INDEX fetch_queue_ready_ix ON fetch_queue (scheduled_for, priority DESC)
  WHERE locked_by IS NULL;

-- +goose Down
DROP TABLE fetch_queue;
DROP TABLE fetched_page;
DROP TYPE fetch_url_kind;
