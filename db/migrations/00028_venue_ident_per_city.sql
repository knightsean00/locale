-- +goose Up
-- Venue identity is per city: the same name with no postcode in two cities is
-- two venues. city_id is nullable, so coalesce it as postcode already is;
-- venues with no city still collide with each other as before.
DROP INDEX venue_ident_uix;
CREATE UNIQUE INDEX venue_ident_uix
  ON venue (coalesce(city_id, 0), name_norm, coalesce(postcode_norm, ''));

-- +goose Down
DROP INDEX venue_ident_uix;
CREATE UNIQUE INDEX venue_ident_uix ON venue (name_norm, coalesce(postcode_norm, ''));
