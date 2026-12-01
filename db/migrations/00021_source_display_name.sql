-- +goose Up
-- Short public name of a source, set from its YAML (`display_name`). The
-- API shows it in `sources[].name`; a source without one falls back to `name`.
ALTER TABLE source ADD COLUMN display_name text;

CREATE OR REPLACE VIEW read_live_link AS
SELECT
  k.event_id,
  k.is_primary,
  k.source_event_id,
  k.source_id,
  COALESCE(s.display_name, s.name) AS source_name,
  s.tier AS source_tier,
  (SELECT u FROM (VALUES
      (se.raw_payload ->> 'url'),
      (se.payload ->> 'ticket_url')
    ) AS c(u)
    WHERE u ~* '^https?://[^[:space:]]+$'
      AND u !~* 'apikey|api_key|[?&]key=|/discovery/v[0-9]+/'
    LIMIT 1) AS url,
  NULLIF(btrim(COALESCE(se.payload ->> 'description', se.raw_payload ->> 'description')), '') AS description,
  NULLIF(btrim(COALESCE(se.payload ->> 'venue_name', se.raw_payload #>> '{location,name}')), '') AS venue_name,
  NULLIF(btrim(COALESCE(
    se.payload ->> 'address',
    concat_ws(', ', se.raw_payload #>> '{location,address,streetAddress}', se.raw_payload #>> '{location,address,postalCode}')
  )), '') AS venue_address,
  k.source_rank
FROM (
  SELECT
    l.event_id,
    l.is_primary,
    l.source_event_id,
    x.source_id,
    row_number() OVER (
      PARTITION BY l.event_id, x.source_id
      ORDER BY l.is_primary DESC, l.source_event_id
    ) AS source_rank
  FROM event_source_link l
  JOIN source_event x ON x.id = l.source_event_id AND x.status <> 'delisted'
) k
JOIN source_event se ON se.id = k.source_event_id
JOIN source s ON s.id = k.source_id
WHERE k.source_rank <= 2;

-- +goose Down
CREATE OR REPLACE VIEW read_live_link AS
SELECT
  k.event_id,
  k.is_primary,
  k.source_event_id,
  k.source_id,
  s.name AS source_name,
  s.tier AS source_tier,
  (SELECT u FROM (VALUES
      (se.raw_payload ->> 'url'),
      (se.payload ->> 'ticket_url')
    ) AS c(u)
    WHERE u ~* '^https?://[^[:space:]]+$'
      AND u !~* 'apikey|api_key|[?&]key=|/discovery/v[0-9]+/'
    LIMIT 1) AS url,
  NULLIF(btrim(COALESCE(se.payload ->> 'description', se.raw_payload ->> 'description')), '') AS description,
  NULLIF(btrim(COALESCE(se.payload ->> 'venue_name', se.raw_payload #>> '{location,name}')), '') AS venue_name,
  NULLIF(btrim(COALESCE(
    se.payload ->> 'address',
    concat_ws(', ', se.raw_payload #>> '{location,address,streetAddress}', se.raw_payload #>> '{location,address,postalCode}')
  )), '') AS venue_address,
  k.source_rank
FROM (
  SELECT
    l.event_id,
    l.is_primary,
    l.source_event_id,
    x.source_id,
    row_number() OVER (
      PARTITION BY l.event_id, x.source_id
      ORDER BY l.is_primary DESC, l.source_event_id
    ) AS source_rank
  FROM event_source_link l
  JOIN source_event x ON x.id = l.source_event_id AND x.status <> 'delisted'
) k
JOIN source_event se ON se.id = k.source_event_id
JOIN source s ON s.id = k.source_id
WHERE k.source_rank <= 2;

ALTER TABLE source DROP COLUMN display_name;
