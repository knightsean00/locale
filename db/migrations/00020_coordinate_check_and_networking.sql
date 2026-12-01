-- +goose Up
INSERT INTO tag (slug, label, kind) VALUES ('networking', 'Networking and business', 'category');

-- Outcome of corroborating a source's stated venue coordinate against a
-- uniquely-named venue row and the geocoded stated address (see
-- seed.coordinate_audit). Written by a seed step, read offline by projection:
-- a row with outcome 'use_venue' replaces the stated point with corrected_geog,
-- provided the source still states the point recorded in stated_geog.
CREATE TABLE venue_coordinate_check (
  source_id        bigint NOT NULL REFERENCES source(id) ON DELETE CASCADE,
  source_venue_key text   NOT NULL,
  venue_name       text   NOT NULL,
  stated_geog      geography(Point,4326) NOT NULL,
  venue_id         bigint REFERENCES venue(id) ON DELETE SET NULL,
  outcome          text   NOT NULL CHECK (outcome IN
                     ('use_venue', 'keep_source', 'disagree', 'no_address', 'ambiguous_name')),
  corrected_geog   geography(Point,4326),
  detail           text,
  checked_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source_id, source_venue_key),
  CHECK ((outcome = 'use_venue') = (corrected_geog IS NOT NULL))
);

-- +goose Down
DROP TABLE venue_coordinate_check;
DELETE FROM tag WHERE slug = 'networking';
