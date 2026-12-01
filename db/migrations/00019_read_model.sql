-- +goose Up
-- Read model for the public API.
--
-- read_occurrence is a plain view: it is only filters and joins, so it is
-- always current. read_event_link is materialized because deriving link-backs
-- means reading source payloads for every linked observation (a Better class
-- series has hundreds), which cannot meet the list latency budget on demand.
-- It is one small row per event; the API refreshes it on a timer and
-- `make refresh-read-model` (see apps/api) does it by hand. An event that is
-- newer than the last refresh simply has no link-back or description yet.

-- Public event-page URL of each live source observation. Only http(s) URLs
-- that are not API endpoints and carry no key are accepted; anything else
-- (file: paths, Discovery API URLs, apikey query strings) becomes NULL.
-- Dice, Meetup, Ticketmaster and OpenActive all publish the page in the
-- source-native `url`; the normalised ticket_url is the fallback.
--
-- Only the two best links per event and source are kept (primary first). A
-- Better class series has hundreds of linked sessions; reading the payload of
-- every one of them would dominate the cost of a list request.
CREATE VIEW read_live_link AS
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

-- One row per event: link-back URLs, one entry per source, and the best
-- description (primary link first, then any live link, then the stored snippet),
-- and the venue name and address the source itself gave (for occurrences
-- with no matched venue row).
CREATE MATERIALIZED VIEW read_event_link AS
SELECT
  e.id AS event_id,
  COALESCE(
    (array_agg(k.description ORDER BY k.is_primary DESC, k.source_tier, k.source_event_id)
       FILTER (WHERE k.description IS NOT NULL))[1],
    NULLIF(btrim(e.description_snippet), '')
  ) AS description,
  (array_agg(k.url ORDER BY k.is_primary DESC, k.source_tier, k.source_event_id)
     FILTER (WHERE k.url IS NOT NULL))[1] AS url,
  (array_agg(k.venue_name ORDER BY k.is_primary DESC, k.source_tier, k.source_event_id)
     FILTER (WHERE k.venue_name IS NOT NULL))[1] AS venue_name,
  (array_agg(k.venue_address ORDER BY k.is_primary DESC, k.source_tier, k.source_event_id)
     FILTER (WHERE k.venue_name IS NOT NULL))[1] AS venue_address,
  COALESCE(
    jsonb_agg(jsonb_build_object('name', k.source_name, 'url', k.url)
              ORDER BY k.is_primary DESC, k.source_tier, k.source_name)
      FILTER (WHERE k.source_rank = 1 AND k.url IS NOT NULL),
    '[]'::jsonb
  ) AS sources
FROM event e
LEFT JOIN read_live_link k ON k.event_id = e.id
GROUP BY e.id;

CREATE UNIQUE INDEX read_event_link_event_uix ON read_event_link (event_id);

-- Events whose observations are all delisted are hidden. Delisted rows are
-- rare, so the set is found from them rather than by probing every occurrence.
CREATE INDEX source_event_delisted_ix ON source_event (id) WHERE status = 'delisted';

-- Upcoming, placed occurrences with their event and venue.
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

-- The window filter is on starts_at_utc; the only other time index is the
-- span GiST, which does not serve a start-time range.
CREATE INDEX occ_starts_ix ON event_occurrence (starts_at_utc);

-- +goose Down
DROP INDEX occ_starts_ix;
DROP INDEX source_event_delisted_ix;
DROP VIEW read_occurrence;
DROP MATERIALIZED VIEW read_event_link;
DROP VIEW read_live_link;
