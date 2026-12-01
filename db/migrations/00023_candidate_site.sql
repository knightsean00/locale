-- +goose Up
-- Websites the discovery crawler considers (PLAN.md 5.3.1): small businesses
-- that may publish events or classes only on their own site.
--
-- One row per (city, domain), however many seeds named it. This is state a
-- reviewer and a probe both write to, so it is data, not YAML; the approved
-- subset graduates to a `packages/sources` entry once a site is crawled.
CREATE TYPE candidate_site_status AS ENUM
  ('candidate', 'probed', 'approved', 'rejected', 'ask', 'parked');
CREATE TYPE candidate_site_decider AS ENUM ('auto', 'manual');

CREATE TABLE candidate_site (
  id            bigserial PRIMARY KEY,
  city_id       bigint NOT NULL REFERENCES city(id) ON DELETE CASCADE,
  -- Lowercase host without a leading www. or a port.
  domain        text NOT NULL,
  homepage_url  text NOT NULL,
  name          text,
  geog          geography(Point,4326),
  -- [{kind: osm|organiser_link|manual, ref, label, url}], deduplicated on (kind, ref).
  seeds         jsonb NOT NULL DEFAULT '[]'::jsonb,

  status        candidate_site_status NOT NULL DEFAULT 'candidate',
  decided_by    candidate_site_decider,

  probed_at       timestamptz,
  robots_allowed  boolean,
  http_status     integer,
  error           text,
  requests        integer,
  signals         jsonb NOT NULL DEFAULT '{}'::jsonb,
  score           numeric,
  widgets         text[] NOT NULL DEFAULT '{}',
  events_page_url text,

  notes         text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),

  UNIQUE (city_id, domain),
  CHECK (decided_by IS NULL OR status <> 'candidate')
);
CREATE INDEX candidate_site_status_ix ON candidate_site (city_id, status);
CREATE INDEX candidate_site_geog_gix  ON candidate_site USING gist (geog);

COMMENT ON COLUMN candidate_site.status IS
  'candidate=seeded, not probed. probed=cheap signals recorded. approved/rejected='
  'a decision. ask=robots.txt or the terms forbid automated access, so the site '
  'goes on the outreach list (PLAN.md 5.4) instead of the crawl. parked=revisit later.';
COMMENT ON COLUMN candidate_site.decided_by IS
  'auto=a rule decided (robots.txt disallow), manual=a reviewer did; the probe '
  'never overwrites a manual decision.';
COMMENT ON COLUMN candidate_site.score IS
  'Cheap-signal score from the probe (discovery/signals.py); higher means more '
  'likely to host events. Not a probability.';

-- +goose Down
DROP TABLE candidate_site;
DROP TYPE candidate_site_decider;
DROP TYPE candidate_site_status;
