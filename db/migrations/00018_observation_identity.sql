-- +goose Up
-- An observation is identified by what the source calls the item, not by the
-- page it happened to be listed on. Keyed (page_id, within_page_key), the same
-- Ticketmaster event on a second API page, the same Meetup event under another
-- topic, an RPDE item re-emitted on a later page, or a Dice event whose URL slug
-- changed all minted a new row, and the old row stayed live forever.
--
-- observation_key is a per-source stable id, set by each adapter:
--   ticketmaster  the event id
--   openactive    '<kind>:<rpde item id>'
--   ical          the UID, plus '#<RECURRENCE-ID>' for an override instance
--   dice          the short id prefix of the event URL (/event/2w3d57-...)
--   meetup        the numeric event id in the URL
--   timetables    sha256 of the document URL and the rule's content key
-- Anything without a publisher id falls back to a content key.
--
-- The row is overwritten in place on every sighting; there is no version
-- history. last_seen_at / last_seen_page_id say when and where it was last
-- confirmed.

CREATE TABLE harvest_run (
  id          bigserial PRIMARY KEY,
  source_id   bigint NOT NULL REFERENCES source(id) ON DELETE CASCADE,
  city_id     bigint REFERENCES city(id) ON DELETE SET NULL,
  -- What the run set out to cover (a date window, a sitemap walk, a feed drain).
  scope       text NOT NULL,
  started_at  timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  -- True only when the run covered its whole scope with no cap, error or local
  -- cache replay. Only a complete run may delist rows it did not see.
  complete    boolean NOT NULL DEFAULT false,
  counters    jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX harvest_run_source_ix ON harvest_run (source_id, started_at DESC);

ALTER TABLE source_event ADD COLUMN source_id bigint;
ALTER TABLE source_event ADD COLUMN observation_key text;

UPDATE source_event se SET source_id = fp.source_id
FROM fetched_page fp WHERE fp.id = se.page_id;

-- One-off translation of the old content keys. The per-source rules mirror the
-- adapters' canonical-id hooks, so the next harvest finds the rows it would
-- have written itself instead of minting duplicates.
UPDATE source_event se SET observation_key = coalesce(
  CASE
    WHEN se.raw_payload ? '_rpde_kind'
      THEN coalesce(se.raw_payload->>'_rpde_kind', '') || ':' || coalesce(se.source_native_id, '')
    WHEN se.raw_payload ? '_ticketmaster_group_key'
      THEN se.source_native_id
    WHEN se.raw_payload ? '_crawl' AND s.slug = 'dice'
      THEN substring(se.source_native_id from '/event/([^-/?#]+)')
    WHEN se.raw_payload ? '_crawl' AND s.slug = 'meetup'
      THEN substring(se.source_native_id from '/events/([0-9]+)')
    WHEN se.raw_payload ? '_crawl'
      THEN se.source_native_id
    WHEN se.raw_payload ->> 'kind' = 'timetable'
      THEN encode(sha256(convert_to(fp.url_canonical || '|' || encode(se.within_page_key, 'hex'), 'UTF8')), 'hex')
    WHEN se.raw_payload ? 'uid'
      THEN se.source_native_id
           || CASE WHEN se.raw_payload->>'recurrence_id' IS NOT NULL
                   THEN '#' || (se.raw_payload->>'recurrence_id') ELSE '' END
  END,
  encode(se.within_page_key, 'hex')
)
FROM fetched_page fp, source s
WHERE fp.id = se.page_id AND s.id = se.source_id;

-- Collapse duplicates to the freshest row per key.
CREATE TEMP TABLE source_event_survivor AS
SELECT DISTINCT ON (source_id, observation_key)
       id AS survivor_id, source_id, observation_key
FROM source_event
ORDER BY source_id, observation_key, last_seen_at DESC, id DESC;
CREATE UNIQUE INDEX ON source_event_survivor (source_id, observation_key);

CREATE TEMP TABLE source_event_loser AS
SELECT se.id AS loser_id, sv.survivor_id
FROM source_event se
JOIN source_event_survivor sv USING (source_id, observation_key)
WHERE se.id <> sv.survivor_id;
CREATE INDEX ON source_event_loser (loser_id);

UPDATE source_event se SET first_seen_at = m.first_seen_at
FROM (
  SELECT l.survivor_id, min(o.first_seen_at) AS first_seen_at
  FROM source_event_loser l JOIN source_event o ON o.id = l.loser_id
  GROUP BY l.survivor_id
) m
WHERE se.id = m.survivor_id AND m.first_seen_at < se.first_seen_at;

-- Links follow the key: each loser's links move to its survivor. Rows that
-- are linked to two events (the bug being fixed) keep the OLDEST event, so
-- event ids stay stable; the newer one is left without links and the
-- projection withdraws it.
CREATE TEMP TABLE source_event_link_move AS
SELECT esl.event_id, l.survivor_id,
       bool_or(esl.is_primary) AS is_primary,
       min(esl.linked_at) AS linked_at,
       max(esl.match_score) AS match_score,
       max(esl.match_method) AS match_method
FROM event_source_link esl JOIN source_event_loser l ON l.loser_id = esl.source_event_id
GROUP BY esl.event_id, l.survivor_id;

DELETE FROM event_source_link
WHERE source_event_id IN (SELECT loser_id FROM source_event_loser);

INSERT INTO event_source_link (event_id, source_event_id, is_primary, match_score, match_method, linked_at)
SELECT event_id, survivor_id, is_primary, match_score, match_method, linked_at
FROM source_event_link_move
ON CONFLICT (event_id, source_event_id) DO UPDATE
SET is_primary = event_source_link.is_primary OR EXCLUDED.is_primary;

DELETE FROM event_source_link esl
USING (
  SELECT source_event_id, min(event_id) AS keep_event_id
  FROM event_source_link
  WHERE source_event_id IN (SELECT survivor_id FROM source_event_loser)
  GROUP BY source_event_id
  HAVING count(*) > 1
) multi
WHERE esl.source_event_id = multi.source_event_id AND esl.event_id <> multi.keep_event_id;

-- An event that lost its primary link to the clean-up above takes its freshest
-- remaining observation as primary.
UPDATE event_source_link esl SET is_primary = true
FROM (
  SELECT DISTINCT ON (l.event_id) l.event_id, l.source_event_id
  FROM event_source_link l JOIN source_event se ON se.id = l.source_event_id
  WHERE NOT EXISTS (
    SELECT 1 FROM event_source_link p WHERE p.event_id = l.event_id AND p.is_primary
  )
  ORDER BY l.event_id, se.last_seen_at DESC, se.id DESC
) pick
WHERE esl.event_id = pick.event_id AND esl.source_event_id = pick.source_event_id;

DELETE FROM source_event WHERE id IN (SELECT loser_id FROM source_event_loser);

DROP TABLE source_event_link_move;
DROP TABLE source_event_loser;
DROP TABLE source_event_survivor;

ALTER TABLE source_event DROP CONSTRAINT source_event_page_id_within_page_key_key;
DROP INDEX source_event_native_ix;
ALTER TABLE source_event DROP COLUMN within_page_key;

ALTER TABLE source_event RENAME COLUMN page_id TO last_seen_page_id;
ALTER TABLE source_event ALTER COLUMN last_seen_page_id DROP NOT NULL;
ALTER TABLE source_event DROP CONSTRAINT source_event_page_id_fkey;
ALTER TABLE source_event ADD CONSTRAINT source_event_last_seen_page_id_fkey
  FOREIGN KEY (last_seen_page_id) REFERENCES fetched_page(id) ON DELETE SET NULL;

ALTER TABLE source_event ALTER COLUMN source_id SET NOT NULL;
ALTER TABLE source_event ADD CONSTRAINT source_event_source_id_fkey
  FOREIGN KEY (source_id) REFERENCES source(id) ON DELETE CASCADE;
ALTER TABLE source_event ALTER COLUMN observation_key SET NOT NULL;
ALTER TABLE source_event ADD CONSTRAINT source_event_identity_key UNIQUE (source_id, observation_key);

CREATE INDEX source_event_native_ix ON source_event (source_id, source_native_id)
  WHERE source_native_id IS NOT NULL;
-- Retraction scans: this source's live rows not confirmed since a run began.
CREATE INDEX source_event_live_seen_ix ON source_event (source_id, last_seen_at)
  WHERE status <> 'delisted';

COMMENT ON TABLE source_event IS
  'One row per item per source, identified by (source_id, observation_key). '
  'Overwritten in place on every sighting: last_seen_at and last_seen_page_id '
  'record the latest confirmation, and there is no version history.';
COMMENT ON COLUMN source_event.observation_key IS
  'Per-source stable id of the item, chosen by the adapter. Never derived from '
  'the page it was listed on.';
COMMENT ON COLUMN source_event.last_seen_page_id IS
  'The page this row was last confirmed on. Informational and the scope of '
  'whole-page replace semantics; not part of the identity.';
COMMENT ON COLUMN source_event.status IS
  'delisted != cancelled: a withdrawn or unseen item is usually a slug change '
  'or a window we stopped covering, so it leaves the map without being marked '
  'cancelled. Any later sighting makes it active again.';

-- +goose Down
-- Restores the shape, not the collapsed duplicates. page_id comes back from
-- last_seen_page_id, so rows whose page was deleted cannot be restored.
DROP INDEX source_event_live_seen_ix;
DROP INDEX source_event_native_ix;
ALTER TABLE source_event DROP CONSTRAINT source_event_identity_key;
ALTER TABLE source_event DROP CONSTRAINT source_event_source_id_fkey;
ALTER TABLE source_event DROP CONSTRAINT source_event_last_seen_page_id_fkey;

ALTER TABLE source_event ADD COLUMN within_page_key bytea;
UPDATE source_event SET within_page_key = sha256(convert_to(observation_key, 'UTF8'));
DELETE FROM source_event WHERE last_seen_page_id IS NULL;
ALTER TABLE source_event ALTER COLUMN within_page_key SET NOT NULL;
ALTER TABLE source_event ALTER COLUMN last_seen_page_id SET NOT NULL;
ALTER TABLE source_event RENAME COLUMN last_seen_page_id TO page_id;
ALTER TABLE source_event ADD CONSTRAINT source_event_page_id_fkey
  FOREIGN KEY (page_id) REFERENCES fetched_page(id) ON DELETE CASCADE;
ALTER TABLE source_event ADD CONSTRAINT source_event_page_id_within_page_key_key
  UNIQUE (page_id, within_page_key);
CREATE INDEX source_event_native_ix ON source_event (source_native_id)
  WHERE source_native_id IS NOT NULL;

ALTER TABLE source_event DROP COLUMN observation_key;
ALTER TABLE source_event DROP COLUMN source_id;
COMMENT ON TABLE source_event IS NULL;
DROP TABLE harvest_run;
