# Locale

Locale is a non-profit, ad-free event map. It aggregates events from open data, APIs, feeds and public listing pages, links back to the original source of every listing, and shows them on a map with a list and filters. It is multi-city by design: London is the first city, not the product, and nothing city-specific is hardcoded.

Principles: no ads and no revenue; every event links back to its source; robots.txt and each source's terms are respected; zero running spend (free tiers, open data, a local LLM); user locations are never tracked or stored.

## Architecture

```
sources -> Python pipeline -> Postgres/PostGIS -> Go read API -> SvelteKit + MapLibre web app
           (src/locale_pipeline)  (db/)            (apps/api)     (apps/web)
```

The pipeline harvests raw observations, projects them into events and occurrences, and records duplicate candidates. The API only reads. The web app talks to the API and draws tiles from OpenFreeMap.

## Repository layout

- [apps/api](apps/api/README.md): Go read-only JSON API.
- [apps/web](apps/web/README.md): SvelteKit front end with MapLibre.
- [src/locale_pipeline](src/locale_pipeline/README.md): Python pipeline (adapters, extract, project, dedup, seed, discovery).
- [packages](packages/README.md): per-source YAML, classification rules, discovery config, generated schema.
- [db](db/README.md): Postgres migrations (goose).
- [eval](eval/README.md): extractor evaluation, benchmarks and source surveys.
- [docs](docs/PLAN.md): plan, decisions, API contract, backlog, surveys.
- `compose.yaml`: local Postgres/PostGIS container.

## Sources

Defined in `packages/sources/*.yaml`; this table is generated from them (`make readme-sources`). Terms status is the `tos_status` field; "grey" means the terms have no clear answer and nobody has been asked.

<!-- sources-table:start (generated: make readme-sources) -->
| Source | Kind | Terms |
|---|---|---|
| Better (GLL) — OpenActive | RPDE feed | open |
| Booking platforms | booking-platform accounts found by the discovery probe (Ticket Tailor public pages; Glofox class listings through its portal guest login; TicketSource and Bookwhen, prohibited, POC only) | grey |
| Cinema listings | Rio, Phoenix, Lexi, Prince Charles, Genesis, Castle and Garden: one film at one cinema is one event, its showings the occurrences, 14-day window | grey |
| ClassBento | sitemap crawl, `EducationEvent` JSON-LD | prohibited (terms 5.1), POC only |
| DesignMyNight | sitemap crawl | grey |
| Dice.fm | sitemap crawl, JSON-LD | grey |
| Ents24 | sitemap crawl | grey |
| Eventbrite | city page and sitemap crawl, JSON-LD | prohibited (terms 13.1), POC only |
| Fever | plan pages, read from the page state its front end embeds | prohibited (terms 8.1 E(vi)), POC only |
| Galaxy Digital volunteer portals | listing and need page crawl, dated volunteer shifts (Galaxy Digital portals; United Way of King County) | grey |
| GLA Cultural Infrastructure Map (London Datastore) | open dataset (venue seed) | open |
| Green City Partnerships | calendar and event page crawl, volunteer work parties (Green Seattle Partnership) | grey |
| London borough council event listings | listing pages of 17 boroughs (Greenwich is prohibited, POC only), local LLM vouches for rows (`london-council-listings`) | grey, Harrow open |
| Luma | city page and sitemap crawl, JSON-LD | grey |
| Meetup | city page crawl, JSON-LD | grey |
| Skiddle | sitemap crawl | grey, blocked by a WAF challenge, disabled |
| Sportas | public GraphQL listing | grey |
| Thames21 | events calendar list pages, JSON-LD (volunteering sessions) | grey |
| Ticketmaster Discovery v2 | API | allowed |
| Time Out London | sitemap crawl of editorial event pages | prohibited (terms 11.3), POC only |
| Venue iCal feeds (discovered) | iCal feeds | open |
| Venue timetable documents (curated) | curated documents, local LLM | ask |
| WeGotTickets | plain-text sitemap crawl, newest event ids first | grey |
<!-- sources-table:end -->

