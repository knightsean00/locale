-- +goose Up
-- OpenStreetMap element (node/123, way/456, relation/789) a venue was seeded from
-- (seed/osm_venues.py): the key that makes re-seeding an upsert. OSM ids are
-- global, so one index covers every city.
ALTER TABLE venue ADD COLUMN osm_ref text;
CREATE UNIQUE INDEX venue_osm_ref_uix ON venue (osm_ref) WHERE osm_ref IS NOT NULL;

-- +goose Down
DROP INDEX venue_osm_ref_uix;
ALTER TABLE venue DROP COLUMN osm_ref;
