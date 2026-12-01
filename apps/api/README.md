# Locale read API

Read-only JSON API over the Postgres/PostGIS database the pipeline writes.
The contract is in `docs/API.md`.

## Run

```
make db-up                                              # repo root, once
goose -dir db/migrations postgres "$DATABASE_URL" up    # applies 00019_read_model
cd apps/api && go run ./cmd/api
```

It listens on `:8787`. The SvelteKit dev server proxies `/api` to it.

| env | default |
|---|---|
| `LOCALE_API_ADDR` | `:8787` |
| `DATABASE_URL` | `postgres://locale:locale@localhost:5432/locale?sslmode=disable` |
| `LOCALE_DEFAULT_CITY` | `london` (used when both `city` and `bbox` are omitted) |
| `LOCALE_MAX_BBOX_DEG2` | `4` (largest `bbox` area in square degrees for a query without `city`; `0` turns the limit off) |
| `LOCALE_STARTED_GRACE` | `30m` (Go duration, `0s` to `24h`; how long an occurrence with no stated end stays listed after it starts) |
| `LOCALE_REFRESH_INTERVAL` | `5m` (`0` turns the refresh off) |
| `LOCALE_DEDUP_COLLAPSE_THRESHOLD` | `0.95` (`0` or `off` shows every duplicate separately) |

## Test

```
go test ./...
```

The DB-backed tests build a throwaway city inside a transaction and roll it
back; they skip when Postgres is unreachable or 00019 is not applied.

## Read model

`db/migrations/00019_read_model.sql` defines:

- `read_occurrence` (view): upcoming occurrences with a point, joined to event
  and venue; events whose observations are all delisted are hidden.
- `read_event_link` (materialized view, one row per event): public link-back
  URLs, one per source, and the best description. The API refreshes it every
  `LOCALE_REFRESH_INTERVAL`; `make refresh` does it by hand, for example right
  after a pipeline run.
- `read_duplicate_cluster` (table, 00022): duplicate clusters from
  `merge_candidate`, rebuilt by the same refresh. The list collapses each
  cluster to its representative; emptying the table undoes it.
- `occ_starts_ix` and `source_event_delisted_ix` for the time-window and
  delisted lookups.

City membership is tested against the `city` boundary simplified to about
80 m, so a point just outside the true border may count as inside.

## Cross-city viewport queries

`/events?bbox=...` without `city` returns events from any city inside the box.
`days`, `tod_*` and local `from`/`to` are then matched against each
occurrence's own local date and time (`read_occurrence.local_date`,
`starts_local`); the instant bounds stay on `occ_starts_ix`. A box over
`LOCALE_MAX_BBOX_DEG2` is a 400 with `code: "bbox_too_large"`. The default of 4
deg2 fits a metro viewport at zoom 9 (about 2.7 deg2 on a 1920x1080 map) and
rejects a country. No new index: a box the size of Greater London plus its
commuter belt reads in about 45 ms in SQL, 200 ms end to end, like a city query.

## Privacy

Request logs hold method, path, status and duration only; query strings
(lat, lon, q) are never logged. The geocode proxy keeps an in-memory cache and
does not log queries; upstream calls carry a fixed User-Agent and no client
information.
