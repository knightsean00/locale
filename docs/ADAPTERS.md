# Building a source adapter

How to add or change a source so it behaves like the others. Every claim here is in the code; the references say where. Read one adapter of the same shape first: `adapters/dice/` (sitemap event pages), `adapters/luma/` (listing pages), `adapters/sportas/` (API), `adapters/booking/` (platform readers).

## 1. Before writing code

Step zero, in this order, and write the result into the YAML `tos_note` with the date.

- Fetch `robots.txt` and read it for our User-Agent. A disallow on the paths you need, or a bot block (403, captcha, challenge page), means stop: set `tos_status: refused` (or `ask`), add a `docs/BACKLOG.md` line for outreach, build nothing. Never work around a block.
- Read the terms. Grey (no clear answer, nobody asked) means build, record `tos_status: grey` and say nobody has been asked. An explicit ban on automated access (Eventbrite, Time Out, ClassBento, TicketSource, Bookwhen) is recorded as `prohibited` and, for this unlisted POC, still built, with the robots.txt, UA and rate rules unchanged and a BACKLOG line for permission before going past the POC.
- No logins. The one exception is a platform's own built-in guest flow (the Glofox portal's guest login), and only with the user's explicit sign-off.
- Internal or undocumented APIs (the GraphQL API behind a client-rendered site, as for Sportas) only with the user's explicit sign-off. Record "POC only" in `tos_note`, and add a BACKLOG line to ask for permission and an official feed before going past the POC.
- Prefer, in order: an official feed or API, schema.org JSON-LD in server-rendered HTML, the local LLM listing tier (`crawl.mode: llm_listing`, discovered sites only).
- Send an honest User-Agent. The default is `USER_AGENT` in `adapters/http.py`; a source may override it with `user_agent:` in its YAML, but only the shared crawl `main()` reads that key. Do not impersonate a browser.
- Pick a modest `rate_limit_per_sec` (1.0 for the existing crawls, 0.5 for booking platforms). Rate limits are per process, so sources on one host share the load; run one city at a time.
- Never request a path robots.txt disallows, even for a group that does not name us (Luma never touches its Googlebot-only paths).

## 2. Choosing the shape

| Source publishes | Shape | Base class | Model |
|---|---|---|---|
| One event per page, URLs in a sitemap, JSON-LD | Sitemap event-page crawl | `CrawlAdapter` | `dice`, `ents24`, `designmynight` |
| Pages that list many events (city or category browse pages) | Listing-page crawl, `listing_pages = True` | `CrawlAdapter` | `luma`, `meetup` |
| A JSON/GraphQL/REST API or feed | API adapter | `SourceAdapter` | `sportas`, `ticketmaster`, `openactive` |
| A booking platform small businesses embed | Platform reader | a `Platform` under `booking/platforms/` | `tickettailor`, `glofox` |
| A small business's own events page | Discovered site, no new code | `crawl/generic.py` | `make discover-export` writes the YAML |

- Crawl sources subclass `CrawlAdapter` and inherit sitemap walking, robots, rate limiting, conditional GETs, the `fetched_page`/`source_event` write path, delisting and the run report. A subclass is usually 20 lines: `slug`, `canonical_event_id`, and optionally `adapt_event`, `adapt_page`, `canonical_page_url`, `page_urls`, `link_out`, `read_page`.
- Override `page_urls` when discovery needs more than the sitemap (Luma adds the city page from `city_page_url`).
- Override `adapt_event` to strip data you must not keep or to repair markup (Luma drops `Person` nodes; Ents24 reads the clock time from the page header in `adapt_page`).
- API adapters subclass `SourceAdapter`, implement `harvest(ctx)` yielding `HarvestBatch`, and own their run loop: `start_run`, `upsert_fetched_page`, `upsert_source_event`, `retract_unseen`, `finish_run`, and a CLI `main()` that calls `require_city`.
- Booking platforms add a `Platform` entry (hosts, account pattern, `read`) to `booking/platforms/`; the booking adapter owns the run loop.
- Discovered sites are generated YAML files read by `crawl/generic.py` in `crawl.mode` `jsonld`, `ics` or `llm_listing`. It is not registered; do not hand-write adapters for single small sites.
- Start from `adapters/_template/` and `packages/sources/_template.yaml.example`.

## 3. The source YAML

