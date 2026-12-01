-- +goose Up
ALTER TABLE venue
  ADD COLUMN website    text,
  -- OS AddressBase UPRN: a stable national property id. Non-unique because one
  -- building (e.g. a leisure centre) can host several distinct venue rows.
  ADD COLUMN uprn       text,
  ADD COLUMN borough    text,
  -- Normalised GLA typology (theatre, cinema, museum, ...). Feeds tag priors.
  ADD COLUMN venue_type text;

CREATE INDEX venue_uprn_ix ON venue (uprn) WHERE uprn IS NOT NULL;

-- +goose Down
DROP INDEX venue_uprn_ix;
ALTER TABLE venue
  DROP COLUMN website,
  DROP COLUMN uprn,
  DROP COLUMN borough,
  DROP COLUMN venue_type;
