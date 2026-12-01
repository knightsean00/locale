-- +goose Up
-- Locale is generic multi-city; London is the first row, not a hardcoded
-- fact. City identity (name, country, tz, boundary) is data, seeded from OpenStreetMap (see seed/city.py).
CREATE TABLE city (
  id              bigserial PRIMARY KEY,
  slug            text NOT NULL UNIQUE,
  name            text NOT NULL,
  country         char(2) NOT NULL,
  tz              text NOT NULL,
  -- Provenance for `boundary`: which OSM relation it was built from, so a
  -- re-seed can be diffed against the source instead of trusted blindly.
  osm_relation_id bigint,
  boundary        geography(MultiPolygon,4326) NOT NULL,
  centroid        geography(Point,4326) NOT NULL,
  enabled         boolean NOT NULL DEFAULT true,
  created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX city_boundary_gix ON city USING gist (boundary);

ALTER TABLE venue ADD COLUMN city_id bigint REFERENCES city(id);
CREATE INDEX venue_city_ix ON venue (city_id) WHERE city_id IS NOT NULL;

-- Baking 'London'/'GB'/'Europe/London' in as column defaults is the exact
-- thing that makes a "generic multi-city" service quietly single-city.
-- Dropping a default does not touch existing rows; callers
-- must now be explicit, sourced from the city row (see seed/city.py).
ALTER TABLE venue ALTER COLUMN city DROP DEFAULT;
ALTER TABLE venue ALTER COLUMN country DROP DEFAULT;
ALTER TABLE venue ALTER COLUMN tz DROP DEFAULT;
ALTER TABLE event_occurrence ALTER COLUMN tz DROP DEFAULT;

-- +goose Down
ALTER TABLE event_occurrence ALTER COLUMN tz SET DEFAULT 'Europe/London';
ALTER TABLE venue ALTER COLUMN tz SET DEFAULT 'Europe/London';
ALTER TABLE venue ALTER COLUMN country SET DEFAULT 'GB';
ALTER TABLE venue ALTER COLUMN city SET DEFAULT 'London';

DROP INDEX venue_city_ix;
ALTER TABLE venue DROP COLUMN city_id;

DROP INDEX city_boundary_gix;
DROP TABLE city;