`packages/sources/<slug>.yaml`, loaded by `adapters/config.py`; only `*.yaml` is read (hence `.yaml.example` for the template). The keys that are `source` table columns are upserted before every run.

| Key | Meaning |
|---|---|
| `slug`, `name`, `method` | Required. `slug` matches the adapter's `slug` and the `harvest-<slug>` target. `method` is how it is read (`sitemap`, `api`, `crawl`, `feed`). |
| `display_name` | Short public name used by the API, About page and credits. Falls back to `name`. |
| `base_url`, `tier` | Site root. `tier` 1 is full structured data on every page, 2 is partial (Luma: no description; Meetup: no coordinate). |
| `tos_status` | `open`, `granted`, `allowed`, `grey`, `ask`, `refused`, `prohibited`. `refused` (the site actively turned us away) is a hard stop: `AdapterContext` raises before any adapter code runs. `prohibited` (terms ban automated access, nobody asked) runs for this unlisted POC and stays recorded; permission is needed before going past it. Do not upgrade a status without evidence. |
| `tos_note` | Date checked, robots result, the clauses read, what is and is not requested, POC-only status, who has been asked. |
| `permission_asked_at`, `permission_contact` | Fill in when someone is actually asked; permission is data. |
| `attribution_required` | The credit line shown in the README and About page. States that every listing links back (`EventCandidate.ticket_url`). |
| `rate_limit_per_sec` | Requests per second for this source's `HttpClient`. |
| `requires_browser` | `false`. A source that needs a browser is not supported. |
| `reliability_prior`, `jsonld_trust` | `null` until measured. |
| `enabled` | `false` delists the source's rows for the run's city and fetches nothing. |
| `cities` | Required on every enabled source: the cities it serves, the per-city rollout gate. Every entry point calls `require_city` and exits non-zero for any other city. |
| `harvest_target` | The make target that harvests it, `harvest-<name>`; `harvest-all` runs it. There is no per-source Makefile target: the `harvest-%` rule calls `adapters/cities.py run`, which finds the source by this key. |
| `harvest_module` | The module `make harvest-<name>` runs, with `--source-config` and `--city-slug`. |
| `harvest_options` | Optional. The make variables the adapter's CLI takes, from `max_pages`, `dev_cache` (the default), `max_feeds`, `days`, `max_requests`, `max_documents`, `force`, `platform`, `max_accounts` (`HARVEST_OPTIONS` in `cities.py`). A new flag is one line there. |
| `linker` | Which projection linker reads the rows: `crawl` (everything HTML-crawl shaped, Sportas and booking too), `openactive`, `ical`, `ticketmaster`, `timetables`, or `none` (a venue seed). Required on an enabled source, or `project.run` refuses to start. Files under `discovered/` are `crawl` without saying so. |
| `readme_kind`, `readme_terms` | The source's row in the README table (`make readme-sources` regenerates it). `readme_terms` replaces the bare `tos_status` when the terms need more than one word. |
| `user_agent` | Optional override, honoured by the crawl `main()` only. |
| `crawl:` | Crawl sources. `sitemap_urls`, `page_url_pattern`, `city_url_pattern` (with `{city}`), `city_url_tokens`, `max_pages`, `type_tags`, `lastmod_window_days`, `drop_past_events`. Unknown keys fail the load. |
| `graphql:` / other blocks | Adapter-specific, kept in `SourceConfig.extra` (Sportas `city_slug_tokens`, booking `window_days`). |

- Per-city token maps (`crawl.city_url_tokens`, `graphql.city_slug_tokens`) hold the city's name in the source's own URLs or API. `cities:` must equal the token map's keys exactly; the loader refuses a mismatch. A city with several tokens uses a regex alternation (Dice `nyc`).
- Adding a city to a source is adding it to `cities:` once its tokens cover it. Nothing city-specific goes in code.
- `max_pages` bounds pages fetched per run, `--max-pages` overrides it. A first run should be small.
- `drop_past_events: true` for a source whose pages still carry finished events.
- `type_tags` maps the source's own schema.org subtype to closed-vocabulary tags. Map only unambiguous subtypes; an unmapped one yields no tag.

## 4. Output contract

An adapter writes `source_event` rows through `upsert_source_event` and stops there; `project/` builds events. The row's `payload` is a normalised `EventCandidate` (`schema/candidate.py`), never the source's shape; the source's own data goes in `raw_payload`.

