# Locale read API v1: contract shared by apps/api (Go) and apps/web (SvelteKit)

Base path `/api/v1`. JSON, UTF-8. All times ISO 8601 with offset. Read-only, no auth, no
cookies, no user location is logged or stored (request logs must not include lat/lon/q).

## GET /api/v1/cities
200: `{ "cities": [ {"slug": "london", "name": "London", "tz": "Europe/London", "center": {"lat": 51.5, "lon": -0.12}, "bbox": [minLon, minLat, maxLon, maxLat]}, ... ] }`
Enabled cities ordered by name, each in the shape of `/cities/{slug}`. For a default start view or a jump-to list.

## GET /api/v1/cities/{slug}
200: `{ "slug": "london", "name": "London", "tz": "Europe/London", "center": {"lat": 51.5072, "lon": -0.1276}, "bbox": [minLon, minLat, maxLon, maxLat] }`
404 when unknown. Center/bbox come from the `city` table (boundary geometry), never hardcoded.

## GET /api/v1/categories
200: `{ "categories": [ {"slug": "music", "label": "Music"}, ... ] }` from the `tag` table, only tags
that are useful as filters (exclude meta tags like `ticketed`; `free` is its own filter, not a category).

## GET /api/v1/events
One item per EVENT (not per occurrence). Query params, all optional and AND-ed:

| param | meaning |
|---|---|
| `city` | city slug. Optional. The server default (`london`) applies only when there is no `city`, no `bbox` and no radius (`lat`+`lon`+`max_distance_m`). With `bbox` or a radius and no `city`, events from any city in the area are returned |
| `bbox` | `minLon,minLat,maxLon,maxLat`: only occurrences whose point is inside. Without `city`, a box over the server limit (`LOCALE_MAX_BBOX_DEG2`, default 4 square degrees) is a 400 `bbox_too_large` |
| `lat`,`lon` | the user's reference point, used for `distance_m`, `max_distance_m` and `sort=near` |
| `max_distance_m` | integer metres from lat/lon (straight line, `ST_DWithin`); without `city` at most 50000, else 400. The client converts walk/cycle/drive minutes to metres. |
| `from`,`to` | Both optional. No `from` = now; no `to` = one year after now. A date-only `to` covers that whole local day (so `from=D&to=D` is one day); a datetime `to` is exclusive. `to` is capped at one year from now; `from` more than a year ahead or `to` not after `from` is a 400. An occurrence matches if it overlaps [from, to): it starts before `to` and is still visible after `from` (see Visibility) |
| `tod_from`,`tod_to` | `HH:MM` local wall-clock start time range (in the city tz), inclusive; `24:00` allowed for tod_to |
| `days` | comma list of local dates `YYYY-MM-DD`, at most 366. Kept for older clients; the web app sends `from`/`to` instead |
| `free` | `true` = price_state free only |
| `cats` | comma list of category slugs; event matches if it has ANY of them |
| `exclude_cats` | comma list of category slugs; event is dropped if it has ANY of them. Applied together with `cats` (include ANY, then exclude ANY). Validated like `cats`. |
| `q` | free-text search over title and venue name (case-insensitive; trigram or ILIKE, not English stemming) |
| `sort` | `soon` (default) / `near` (needs lat/lon) / `price_asc` / `price_desc` / `az`. Unknown prices always sort last. Under `soon`, long runs already under way (started before the window start or now, stated span over 24h) sort after everything else, soonest end first, so they cannot crowd out upcoming events. |
| `limit` | default 200, max 500 |
| `cursor` | opaque, from `next_cursor` |

Excludes: cancelled events are INCLUDED but flagged; events with no visible occurrence or no point are excluded;
online-only events excluded unless `include_online=true`.

200:
```json
{
  "events": [{
    "id": 123,
    "title": "The Wanted 2.0",
    "description": "Plain text, markdown and HTML stripped, whitespace collapsed, may be null",
    "status": "scheduled",             // or "cancelled"
    "next": {                          // first occurrence matching the filters
      "starts_at": "2026-10-06T19:30:00+01:00",
      "ends_at": null,
      "tz": "Europe/London",             // IANA zone of the occurrence; local_date/local_time are in it
      "local_date": "2026-10-06", "local_time": "19:30",
      "time_precision": "exact",         // exact, hour or day; with day, local_time is a placeholder, show the date only
      "in_progress": false,              // started and still shown, see Visibility
      "lat": 51.5308, "lon": -0.1208
    },
    "upcoming_count": 1,               // matching occurrences in the window
    "upcoming_times": ["2026-10-06T19:30:00+01:00"],   // first 8, for series cards
    "is_series": false,                // true when upcoming_count > 1
    "venue": {"id": 2054, "name": "Scala", "address": "275 Pentonville Rd"},   // or null
    "distance_m": 208,                 // null when lat/lon not given
    "price": {"state": "known", "min": 35.31, "max": 35.31, "currency": "GBP"},  // state: free|known|unknown
    "categories": ["music"],
    "sources": [{"name": "Dice", "url": "https://dice.fm/event/..."}],   // public event pages only
    "url": "https://dice.fm/event/..."  // primary public link-back; may be null
  }],
  "next_cursor": null,
  "count": 1
}
```

`sources[].name` is the source's short public name: `display_name` in its `packages/sources/*.yaml` (stored in `source.display_name`), falling back to the full `name` when unset.

Link-back rule: `sources[].url` and `url` must be the PUBLIC event page a person can open (Dice/Meetup JSON-LD
`url`, Ticketmaster's public `url` from the event payload, OpenActive's `url`). Never a fetched API URL, never
anything with a query string carrying a key, never `file:` paths. If none is known, null.

