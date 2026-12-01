-- +goose Up
-- The harvest area whose run first observed a row, replacing the
-- raw_payload->>'_city_id' stamp (last-writer-wins, unindexed). Set on insert;
-- a later run for another area does not change it. It does not say which map
-- an event appears on: projection decides that from the venue point.
ALTER TABLE source_event ADD COLUMN city_id bigint REFERENCES city(id);

UPDATE source_event SET city_id = (raw_payload->>'_city_id')::bigint
WHERE raw_payload->>'_city_id' ~ '^[0-9]+$'
  AND EXISTS (SELECT 1 FROM city c WHERE c.id = (raw_payload->>'_city_id')::bigint);

CREATE INDEX source_event_live_city_ix ON source_event (source_id, city_id)
  WHERE status <> 'delisted';

-- +goose Down
DROP INDEX source_event_live_city_ix;
ALTER TABLE source_event DROP COLUMN city_id;