- Title and start. `title` 3 to 200 characters. `Occurrence.starts_local` is naive city wall clock. `time_precision` is `exact`, `hour` or `day`; use `day` when the source gives only a date (JSON-LD does this automatically for a date without `T`). Never store midnight for "no time".
- End. Set `ends_local` only when stated and after the start (Sportas drops an end that is not later).
- Venue. `venue_name`, `address`, `postcode` as published. Coordinates are not on the candidate: they go in `raw_payload["_crawl"]["point"]` as `[lat, lon]` (`RAW_PAYLOAD_CRAWL_KEY`), read at harvest, and `project/crawl_link` re-checks them against the city boundary. A source with no coordinate lands with no `geog` until `make seed-crawl-venues` geocodes its venue names (`harvest-all` runs it).
- Price. `price_state` is `known`, `unknown` or `free`. A price of 0 is not proof of free: JSON-LD `0` becomes `unknown` unless the page says "free entry" and the page describes one event (`guards.price_guard`). Mark `free` only when the source's own ticket offers are all free (Luma `_all_offers_free`). Sportas maps price 0 to `unknown`. `price_min`/`price_max` are only for known prices.
- Currency. Leave `currency` as `None` when the source does not state one; projection applies the city's currency. When stated it is an uppercase ISO code (`EventCandidate` normalises it, anything that is not three letters becomes `None`).
- Description, `image_url`, `age_min`, `is_sold_out`, `is_cancelled`: as published. Description is capped at 4000 characters.
- Categories. Put the source's own vocabulary in `tags` (closed vocabulary `Tag`); free text in `suggested_tags`; adapter rules in `rule_tags`. Never invent a default tag.
- Link back. `ticket_url` is the public page for the event, always. Never an API URL, never a URL with a key or token. An event read from a downloaded document (PDF, spreadsheet, image) links to the public URL the document was fetched from (the timetables `source_url`), never a local file path, so users can check the event is real before committing time. A document source with no public URL is not ready to ship.
- Identity. `observation_key` is the source's own stable id for the event (Dice's id prefix, Luma's `@id` path, Sportas' game id, `<platform>:<account>:<id>` for booking). Not the slug, not a title, not a hash of fetched text, unless nothing else exists (`content_observation_key`). `source_native_id` is the id or URL the linker groups by. The same event must get the same key on every run and on every page it appears on.
- Online-only. `attendance_mode` `online` needs an `online_url`. `upsert_source_event` raises `OnlineOnlyEvent` for an online-only candidate and writes nothing; the caller counts it (the crawl `run_harvest` does; an API adapter must catch it). Hybrid (`mixed`) events with a physical venue are kept.
- Past. Do not store finished events: set `drop_past_events` for crawls, check the end (or end of the start day) in an API adapter (Sportas `skip_reason`).
- Personal data is never stored. No organiser, host, speaker, attendee or player names, emails or phone numbers, in the candidate or in `raw_payload`. Whitelist the fields you select from an API instead of dropping the bad ones (Sportas requests game-level fields only). For JSON-LD strip `Person` nodes and `email`, `telephone`, `faxNumber` (Luma `_without_personal_data`). Scrub emails from descriptions. Organisations are fine.

## 5. Correctness rules

