-- +goose Up
CREATE TYPE attendance_mode AS ENUM ('offline','online','mixed');
CREATE TYPE event_status    AS ENUM ('scheduled','cancelled','postponed');
CREATE TYPE price_state     AS ENUM ('known','unknown','free');
CREATE TYPE duration_kind   AS ENUM ('point','run','open_ended');
CREATE TYPE time_precision  AS ENUM ('exact','hour','day');

CREATE TABLE series (
  id          bigserial PRIMARY KEY,
  title       text NOT NULL,
  venue_id    bigint REFERENCES venue(id) ON DELETE SET NULL,
  rrule       text,
  confidence  numeric CHECK (confidence BETWEEN 0 AND 1),
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- PURE PROJECTION of event_source_link + source_event.payload + event_override.
-- Never write here directly: call recompute_event(). This is what makes merges
-- reversible and re-crawls idempotent.
CREATE TABLE event (
  id            bigserial PRIMARY KEY,
  series_id     bigint REFERENCES series(id) ON DELETE SET NULL,

  title         text NOT NULL,
  title_norm    text GENERATED ALWAYS AS (norm_title(title)) STORED,
  description_snippet text,   -- snippet + link back, never the full description
  summary       text,

  attendance_mode attendance_mode NOT NULL DEFAULT 'offline',
  online_url    text,
  duration_kind duration_kind NOT NULL DEFAULT 'point',

  -- price_state, never a boolean: offers.lowPrice="0" routinely means waitlist,
  -- guestlist, or "not published". A bool poisons the ?free= filter.
  price_state   price_state NOT NULL DEFAULT 'unknown',
  price_min     numeric(10,2) CHECK (price_min >= 0),
  price_max     numeric(10,2) CHECK (price_max >= 0),
  currency      char(3) NOT NULL DEFAULT 'GBP',

  ticket_url    text,
  primary_url   text,
  image_url     text,

  age_min       int CHECK (age_min BETWEEN 0 AND 99),
  restrictions  text[] NOT NULL DEFAULT '{}',
  capacity      int,

  status        event_status NOT NULL DEFAULT 'scheduled',

  -- Three separately-validatable numbers instead of a single `confidence`.
  corroboration    int NOT NULL DEFAULT 1,   -- count of distinct sources; NOT a probability
  max_source_tier  int NOT NULL DEFAULT 3,
  last_confirmed_at timestamptz,
  quality_score    numeric CHECK (quality_score BETWEEN 0 AND 1),

  search_tsv    tsvector GENERATED ALWAYS AS (
                  to_tsvector('english', coalesce(title,'') || ' ' || coalesce(summary,''))
                ) STORED,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),

  CHECK (price_max IS NULL OR price_min IS NULL OR price_max >= price_min),
  CHECK ((attendance_mode = 'online') = (online_url IS NOT NULL AND online_url <> '') OR attendance_mode = 'mixed')
);
CREATE INDEX event_tsv_gix   ON event USING gin (search_tsv);
CREATE INDEX event_title_tgix ON event USING gin (title_norm gin_trgm_ops);
CREATE INDEX event_series_ix ON event (series_id) WHERE series_id IS NOT NULL;

-- +goose Down
DROP TABLE event;
DROP TABLE series;
DROP TYPE time_precision;
DROP TYPE duration_kind;
DROP TYPE price_state;
DROP TYPE event_status;
DROP TYPE attendance_mode;