`prohibited` sources are harvested for this unlisted POC with an honest User-Agent, robots.txt and polite rates; a source that has actively refused us (`refused`) never runs. Permission is needed before going past the POC (`docs/BACKLOG.md`).

Not built: Obby (fake dates; covered through ClassBento), Partiful, Mindbody, Momence, and the large cinema chains. Disabled: the five London boroughs that block automated access (Barnet, Enfield, Lewisham, Merton, Newham; see `docs/outreach/london-councils.md`).

## Getting started

Prerequisites: Docker, [uv](https://docs.astral.sh/uv/), Go with `goose` on `PATH` (`go install`, the Makefile adds `~/go/bin`), Node and npm. Optional: [Ollama](https://ollama.com) for the timetable path, serving the models named by `LLM_TIER1_MODEL` and `LLM_TIER2_MODEL` in `.env.example`.

```sh
cp .env.example .env     # then edit; .env is gitignored
make db-up               # start Postgres/PostGIS
make migrate             # apply migrations
make seed-city           # city boundary from OpenStreetMap (CITY=<slug>, facts in packages/cities/<slug>.yaml)
make seed-venues         # venues from the GLA Cultural Infrastructure Map
make harvest-openactive-better MAX_PAGES=2
make harvest-ticketmaster
make refresh             # project, then dedup
cd apps/api && go run ./cmd/api      # API on :8787
cd apps/web && npm install && npm run dev   # http://localhost:5173
```

`TICKETMASTER_API_KEY` goes in `.env`. Never commit `.env` or any key.

## Common tasks

- `CITY=<slug>` picks the city for every city-scoped target (default `london`, set in the Makefile only; the Python entry points all require `--city-slug`).
- `make seed-city CITY=<slug>`: seed a city from `packages/cities/<slug>.yaml` (Nominatim query, timezone, country). A new city is a new file there plus its slug under `cities:` in each source YAML that serves it.
- `make harvest-<source>`: harvest one source (`openactive-better`, `ical`, `ticketmaster`, `timetables`, `dice`, `meetup`, `designmynight`, `ents24`, `luma`, `classbento`, `timeout-london`, `eventbrite`, `fever`, `skiddle`, `wegottickets`, `cinemas`, `sportas`, `booking`, `council-listings`) for `CITY`. It refuses with a non-zero exit if the source does not serve that city (`cities:` in its YAML). Most take `MAX_PAGES` to bound a run; `booking` takes `MAX_ACCOUNTS` and `PLATFORM`.
- `make harvest-all CITY=<slug>`: every harvest whose source serves the city (read from `packages/sources`, plus the discovered-site files tagged for it) in parallel (logs under `var/logs/<timestamp>/`, summary at the end), then `seed-crawl-venues`, `audit-venue-coordinates` and `refresh` for that city. Incremental by default; `FULL=1` lifts the per-source page caps; `HARVESTS="harvest-sportas harvest-luma"` runs a subset.
- `make harvest-cities CITIES="london nyc"`: `harvest-all` for each city, one after the other. Run one city's harvest at a time: sources share hosts and rate limits are per process, and every city draws on the same Ticketmaster quota (5,000 calls/day). `harvest-all` and `harvest-cities` take a lock on `var/harvest.lock` and exit 75 instead of starting while another is running.
- `make crawl-report CITY=<slug>`: per-source status of the latest harvest (finished or partial, new and delisted rows, live and mapped events, flags); read-only. `harvest-all` also writes it to `var/logs/<timestamp>/crawl-report.md`. `SINCE=30d`, `MARKDOWN=path`.
- `make refresh`: everything downstream of a harvest (`project`, then `dedup`) for `CITY`. Run after harvesting.
- `make discover-seed`, `discover-probe`, `discover-report`: find small businesses that publish events on their own site, then review the report.
- `make discover-ical-venues`: probe venue websites for calendar feeds.
- `make seed-document-venues`, `seed-crawl-venues`: geocode venues for timetable and crawled events.
- `make audit-venue-coordinates`: check source-stated venue coordinates and record wrong ones.
- `make eval`, `make bench`, `make golden-bootstrap`: extractor evaluation and benchmarks.

## Running it as a service

The site, ollama and the harvests run as systemd user units (`deploy/systemd/`), so they survive reboots and need no root beyond one command. Build the API and web first (`cd apps/api && go build -o ../../var/locale-api ./cmd/api`, `cd apps/web && npm run build`), stop any hand-started copies (they hold :8787, :3000 and :11434), then:

```sh
make install-services             # link the units, enable --now the three services and both timers
sudo loginctl enable-linger $USER # once, as root: start at boot and keep running after logout
make services-status              # status of every unit, then the timer schedule
```

- `locale-api` (:8787), `locale-web` (:3000, served over the internet by Tailscale Funnel) and `locale-ollama` (`ollama serve` as you, models in `~/.ollama`; not Arch's `ollama.service`). The API waits up to 60s for Postgres, which docker brings back at boot (`restart: unless-stopped`).
- Logs go to the journal: `journalctl --user -u locale-web -f` (likewise `locale-api`, `locale-ollama`, `locale-harvest-nightly`).
- After a rebuild: `systemctl --user restart locale-api` (or `locale-web`).
- Harvests: `locale-harvest-nightly.timer` runs a capped `harvest-cities` for london then nyc at 03:00 Europe/London, Monday to Saturday; `locale-harvest-weekly.timer` does the same with `FULL=1` on Sunday (several hours). They run at idle priority and share `var/harvest.lock`: a run that finds another harvest going exits 75 and is not counted as failed. Check with `systemctl --user list-timers 'locale-*'`.
- Run a harvest now: `systemctl --user start locale-harvest-nightly.service` (or `-weekly`), and follow it with `journalctl --user -u locale-harvest-nightly -f`. Per-source logs are still under `var/logs/`.
- Pause harvests: `systemctl --user stop locale-harvest-nightly.timer locale-harvest-weekly.timer` (until next login or boot), or `disable --now` to keep them off. Stop a running one with `systemctl --user stop locale-harvest-nightly.service`.
- Stop everything: `systemctl --user stop locale-web locale-api locale-ollama locale-harvest-nightly.timer locale-harvest-weekly.timer`. `make uninstall-services` disables and removes all of it.

## Tests

```sh
uv run pytest                     # Python (src and eval)
make typecheck                    # ty; fails on diagnostics not in ty-baseline.txt
cd apps/api && go test ./...      # Go; DB tests skip if Postgres is unreachable
cd apps/web && npm test           # web (vitest); npm run check for svelte-check
```

## Warnings

- `make check-sql` runs `make db-reset`, which wipes the database volume. Do not run it while anything else uses the database.
- `DEV_CACHE=1` on harvest and discover targets replays cached pages forever. It is for development only: replayed pages confirm nothing and block delisting.

## Docs

- [docs/PLAN.md](docs/PLAN.md): platform plan.
- [docs/DECISIONS.md](docs/DECISIONS.md): decision log.
- [docs/ADAPTERS.md](docs/ADAPTERS.md): how to build a source adapter.
- [docs/API.md](docs/API.md): read API contract.
- [docs/BACKLOG.md](docs/BACKLOG.md): backlog.
- [docs/SURVEY-MARKETPLACES.md](docs/SURVEY-MARKETPLACES.md): marketplace survey.
- [docs/SURVEY-COMMUNITY.md](docs/SURVEY-COMMUNITY.md): community source survey.
- [docs/REVIEW-01.md](docs/REVIEW-01.md): adversarial review of the plan.
- [docs/FIX-PLAN.md](docs/FIX-PLAN.md): prioritised fixes from the architecture review.
- [docs/outreach](docs/outreach): outreach material.