- Only a complete run delists. A run is complete when it looked everywhere an event of its city could be: every discovered URL fetched, no cap hit, no failure, no robots refusal, no cache replay (`CrawlStats.run_complete`; Sportas needs the last page, no error, no replay). Capped, failed or replayed runs call `retract_unseen(..., complete=False)` and delist nothing.
- Event-page sources (`listing_pages = False`) also delist when their own page 404s/410s or no longer carries the event.
- Listing-page sources must set `listing_pages = True`. An event missing from one listing may be live on another, so it is delisted only by a complete run, never by its own page vanishing.
- Every row records the city that first observed it (`source_event.city_id`): pass `city_id=ctx.city.id` to every `upsert_source_event`. Every delist, link and geocode step is scoped to that column (`retract_unseen`, `delist_missing`, `retire_page`, `delist_city_rows` all take or derive a city). A run for one city never delists, links or geocodes another's rows. Only a feed tombstone (`mark_source_event_delisted`) is unscoped.
- Scope a delisting to what the run actually covered: an API run scopes by the source's own city id (Sportas `scope_sql`), a booking run by account, a crawl by the city's pages.
- Bound recurring sessions to a window. A daily class must not become hundreds of occurrences: keep occurrences that have not ended and start inside `window_days`, at most 64 (`booking/platforms/base.py` `bound_occurrences`).
- Year-less dates ("29 September") resolve to the next occurrence, with the reference date injected, never `date.today()` inside parsing (`parse/dates.py`).
- Time zones come from the page's own offset (converted to the city zone, `jsonld._parse_dt`) or the city's tz (`ctx.city.tz`). A time with no offset is that city's wall clock. UTC from an API is converted with `ZoneInfo(ctx.city.tz)`. Never the server's zone, never a literal zone name in code.
- No network or side effects in projection. Adapters fetch and store; `project/` only reads `source_event`. Geocoding is a separate seed step.
- Honour conditional requests: pass stored validators, treat 304 as "confirmed", never replay a cached page as a fresh observation. `DEV_CACHE=1` replays confirm nothing and block delisting.
- A page without usable markup is counted (`pages_without_events`), not escalated to a model on the JSON-LD path.
- Guards abstain rather than invent: listicle titles and listing URLs return `Abstain` (`extract/guards.py`).

## 6. Tests

