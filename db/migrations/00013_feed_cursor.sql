-- +goose Up
-- RPDE feeds are ordered, resumable change logs, not snapshots: page one of a national publisher's feed genuinely mixes 2023- and
-- 2026-dated items because ordering is by `modified`, not any date in the
-- payload. Correctness requires draining the whole feed once and then polling
-- forever from the stored `next` cursor. Losing the cursor between runs means
-- either refetching from the start (wasteful, and never actually catches up
-- against a large publisher) or silently missing everything published since.
--
-- Keyed on (source_id, feed_url), not just source_id: one OpenActive publisher
-- exposes several independent feeds off one dataset site (SessionSeries,
-- ScheduledSession, FacilityUse, Slot),
-- each with its own change log and its own cursor.
CREATE TABLE feed_cursor (
  id             bigserial PRIMARY KEY,
  source_id      bigint NOT NULL REFERENCES source(id) ON DELETE CASCADE,
  feed_url       text NOT NULL,   -- the feed's stable base URL (distribution.contentUrl), NOT a paged `?afterTimestamp=...` URL
  next_url       text,            -- RPDE `next`; NULL before the first poll ever completes
  -- RPDE's own "caught up" signal: `next` echoed back unchanged, or an empty
  -- page. Stored rather than recomputed so a dashboard/report can read
  -- feed health without re-fetching the feed.
  is_caught_up   boolean NOT NULL DEFAULT false,
  last_polled_at timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_id, feed_url)
);

-- +goose Down
DROP TABLE feed_cursor;
