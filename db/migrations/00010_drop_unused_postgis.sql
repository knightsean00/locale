-- +goose Up
-- postgis/postgis:16-3.4's initdb script auto-creates tiger_geocoder and
-- topology alongside postgis. Neither is used by this project and neither
-- exists on Supabase, so drop them to keep the dev fixture matching prod.
-- Order matters: tiger_geocoder depends on fuzzystrmatch and postgis.
DROP EXTENSION IF EXISTS postgis_tiger_geocoder;
DROP EXTENSION IF EXISTS fuzzystrmatch;
DROP EXTENSION IF EXISTS postgis_topology;

-- +goose Down
-- Not recreated: nothing in this project depends on tiger geocoding or
-- topology, so there is no state worth restoring.