No network, no live site. Use a scrubbed fixture (a trimmed real page or response; replace people's names, emails and phones with placeholders) under `tests/fixtures/`, and an injected clock (`adapter.clock`) so past-drop and window tests do not depend on today. Database tests use `db_conn_no_commit` and `adapters/tests/support.insert_city` for a second city. Models to copy: `luma/tests/test_adapter.py` (crawl, with a fake HTTP), `sportas/tests/test_adapter.py` (API), `crawl/tests/test_run_harvest.py` (run harness).

Cases every adapter needs:

- Parsing: a full event maps to the expected title, start, end, venue, address, price, currency, tags and link back.
- Time zones: one summer (BST) and one winter (GMT) event, and for an API one across the DST change; date-only gives `time_precision` `day`.
- Past events are dropped.
- Online-only events are skipped, a hybrid one is kept.
- City filtering: another city's URLs or rows are not selected; a second city's config selects its own pages.
- Identity: the same event gets the same key across runs and across pages, and survives a changed URL slug or title.
- Price: zero is not free; free only when the source says so.
- No personal fields: no `Person` nodes, host or attendee names, emails or phones reach the payload or `raw_payload`.
- Link back is the public page, not an API URL. For document sources it is the document's public URL, never a `file:` path, and config without one fails to load.
- A capped, failed or replayed run never delists.
- A complete run delists an event that has gone, and a later sighting relists it.
- Cross-city isolation: a complete run for one city delists nothing of another city's.
- The shipped YAML loads, is not `refused`, and `listing_pages` matches the page shape.

Then, before finishing:

- `make typecheck` with no new diagnostics. New adapter directories are strict by default and never baselined; `scripts/typecheck.py` derives the list, there is nothing to add. Fully annotate new functions; do not grow `ty-baseline.txt`.
- `uv run pytest`.

## 7. Wiring and rollout

- Registry. Importing a module under `adapters/` runs `@register`; discovery walks them all (skipping tests and any underscore-named package, so `_template/` is never registered). No shared code is edited.
- Registration is the YAML. `harvest_target`, `harvest_module` (and `harvest_options` if the adapter takes more than `--max-pages` and `--dev-cache`), `linker` and `readme_kind` in `packages/sources/<slug>.yaml` are all there is: no Makefile target or `.PHONY` entry, no list in `project/run.py`, no `STRICT` entry, no hand-edited README row. `uv run pytest src/locale_pipeline/adapters/tests/test_source_registry.py` fails when an enabled source lacks a linker, a real harvest module or a README row, or when the README table is stale (`make readme-sources`).
- Linking. `project.run` reads every source YAML and runs the linker its `linker:` names. A crawl-shaped source (crawl, Sportas, booking) is linked by `project.crawl_link`; OpenActive, iCal, Ticketmaster and timetables have their own in `project/link.py` and at most one source each.
- `cities:`. Start with the one city you tested; add others one at a time once the token map covers them and a trial for that city looks right.
- Trial run, one city, small:
  `make harvest-all CITY=london HARVESTS=harvest-<slug> MAX_PAGES=30`
  This also runs `seed-crawl-venues`, `audit-venue-coordinates` and `refresh` for the city. Do not run it while another harvest holds `var/harvest.lock`.
- Read the report. Crawls print: URLs discovered, in city and over the limit; pages fetched, 304s, 404/410s, robots refusals, failures; JSON-LD hit rate; events extracted, past, abstained and online-only; events with and without a coordinate; the zero-length warning (start probably holds the end time); rows delisted; and, for listing sources, whether the run was complete. Check: the hit rate is near what you expected, nothing is refused by robots, no personal names appear in a sample of `raw_payload`, start times and zones look right on a few events, prices are not wrongly free, most events have a coordinate or a resolvable venue.
- Then a full run (`FULL=1`, or without `MAX_PAGES`) for that city, and `make refresh`.
- One city at a time, and one harvest at a time: sources share hosts and the Ticketmaster quota.
- About credits come from the `source` row the harvest upserts from the YAML (`display_name`, `attribution_required`), so they update on the first run. The README source table is generated from the YAMLs.

## Page store and reparse

`upsert_fetched_page` keeps every fetched body gzipped under `var/pages/` (`LOCALE_PAGE_STORE` moves it, `off` disables it), named by its sha256 and referenced from `fetched_page.raw_ref`. An adapter that stores its pages through `upsert_fetched_page` gets this for free; the test suite points the store at a temp directory.

Retention, applied by `uv run python -m locale_pipeline.adapters.pagestore prune [--max-age-days 30]` (run it at the end of `harvest-all`; it prints the bytes freed):

- a page keeps only its latest body; the old one goes when the hash changes and no other page shares it;
- a body goes when its page was last fetched more than 30 days ago, or every row last seen on it has been delisted for more than 30 days;
- files no page references go (unless younger than an hour).

`uv run python -m locale_pipeline.adapters.crawl.reparse --source <slug> --city-slug <city>` re-runs extraction over a crawl source's stored bodies with no network. Rows are written with `confirmed=False`: content is refreshed, but nothing is confirmed, relisted or delisted. Only `CrawlAdapter` sources and discovered sites can be reparsed; the other adapters store bodies but have no page-level extractor to re-run.

## 8. Checklist

```
[ ] robots.txt fetched and read for our User-Agent; no disallow or bot block on the paths used
[ ] terms read; grey recorded as grey, explicit ban recorded as prohibited (POC only, permission line in BACKLOG)
[ ] no login (or a built-in guest flow with the user's sign-off); internal API only with sign-off, marked POC only in tos_note and BACKLOG
[ ] shape chosen: sitemap event pages, listing pages, API, platform reader or discovered site
[ ] packages/sources/<slug>.yaml: tos_status, tos_note, display_name, attribution_required, rate_limit_per_sec, max_pages, enabled
[ ] cities: lists exactly the cities in the token map; one city to start
[ ] harvest_target, harvest_module, linker and readme_kind set (no Makefile, run.py or typecheck.py edit); make readme-sources
[ ] slug, @register and require_city in every entry point
[ ] start in the city's wall clock with the right time_precision; end only if stated
[ ] venue name, address and coordinate ([lat, lon] in raw_payload["_crawl"]["point"])
[ ] price: zero is not free; currency uppercase or None
[ ] ticket_url is the public event page, no API URL or key; document sources link the document's public URL, never a file path
[ ] stable observation_key and source_native_id; survives a slug or title change
[ ] online-only skipped and counted; past events dropped
[ ] no personal names, emails or phones stored; API fields whitelisted
[ ] recurring sessions bounded to a window; year-less dates inferred from an injected date
[ ] city_id passed to every upsert and delist; every step scoped to the city
[ ] only a complete run delists; listing_pages = True for listing sources
[ ] tests: parsing, tz (BST and GMT), past, online, city filter, identity, no personal fields
[ ] tests: capped run never delists, complete run delists, cross-city isolation
[ ] make typecheck clean (new adapter directories are strict automatically)
[ ] uv run pytest passes
[ ] linked: `linker:` set in the YAML
[ ] trial: make harvest-all CITY=<x> HARVESTS=harvest-<slug> MAX_PAGES=30, report reviewed
[ ] full run for that city, then the next city
[ ] README table regenerated (make readme-sources)
```
