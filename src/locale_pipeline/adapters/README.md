# adapters

One isolated module per data source. An adapter fetches from its source and writes `source_event` rows (plus `fetched_page` and `harvest_run`); it does not touch `event`, that is `project/`'s job. Fed by `packages/sources/<slug>.yaml`; consumed by `project/`.

- `registry.py`: `@register` and auto-discovery; importing a module under `adapters/` registers its adapter.
- `base.py`: `SourceAdapter` interface and the shared persistence helpers (upsert, delist, harvest runs).
- `http.py`: the shared polite HTTP client (rate limit, User-Agent, conditional GETs, optional dev cache).
- `config.py`: loader for the per-source YAML.
- `booking/`: the booking-platforms adapter and its per-platform readers.
- `crawl/`: shared base for HTML-crawl sources (sitemap discovery, JSON-LD extraction, delisting). An adapter sets `listing_pages = True` when its pages list many events (Luma, Meetup, discovered sites): such events are delisted only by a complete run that read every page in scope, never by their own page losing them. Event-page sources (Dice, DesignMyNight, Ents24) delist on a 404/410 or a page that lost its event.

- `cities.py`: which harvests a city runs, read from the YAMLs (`python -m locale_pipeline.adapters.cities targets --city x`); the Makefile keeps no list.

Cities. Every source declares `cities:` in its YAML (see `packages/sources/README.md`) and every entry point calls `config.require_city` before touching the network or the database: run directly for a city the source does not serve, it exits non-zero with a message. `make harvest-all` never reaches that refusal, it only runs the sources that serve its city. Entry points take `--city-slug` explicitly, with no default.

Delisting never crosses cities. `upsert_source_event(city_id=...)` sets `source_event.city_id` when it inserts the row (a later run for another city leaves it alone), and every delisting statement in `base.py` also requires it to match: `retract_unseen` (from the run's own `city_id`, which it requires), `delist_missing`, `retire_page` and `delist_city_rows` take a `city_id`. A run for one city therefore never delists a row first observed by another's, whatever the source-level scope (feed kind, sitemap pages, date window, account) says. The one unscoped delisting is a feed tombstone (`mark_source_event_delisted`), the publisher withdrawing an item for everyone. A row with no `city_id` is never delisted by a run; `scripts/stamp_source_event_city.py` sets it once for old rows.

`city_id` means "the harvest area whose run first observed this row" and nothing more. It does not say which map the event is on (projection decides that from the venue point and boundary), and it assumes no one-to-one link between an observation and a map city. A harvest area can be a town near a city: the same event may be observed by two areas, each keeps its own row's `city_id`, and `withdraw_unobserved_events` withdraws an event once every observation is delisted, whichever areas they came from.

Adding a source: read [docs/ADAPTERS.md](../../../docs/ADAPTERS.md) first (step zero, shapes, output contract, tests, rollout); start from `_template/`. In short, add `packages/sources/<slug>.yaml` (with `cities:`, `harvest_target:`, `harvest_module:`, `linker:` and `readme_kind:`), add a subpackage with a `SourceAdapter` subclass decorated with `@registry.register` (crawl sources subclass `CrawlAdapter`). Pass `city_id=ctx.city.id` to every `upsert_source_event` and delisting helper. No shared code is edited.

Current adapters: openactive (Better), ical (venue feeds, plus feed discovery), ticketmaster, timetables (curated PDF/image documents), dice, meetup, designmynight, ents24, luma, sportas, booking (the booking platforms small businesses embed, one reader per platform under `booking/platforms/`, fed by the discovery probe's widget URLs; only platforms whose robots.txt and terms allow it have a reader, the rest are recorded in `packages/sources/booking-platforms.yaml`).

Run with `make harvest-<slug>` (for iCal: `make harvest-ical`, `make discover-ical-venues`).
