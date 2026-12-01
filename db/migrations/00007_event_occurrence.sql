-- +goose Up
-- THE addressable unit. A scalar start time makes multi-day runs invisible to
-- date filters: a Sep-Jan exhibition would only ever appear on its opening day.
-- Every date query is range overlap, never BETWEEN.
--
-- venue_id and geog live HERE, not on event, because a festival can occupy a
-- different venue each day and an event can be relocated. It also allows the
-- single hot index gist(geog, span) that the map + isochrone path depends on.
CREATE TABLE event_occurrence (
  id             bigserial PRIMARY KEY,
  event_id       bigint NOT NULL REFERENCES event(id) ON DELETE CASCADE,
  venue_id       bigint REFERENCES venue(id) ON DELETE SET NULL,
  geog           geography(Point,4326),          -- NULL only for purely-online

  starts_at_utc  timestamptz NOT NULL,
  ends_at_utc    timestamptz,                    -- OBSERVED end
  ends_at_estimated timestamptz,                 -- per-category default; overlap only
  span           tstzrange GENERATED ALWAYS AS (
                   tstzrange(starts_at_utc,
                     coalesce(ends_at_utc, ends_at_estimated, starts_at_utc), '[]')
                 ) STORED,

  -- Local time is a first-class fact: "doors 8pm" is local, and BST/GMT
  -- transitions silently shift UTC-only events by an hour.
  starts_local   timestamp NOT NULL,
  local_date     date GENERATED ALWAYS AS (starts_local::date) STORED,
  tz             text NOT NULL DEFAULT 'Europe/London',

  -- Day-precision must never be stored as 00:00 in starts_at_utc: users get
  -- shown "midnight", and it lands 19.5h from a 19:30 gig, outside every
  -- blocking window, so those pairs never even reach the scorer.
  time_precision time_precision NOT NULL DEFAULT 'exact',

  room           text,
  is_sold_out    boolean NOT NULL DEFAULT false,
  is_cancelled   boolean NOT NULL DEFAULT false,

  created_at     timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_at_utc IS NULL OR ends_at_utc >= starts_at_utc)
);

CREATE INDEX occ_span_gix      ON event_occurrence USING gist (span);
CREATE INDEX occ_geog_span_gix ON event_occurrence USING gist (geog, span);  -- the hot path
CREATE INDEX occ_event_ix      ON event_occurrence (event_id);
CREATE INDEX occ_local_date_ix ON event_occurrence (local_date);
CREATE INDEX occ_venue_ix      ON event_occurrence (venue_id) WHERE venue_id IS NOT NULL;

-- +goose Down
DROP TABLE event_occurrence;
