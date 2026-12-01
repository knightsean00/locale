# Architecture fix plan

Prioritised fixes from the architecture review of 2026-11-10. The review was a static read of the schema, crawl framework, projection, dedup, the Go API query path and the deploy units. Nothing here was measured against live data, and the LLM extraction path, the web app and most individual adapters were not read in depth. Where a fix depends on a number nobody has yet, the first step is to measure it.

Phases are in the order to do them. Within a phase, items are in priority order. Each item says what is wrong, what to change, and how to tell it is done.

| Phase | Theme | Why now |
|---|---|---|
| 0 | Safety net | Cheap, and everything after it changes the schema or the crawl behaviour |
| 1 | Wrong results users can see | Events missing from or stuck on the map |
| 2 | Cost that grows with the corpus | Nightly work scales with total rows, not with change |
| 3 | Structural | Needed before more cities and more sources |
| 4 | Cleanup | Small, independent, do any time |

Dependencies that cross phases:

- 0.1 (backups) before any migration in this plan.
- 0.5 (retry and backoff) before 1.3 (delisting): tolerance for failed pages only makes sense once transient failures are retried.
- 1.2 (`city_id` column) before 1.3 and 2.1: both filter on the city of an observation.
- 3.1 (per-host scheduling) before lifting the one-city-at-a-time rule.

## Phase 0: safety net

### 0.1 Back up the database

- **Problem.** All state is one Docker volume, and `make check-sql` wipes it. Merge decisions, `event_override`, `candidate_site` approvals and delisting history cannot be re-crawled. Nothing in the repo takes a dump.
- **Fix.** A `make db-backup` target that runs `pg_dump -Fc` through the container into `var/backups/` with a dated name and keeps the last N. A systemd timer that runs it before the nightly harvest. Make `db-reset` refuse unless a backup newer than a day exists or `FORCE=1` is set.
- **Done when.** A dump restores into a scratch database and `make migrate-status` is clean on it.

### 0.2 Harvest every seeded city on schedule

- **Problem.** Both harvest units hard-code `CITIES="london nyc"` (`deploy/systemd/locale-harvest-nightly.service`, `locale-harvest-weekly.service`). Chicago and Seattle have city files and four source files serve them, but no timer harvests them.
- **Fix.** Derive the list instead of naming it: a `cities enabled` subcommand next to the existing `locale_pipeline.adapters.cities targets`, and have `harvest-cities` default `CITIES` to its output. Check the total fits the 12h `TimeoutStartSec` before turning it on; if it does not, see 3.1.
- **Done when.** `harvest_run` has rows for all four cities after a nightly run.

### 0.3 Notice when a harvest or a source fails

- **Problem.** Harvest units log to the journal with no `OnFailure`. `harvest_run.counters` is recorded but nothing compares a run with the previous one, so a source that drops to zero events after a markup change is only visible in a log file.
- **Fix.**
  - `OnFailure=` on both harvest units, pointing at a small notify unit.
  - A `make harvest-health` step at the end of `harvest-run` that reads `harvest_run` and flags, per source and city: events extracted down by more than half against the median of the last five runs, JSON-LD hit rate collapsing, runs left unfinished, and no complete run in N days.
  - Exit non-zero when anything is flagged, so the unit's failure path fires.
- **Done when.** Breaking one adapter's extractor in a test database produces a flagged line and a failed unit.

### 0.4 Fail closed on robots.txt errors

- **Problem.** `robots_for_host` (`src/locale_pipeline/adapters/ical/discover.py`) caches `None` on any fetch failure and callers treat that as no restrictions. A 5xx or a timeout on robots.txt should mean disallow (RFC 9309); only a 4xx means no rules. Redirects followed by `urllib` are also never re-checked against the target host's robots.
- **Fix.** Distinguish the three outcomes: rules fetched, 4xx (allow), anything else (disallow for this run, counted as `robots_refused`). Check the final URL's host when a response was redirected to a different host, and drop the response if that host disallows the path.
- **Done when.** Tests cover 200, 404, 503, timeout and a cross-host redirect.

