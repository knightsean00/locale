-- +goose Up
CREATE TABLE venue (
  id                bigserial PRIMARY KEY,
  name              text NOT NULL,
  name_norm         text GENERATED ALWAYS AS (norm_title(name)) STORED,
  aliases           text[] NOT NULL DEFAULT '{}',
  address           text,
  postcode          text,
  postcode_norm     text GENERATED ALWAYS AS (norm_postcode(postcode)) STORED,
  city              text NOT NULL DEFAULT 'London',
  country           char(2) NOT NULL DEFAULT 'GB',

  geog              geography(Point,4326) NOT NULL,
  -- Large sites need a wider merge radius: postcode centroid vs entrance vs OSM
  -- polygon centroid spans >1km at Ally Pally / ExCeL.
  match_radius_m    int NOT NULL DEFAULT 750 CHECK (match_radius_m BETWEEN 100 AND 5000),

  tz                text NOT NULL DEFAULT 'Europe/London',
  geocode_source    text,
  geocode_confidence numeric CHECK (geocode_confidence BETWEEN 0 AND 1),
  geocoded_at       timestamptz,
  created_at        timestamptz NOT NULL DEFAULT now()
);

-- NULL-safe uniqueness: JSON-LD often gives only addressLocality:"London", and
-- NULLs are distinct in Postgres, so a plain UNIQUE silently allows one venue
-- row per source and the 0.25-weight venue signal never fires.
CREATE UNIQUE INDEX venue_ident_uix ON venue (name_norm, coalesce(postcode_norm, ''));
CREATE INDEX venue_geog_gix  ON venue USING gist (geog);
CREATE INDEX venue_name_tgix ON venue USING gin (name_norm gin_trgm_ops);

-- +goose Down
DROP TABLE venue;
