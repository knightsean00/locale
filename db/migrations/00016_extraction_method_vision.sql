-- +goose NO TRANSACTION
-- `ALTER TYPE ... ADD VALUE` cannot run inside a transaction in Postgres, so
-- this whole migration (both directions) is exempted from goose's default
-- transaction wrapping.
--
-- `llm_vision` marks a source_event as extracted from the vision path (PDF
-- page/image with no usable text layer),
-- distinct from `llm_local`/`llm_hosted` so downstream can treat it as
-- lower trust (see `extract.llm.VISION_EXTRACTION_CONFIDENCE`).
-- +goose Up
ALTER TYPE extraction_method ADD VALUE 'llm_vision';

-- +goose Down
-- Postgres has no `ALTER TYPE ... DROP VALUE`, so reverting means recreating
-- the enum without the value. Safe only while no row uses 'llm_vision'
-- (i.e. no vision-path rows have been written).
ALTER TYPE extraction_method RENAME TO extraction_method_old;

CREATE TYPE extraction_method AS ENUM
  ('api','feed','ical','jsonld','microdata','adapter','llm_local','llm_hosted','manual');

ALTER TABLE source_event
  ALTER COLUMN extraction_method TYPE extraction_method
  USING extraction_method::text::extraction_method;

DROP TYPE extraction_method_old;