### 0.5 Back off, retry and stop

- **Problem.** `PoliteFetcher.fetch_page` (`src/locale_pipeline/adapters/crawl/adapter.py:193`) counts a 429 or 503 as failed and requests the next URL at the same rate. There is no retry and no circuit breaker. Against sources whose terms prohibit crawling, pushing through 429s is the likeliest way to get blocked.
- **Fix.** In `HttpClient` (`src/locale_pipeline/adapters/http.py`):
  - Honour `Retry-After` on 429 and 503; otherwise exponential backoff with jitter.
  - Retry transient failures (timeout, connection reset, 5xx) a small bounded number of times.
  - Slow the client's rate for the rest of the run after a 429.
  - Abort the run for that host after N consecutive failures, and report it as incomplete.
- **Done when.** Tests with a fake server show the waits, the bounded retries and the abort; a run that aborted delists nothing.

## Phase 1: wrong results users can see

### 1.1 Show events that have started but not ended

**Done** (migration 00029; stated end, else start plus `LOCALE_STARTED_GRACE`, default 30m; no projection estimate needed).

- **Problem.** `read_occurrence` keeps only `starts_at_utc >= now()` (`db/migrations/00025_read_occurrence_time_precision.sql`) and `timeConds` in `apps/api/internal/api/query.go` filters on start time. Fever and council-listing runs are stored as one occurrence from first date to last, so a four-month exhibition leaves the map on opening day, and tonight's gig vanishes when doors open. This is finding A1 of `docs/REVIEW-01.md` back at the read layer. `docs/API.md` documents it, so it was a choice, but it contradicts `docs/PLAN.md`.
- **Fix.**
  - View: `upper(span) > now()` instead of the start test.
  - API: the window test becomes span overlap (`span && tstzrange(from, to)`), which is what `occ_span_gix` and `occ_geog_span_gix` were built for.
  - Decide the sort and the label for an in-progress occurrence ("on now", "until 19 Jan") and return what the client needs to show it (`ends_at`, `duration_kind`).
  - An occurrence with no end and no estimate has a zero-length span, so it would still vanish at its start. Fill `ends_at_estimated` in projection (a per-category default, or end of the local day) so a gig stays visible while it is on.
  - Update `docs/API.md`.
- **Done when.** API tests cover: a run that started last month and ends next month is returned today; a point event that started an hour ago with no stated end is returned; one that ended yesterday is not.

### 1.2 Make an observation's city a column

- **Problem.** The city of a `source_event` row is `raw_payload->>'_city_id'`. Every delist, link and withdraw statement filters on it (`_CITY_SCOPE_SQL` in `src/locale_pipeline/adapters/base.py`, `_CRAWL_ROWS_SQL` in `project/crawl_link.py`, `_UNOBSERVED_EVENTS_SQL` in `project/recompute.py`) with no index, so each reads large JSON for every row of a source. It is also last-writer-wins: a row seen by two cities' runs flips, `withdraw_unobserved_events` skips events with mixed stamps so they are never withdrawn, and unstamped rows are never delisted.
- **Fix.**
  - Migration: `source_event.city_id bigint REFERENCES city(id)`, backfilled from the JSON stamp, with an index on `(source_id, city_id)` for live rows.
  - `upsert_source_event` writes the column; every reader switches to it; the JSON key is dropped once nothing reads it.
  - Decide what a row seen from two cities means. The simplest rule that removes the flip: the city is set on insert and a later run for another city does not change it; whether the event belongs on that city's map is already decided by the boundary check in projection.
  - Report rows with no city, then make the column `NOT NULL`.
- **Done when.** No query references `_city_id` in JSON; the cross-city isolation tests in `adapters/tests/` pass against the column; an event whose observations came from two cities can be withdrawn.

### 1.3 Let partial runs delist

