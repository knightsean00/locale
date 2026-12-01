-- +goose Up
-- `event`'s own DDL comment calls it a "PURE PROJECTION of ... source_event.payload
-- ...". That is only true if `payload` means the same thing for every source, and it
-- didn't: `api` stored the raw schema.org RPDE item, `ical` an adapter-private dict.
-- `payload` becomes the normalised EventCandidate/Abstain
-- (model_dump(mode="json")), the cross-source contract the projection reads.
-- `raw_payload` keeps the source-shaped record so a re-parse is never irreversible:
-- source_event rows are immutable observations (that immutability is what makes
-- unmerge possible) and fetched_page stores only a hash, not the body.
ALTER TABLE source_event ADD COLUMN raw_payload jsonb;

COMMENT ON COLUMN source_event.payload IS
  'Normalised EventCandidate (or Abstain), model_dump(mode="json"). The only '
  'thing the event/event_occurrence projection reads -- never a source-shaped '
  'record (DECISIONS.md D19).';
COMMENT ON COLUMN source_event.raw_payload IS
  'Source-shaped record as received by the adapter (the RPDE item, the VEVENT '
  'block, ...). Kept so re-parsing is never irreversible; the projection never '
  'reads this column (D19).';

-- +goose Down
ALTER TABLE source_event DROP COLUMN raw_payload;
