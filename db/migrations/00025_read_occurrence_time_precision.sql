-- +goose Up
-- The API needs to know when a start time is only a date (time_precision 'day')
-- so clients do not show the placeholder local_time. Appended last: CREATE OR
-- REPLACE VIEW can only add columns at the end.
CREATE OR REPLACE VIEW read_occurrence AS
SELECT
  o.id AS occurrence_id,
  o.event_id,
  o.venue_id,
  o.geog,
  ST_Y(o.geog::geometry) AS lat,
  ST_X(o.geog::geometry) AS lon,
  o.starts_at_utc,
  o.ends_at_utc,
  o.starts_local,
  o.local_date,
  o.starts_local::time AS local_time,
  o.tz,
  o.is_cancelled,
  e.title,
  e.status AS event_status,
  e.attendance_mode,
  e.price_state,
  e.price_min,
  e.price_max,
  e.currency,
  v.name AS venue_name,
  NULLIF(btrim(concat_ws(', ', v.address, v.postcode)), '') AS venue_address,
  o.time_precision
FROM event_occurrence o
JOIN event e ON e.id = o.event_id
LEFT JOIN venue v ON v.id = o.venue_id
WHERE o.geog IS NOT NULL
  AND o.starts_at_utc >= now()
  AND o.event_id NOT IN (
    SELECT l.event_id
    FROM source_event d
    JOIN event_source_link l ON l.source_event_id = d.id
    WHERE d.status = 'delisted'
      AND NOT EXISTS (
        SELECT 1 FROM event_source_link l2
        JOIN source_event s2 ON s2.id = l2.source_event_id AND s2.status <> 'delisted'
        WHERE l2.event_id = l.event_id
      )
  );

-- +goose Down
DROP VIEW read_occurrence;
CREATE VIEW read_occurrence AS
SELECT
  o.id AS occurrence_id,
  o.event_id,
  o.venue_id,
  o.geog,
  ST_Y(o.geog::geometry) AS lat,
  ST_X(o.geog::geometry) AS lon,
  o.starts_at_utc,
  o.ends_at_utc,
  o.starts_local,
  o.local_date,
  o.starts_local::time AS local_time,
  o.tz,
  o.is_cancelled,
  e.title,
  e.status AS event_status,
  e.attendance_mode,
  e.price_state,
  e.price_min,
  e.price_max,
  e.currency,
  v.name AS venue_name,
  NULLIF(btrim(concat_ws(', ', v.address, v.postcode)), '') AS venue_address
FROM event_occurrence o
JOIN event e ON e.id = o.event_id
LEFT JOIN venue v ON v.id = o.venue_id
WHERE o.geog IS NOT NULL
  AND o.starts_at_utc >= now()
  AND o.event_id NOT IN (
    SELECT l.event_id
    FROM source_event d
    JOIN event_source_link l ON l.source_event_id = d.id
    WHERE d.status = 'delisted'
      AND NOT EXISTS (
        SELECT 1 FROM event_source_link l2
        JOIN source_event s2 ON s2.id = l2.source_event_id AND s2.status <> 'delisted'
        WHERE l2.event_id = l.event_id
      )
  );