## GET /api/v1/events/{id}
Same item shape plus `"occurrences": [...]` (all still visible, max 50; each has the same fields as `next`, including `time_precision`) and full `description`.

## GET /api/v1/geocode?q=...&city=london&lat=..&lon=..
Place search for the search bar, proxied to Photon (https://photon.komoot.io/api), with `city`, biased to the city's
center and bbox; without it, not restricted to any city and biased to `lat`,`lon` (the viewport centre, both or neither, rounded to 0.1 degree before use) when given. Max 5 results: `{ "places": [{"name": "King's Cross", "label": "King's Cross, London", "lat": .., "lon": ..}] }`.
Server-side: identifying User-Agent, in-memory LRU cache, at most 1 upstream request per second (queue or 429),
queries under 3 chars return empty. No query logging.

## GET /healthz
`{"ok": true}` plus DB ping.

## Visibility
An occurrence is shown until it is over, not until it starts. It is visible until its `ends_at` when that is after `starts_at`; otherwise until `starts_at` plus a grace period (env `LOCALE_STARTED_GRACE`, a Go duration from `0s` to `24h`, default `30m`). A bad end (not after the start) counts as no end. So a four-month exhibition stays listed through its run and tonight's gig for half an hour after doors. `next.in_progress` is true when the shown occurrence has already started; its `ends_at` is the stated end, or null. Under `soon`, short in-progress items (within grace, or spanning at most 24h) sort by start time among upcoming ones; in-progress items spanning more than 24h come after all of those, ordered by soonest end.

## Errors
4xx/5xx: `{ "error": "message" }`. Bad params are 400 with a clear message.

A too-large bbox is 400 with a machine-readable code:
`{ "error": "bbox is too large, zoom in", "code": "bbox_too_large", "max_bbox_deg2": 4 }`
(`max_bbox_deg2` is the configured limit in square degrees, width times height).

## Dev wiring
API listens on `:8787` (env `LOCALE_API_ADDR`), DB from env `DATABASE_URL`, started-event grace from `LOCALE_STARTED_GRACE`
(default `postgres://locale:locale@localhost:5432/locale?sslmode=disable`). The SvelteKit dev server
proxies `/api` to `http://localhost:8787` (vite `server.proxy`), so no CORS is needed in dev.

## Implementation notes (backward-compatible additions)

- `status` may also be `"postponed"` (the database has that state); clients should treat any value other than `"scheduled"` as not going ahead as planned.
- In list responses `description` is cut to about 300 characters with a trailing ellipsis; `GET /api/v1/events/{id}` returns it in full.
- `upcoming_times` holds up to 8 distinct start instants; `upcoming_count` counts every matching occurrence.
- `from` and `to` accept an RFC 3339 instant, a local datetime or a local date (the last two are read in the city's time zone). A date-only `to` is inclusive of its day; the range is capped at one year from now. 
- `city` defaults to the server's `LOCALE_DEFAULT_CITY` (`london` unless configured) only when neither `bbox` nor a radius is given. An unknown `city` on `/events` or `/geocode` is a 400.
- `next_cursor` is an opaque offset; pass it back unchanged with the same filters.
- `/api/v1/geocode` answers 429 with `Retry-After` when its upstream queue is full, and 502 when the upstream fails.
- Events with no known public page have `url: null` and `sources: []`. Events newer than the last link-back refresh (default 5 minutes) may briefly show that too.
- Venue `address` is the venue street address joined with its postcode.
- `venue.id` may be null: when an occurrence has no matched venue record, `venue` carries the name and address the source itself gave (`{"id": null, "name": ..., "address": ...}`). `venue` is null only when neither exists.
- Duplicate collapse: when the same event is listed by two sources (for example Dice and Ticketmaster), `/events` returns one item for it. The item is the cluster's representative event (preferring one with a description, then a known price, then the most sources, then the lowest id) and carries `"merged_ids": [...]`, the ids of the other events it stands for. The field is absent on items that are not a cluster. `sources` is the union of the members' sources, `price` is the representative's or, when unknown, a member's known price, `description` and `categories` are the best available and the union of the members', and `upcoming_count` counts each start instant once. An event matches a filter if any member does; `next` then comes from the matching occurrence. Nothing is merged or deleted in the database: clusters live in `read_duplicate_cluster`, built from `merge_candidate` pairs, so emptying that table undoes every collapse.
- A pair joins a cluster when its decision is `merge`, or when it is `pending`, scores at least the threshold, is flagged `auto_merge_eligible` and has disjoint source sets. A `reject` or `split` decision keeps two events apart, and no cluster ever holds two events from one source. The threshold is env `LOCALE_DEDUP_COLLAPSE_THRESHOLD` (default `0.95`; `0` or `off` disables collapsing). Clusters are rebuilt with the link-back summary, so a new pair collapses after the next refresh.
- `GET /api/v1/events/{id}` with the id of a non-representative member returns the representative item (its `id` is the representative's, `merged_ids` lists the others), with the cluster's occurrences, one per start instant.
- Without `city`, local time is read per occurrence, not in one zone: `days` and `tod_from`/`tod_to` match each occurrence's own local date and wall clock, and `from`/`to` given as a local date or datetime are compared with each occurrence's own local start. An RFC 3339 instant stays an instant. With `city` given, local forms are read in the city's zone as before.
- The bbox size limit applies only to queries without `city`; a city query is bounded by the city. Default 4 square degrees: a 1920x1080 map at zoom 9 spans about 2.7 at London or New York latitudes, a country is far beyond it.
- Every point (`next`, `occurrences[]`) carries `tz`, so a client can compute "today" in the event's own zone.
- `days` sent by clients are local dates in the viewer's device zone; each is matched against the occurrence's own local date.
