-- +goose Up
-- Discovered venue calendar feeds (the iCal adapter's input).
--
-- This is DATA, not `packages/sources/*.yaml`. The YAML config is for the
-- handful of hand-curated, one-per-publisher sources (OpenActive publishers,
-- the GLA CIM download) where a human picks the URL once. Venue feeds are the
-- opposite shape: up to thousands of candidate URLs (one per venue website),
-- discovered by probing rather than chosen, and their reachability churns
-- constantly as venues redesign sites or let domains lapse (a large share of
-- venue websites are dead). A YAML file can't hold "recheck
-- this URL", "it died last Tuesday", or "this one turned out to be HTML, not
-- a feed": those are rows that get queried and updated, not config that gets
-- hand-edited. So discovery results live in the database; YAML stays for
-- sources a human actually decided about.
CREATE TYPE venue_feed_kind   AS ENUM ('ical', 'rss', 'jsonld');
CREATE TYPE venue_feed_status AS ENUM ('candidate', 'ok', 'dead', 'refused');

CREATE TABLE venue_feed (
  id             bigserial PRIMARY KEY,
  venue_id       bigint NOT NULL REFERENCES venue(id) ON DELETE CASCADE,
  url            text NOT NULL,
  kind           venue_feed_kind NOT NULL DEFAULT 'ical',

  status         venue_feed_status NOT NULL DEFAULT 'candidate',
  discovered_at  timestamptz NOT NULL DEFAULT now(),
  last_ok_at     timestamptz,
  last_error     text,

  UNIQUE (venue_id, url)
);
CREATE INDEX venue_feed_venue_ix  ON venue_feed (venue_id);
CREATE INDEX venue_feed_status_ix ON venue_feed (status);

COMMENT ON COLUMN venue_feed.status IS
  'candidate=found by discovery, not yet validated. ok=fetched and parsed as '
  'a real feed with >=1 event (the harvestable set). dead=host unreachable, '
  'or a candidate URL that fetched but did not validate (e.g. a WordPress '
  '?ical=1 URL that 200s with an HTML page, not iCalendar) -- recorded so a '
  'later discovery pass does not retry it forever. refused=robots.txt '
  'disallows fetching this URL.';

-- +goose Down
DROP TABLE venue_feed;
DROP TYPE venue_feed_status;
DROP TYPE venue_feed_kind;