- **Problem.** `CrawlStats.run_complete` (`crawl/adapter.py:268`) is false if any page failed, any robots refusal happened, or the run was capped. Nightly runs are capped, so only the Sunday `FULL=1` run can retract unseen rows, and only with zero failures across hours of crawling. For listing-page sources (Meetup, Luma, Eventbrite) that is the only delisting path, so removed or cancelled events can stay on the map indefinitely.
- **Measure first.** Once the database is up: per source, how many of the last ten weekly runs have `complete = true`? If most do, this item drops to phase 3.
- **Fix.** After 0.5 has removed transient failures:
  - Scope completeness to what was covered. A row is retractable when every page it was last seen on, or could be listed on, was fetched successfully this run; one failed page blocks only the rows tied to it.
  - Add an age rule as a backstop: a live row not confirmed in N complete-or-partial runs over M days is delisted, per source, with N and M in the source YAML.
  - Give re-fetches a share of a capped run's budget. `prioritise` puts every never-fetched URL ahead of every re-fetch, so on a growing sitemap known pages are starved and their 404s are never seen.
- **Done when.** Tests: a run with one failed listing page delists rows last seen on the other pages and keeps that page's rows; an unseen row ages out; a capped run re-fetches some known pages.

### 1.4 Venue and place per occurrence

- **Problem.** `recompute_event` writes one `venue_id` and `geog` to every occurrence of an event, and `link_crawl` takes the first member's point. The schema put venue on the occurrence so a tour or a multi-site festival could differ by date; projection does not use it.
- **Measure first.** Count events whose linked observations state more than one distinct point. If it is a handful, park this.
- **Fix.** Carry the point and venue name on each `Occurrence` of the candidate, resolve the venue per distinct place in the linker, and have `_replace_occurrences` take a place per row. Dedup's bucket query already groups by `geog`, so it splits correctly without change.
- **Done when.** An observation with two dates at two venues projects to two occurrences at two points.

## Phase 2: cost that grows with the corpus

### 2.1 Incremental projection

- **Problem.** `make project` re-links every live observation of every source and recomputes every event: about ten round trips per event, a delete and reinsert of all its occurrences and tags, in one transaction. Cost follows the size of the corpus, not what changed, and each night roughly doubles the dead tuples in `event_occurrence` and `event_tag`.
- **Measure first.** The stage timings `project.run` already prints, for a London run, so the gain is known.
- **Fix.**
  - Record a projection watermark per city. Recompute only events with an observation written, relisted or delisted since it (`source_event` needs an `updated_at` that moves on any content or status change).
  - Add a time sweep for events whose next occurrence has passed since the watermark, since staleness changes with the clock and not with the data.
  - Keep the full rebuild as `make project FULL=1` and run it weekly as the consistency check.
  - In `_replace_occurrences`, diff against the stored rows and write only the differences. This also stops occurrence ids changing every night (4.6).
  - Batch the per-event reads (observations, overrides, tags) per chunk of events instead of per event.
  - Commit per source or per chunk, not once at the end.
- **Done when.** A second `make project` straight after the first recomputes zero events, and a full rebuild afterwards changes nothing.

### 2.2 Run dedup once per harvest

