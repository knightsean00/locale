-- +goose Up
CREATE TYPE source_method  AS ENUM ('api','feed','ical','sitemap','crawl');
CREATE TYPE tos_status     AS ENUM ('open','granted','allowed','grey','ask','refused','prohibited');

CREATE TABLE source (
  id                  bigserial PRIMARY KEY,
  slug                text NOT NULL UNIQUE,
  name                text NOT NULL,
  base_url            text,
  tier                int  NOT NULL DEFAULT 2 CHECK (tier BETWEEN 1 AND 3),
  method              source_method NOT NULL,

  -- Permission is data, not memory.
  tos_status          tos_status NOT NULL DEFAULT 'ask',
  tos_note            text,
  permission_asked_at date,
  permission_contact  text,
  attribution_required text,

  rate_limit_per_sec  numeric NOT NULL DEFAULT 1.0,
  requires_browser    boolean NOT NULL DEFAULT false,

  -- Both MEASURED against the golden set, never guessed.
  reliability_prior   numeric CHECK (reliability_prior BETWEEN 0 AND 1),
  jsonld_trust        numeric CHECK (jsonld_trust     BETWEEN 0 AND 1),

  enabled             boolean NOT NULL DEFAULT true,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now()
);

COMMENT ON COLUMN source.tos_status IS
  'open=licensed (CC-BY etc), granted=written permission, allowed=terms permit, '
  'grey=unclear, ask=not yet asked, refused=said no, prohibited=terms forbid. '
  'Crawler MUST refuse refused/prohibited.';

-- +goose Down
DROP TABLE source;
DROP TYPE tos_status;
DROP TYPE source_method;
