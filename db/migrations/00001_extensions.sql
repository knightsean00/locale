-- +goose Up
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- Title normalisation, used for dedup blocking and scoring.
-- IMMUTABLE so it can back a generated column and an index.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION norm_title(t text) RETURNS text AS $$
  SELECT trim(regexp_replace(
    regexp_replace(
      regexp_replace(lower(public.unaccent(coalesce(t, ''))),
        '\y(the|presents?|live|tickets?|official|feat\.?|featuring|w/|with support|[+] support)\y', ' ', 'g'),
      '[^a-z0-9 ]+', ' ', 'g'),
    '\s+', ' ', 'g'));
$$ LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION norm_postcode(p text) RETURNS text AS $$
  SELECT nullif(upper(regexp_replace(coalesce(p, ''), '\s+', '', 'g')), '');
$$ LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE;
-- +goose StatementEnd

-- +goose Down
DROP FUNCTION IF EXISTS norm_postcode(text);
DROP FUNCTION IF EXISTS norm_title(text);
DROP EXTENSION IF EXISTS btree_gist;
DROP EXTENSION IF EXISTS pgcrypto;
DROP EXTENSION IF EXISTS unaccent;
DROP EXTENSION IF EXISTS pg_trgm;
DROP EXTENSION IF EXISTS postgis;