- **Problem.** `make refresh` calls `make dedup` with no city argument. `harvest-cities` therefore repeats the same whole-database sweep once per city.
- **Fix.** Either scope the sweep to the city (the bucket query takes a city's events only) or move `dedup` out of `refresh` and run it once at the end of `harvest-cities-run`. Scoping is better: pairs never cross cities.
- **Done when.** One sweep per city per night, each over that city's events.

### 2.3 Write the read model from the pipeline

- **Problem.** The API rebuilds `read_event_link` wholesale every five minutes whether or not anything changed, running regexes over the payloads of every linked observation, and it computes `read_duplicate_cluster` itself. So the "read-only" API needs write grants, holds dedup policy, and two instances would both refresh. `docs/BACKLOG.md` already notes the cluster half.
- **Fix.** Make `read_event_link` a table that `recompute_event` upserts for the events it touches, and move cluster building into the dedup step. The API then only selects, and its role can be read-only. Drop the refresh loop and the `-refresh` flag.
- **Done when.** The API runs against a role with `SELECT` only.

### 2.4 Bound the cost of `/events`

- **Problem.** `BuildEventsQuery` materialises every matching occurrence in the window (up to a year, city-wide), groups, sorts, then applies `OFFSET`, so every page pays for the whole result. There is no HTTP caching and no rate limit on an endpoint exposed through Tailscale Funnel; the 10s statement timeout is the only guard.
- **Measure first.** `EXPLAIN (ANALYZE, BUFFERS)` for the default city view, a year-long window, and a late page.
- **Fix.** In order of value for effort:
  - `Cache-Control` with a short max-age on `/events`, `/cities` and `/categories`, and round `now` in the query to the minute so identical requests are identical.
  - A per-IP rate limit in the server.
  - Keyset pagination for the `soon` sort (cursor on `(starts_at_utc, event_id)`), which is the default and the one that pages deepest.
  - If the measurements still call for it: a `read_event_next` table (one row per event with its next occurrence, written by projection) so the common query does not aggregate occurrences at request time.
- **Done when.** The three measured queries have recorded before and after timings, and page 10 costs about what page 1 does.

## Phase 3: structural

### 3.1 Rate limit and schedule per host

- **Problem.** The rate limit is per `HttpClient`, one per process. `harvest-all` runs every source in parallel, so two sources on one host double the load, while the discovered-site crawl across 176 hosts is throttled as if they were one. The harvest lock only stops two cities overlapping, which is why cities must run one after another and the night grows by hours per city.
- **Fix.** One harvest process per run that owns a per-host limiter (and a Ticketmaster quota counter) shared by all sources, with sources as tasks inside it. Hosts are independent, so sources and cities can then run concurrently without sharing a host's budget. `harvest-discovered` stops starting one `uv run python` per site.
- **Done when.** A test with two sources on one host shows their combined rate at the host's limit; a four-city nightly run fits the window.

### 3.2 Keep the pages

- **Problem.** `fetched_page.raw_ref` is unused; only a hash and the extracted node are stored. Fixing an extractor bug means re-crawling every page at 1 req/s, including from sites that prohibit crawling. `var/cache` (3.9 GB) holds bodies only for the dev cache and the TTL path.
- **Fix.** Store each fetched body compressed on disk, keyed by its hash, and set `raw_ref`. Add a `reparse` command that re-runs extraction for a source from stored bodies with no network, writing rows with `confirmed=False` so it cannot relist or confirm anything. Prune bodies of pages gone for more than N days.
- **Done when.** An extractor change is applied to a source's stored pages with zero requests.

### 3.3 Detect change by content, not bytes

- **Problem.** `stored_page_is_current` (`crawl/generic.py`) compares raw byte hashes, and `projection_hash` is unused. An LLM listing page with a rotating token or timestamp re-runs the model on every fetch, which caps how many discovered sites fit in a night. `REVIEW-01` A10(c) predicted this.
- **Measure first.** Share of LLM-listing fetches where the byte hash differed but the extracted rows did not.
- **Fix.** Hash the text handed to the model (after boilerplate stripping) and skip the model when that matches. Record the skip ratio per source in `harvest_run.counters` and flag a low one in 0.3's health check.
- **Done when.** A page fixture differing only in a token costs no model call.

### 3.4 Keep a history of observations

- **Problem.** Since `00018_observation_identity.sql` a `source_event` row is overwritten in place. A bad adapter release destroys the good payload, and "what changed and when" cannot be answered.
- **Fix.** With 3.2 in place the bodies are the history and `reparse` is the recovery, which may be enough. If field-level history is wanted as well, an append-only `source_event_revision` table written only when the payload changes, with a retention window.
- **Done when.** Decided and recorded in `docs/DECISIONS.md`; built only if the answer is yes.

### 3.5 A crawl frontier with state

- **Problem.** The sitemap is re-walked and the queue rebuilt in memory each run. `fetch_queue` exists in the schema but nothing schedules from it, so there is no per-URL retry state, priority or revisit interval.
- **Fix.** Either use it or drop it (4.1). Using it means: discovery upserts URLs, the fetcher takes the due ones, a failure reschedules with backoff, and a revisit interval adapts to how often the page changes. This subsumes the budget split in 1.3. Worth doing only when a source's sitemap is too large to finish inside a weekly full run.
- **Done when.** Decided; if built, a failed URL is retried next run ahead of routine re-fetches.

### 3.6 Register a source in one place

- **Problem.** A new source touches the YAML, a Makefile target and `.PHONY`, `DEFAULT_CRAWL_SOURCE_CONFIGS` in `project/run.py`, `STRICT` in `scripts/typecheck.py` and the README table. Forgetting the third means rows are harvested and silently never projected.
- **Fix.**
  - A `linker:` key in the source YAML (`crawl`, `openactive`, `ical`, `ticketmaster`, `timetables`); `project.run` reads every source file and dispatches on it. Delete `DEFAULT_CRAWL_SOURCE_CONFIGS`.
  - One pattern rule `harvest-%` in the Makefile that looks up the module from the registry, replacing the per-source targets.
  - A test that fails if a source with live rows has no linker, and one that generates the README table and compares.
- **Done when.** Adding a crawl source is a YAML file and an adapter module.

### 3.7 Gate prohibited sources to the POC

- **Problem.** `enforce_tos` (`adapters/config.py`) blocks only `refused`. The comment in `db/migrations/00002_source.sql` still says the crawler must refuse `prohibited`, and the README says each source's terms are respected. Nothing technical stops `prohibited` sources running, or being served, outside the POC.
- **Fix.** A `LOCALE_POC=1` setting. Without it, `enforce_tos` refuses `prohibited` and the read path excludes events whose only live observations come from `prohibited` sources. Correct the migration comment and the README sentence to say what the code does.
- **Done when.** With the setting off, a `prohibited` source refuses to harvest and its events are absent from `/events`.

## Phase 4: cleanup

Small and independent. Each is its own change.

### 4.1 Remove schema nothing uses

None of these has a reader or writer in the code: `fetch_queue` (unless 3.5 adopts it), `event.search_tsv` and `event_tsv_gix`, `event.quality_score`, `fetched_page.projection_hash` (unless 3.3 adopts it), and `occ_span_gix` and `occ_geog_span_gix` until 1.1 uses them. The indexes are maintained through every nightly rewrite. Drop what stays unused after phases 1 to 3.

### 4.2 Text search that can use an index

The API does `ILIKE '%q%'` on `title` and `venue_name`; the trigram index is on `title_norm`. Either search `title_norm` with a normalised query, or add trigram indexes on the columns searched.

### 4.3 Remove the remaining London defaults

`event.currency` still defaults to `'GBP'` (`00006_event.sql`); drop the default so a missing currency fails instead of guessing. `venue` carries both free-text `city` and a nullable `city_id`; backfill `city_id`, make it `NOT NULL`, and drop `coalesce(city_id, 0)` from `venue_ident_uix`.

### 4.4 Cap response bodies

`HttpClient.get` calls `resp.read()` with no limit. Read up to a per-source maximum and treat anything larger as a failed fetch.

### 4.5 Prune `var/cache` and `var/logs`

Neither is pruned. Delete TTL cache entries older than a week and run logs older than a month, from the harvest unit.

### 4.6 Stable occurrence ids

Covered by the diffing write in 2.1. Until then, an `OFFSET` page fetched across a projection can skip or repeat events; keyset paging in 2.4 removes that as well.

## Not in this plan

- Items already in `docs/BACKLOG.md` (the microdata shape mismatch, permission outreach, sources not yet built).
- Dedup scoring and thresholds. The review found no structural problem there beyond 2.2 and 2.3.
