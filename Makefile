# goose and sqlc are `go install`-ed and not in the Arch repos, so GOPATH/bin
# must be on PATH. Everything else comes from the system packages.
export PATH := $(HOME)/go/bin:$(PATH)
# CITY is the one place the default city lives: every entry point takes --city-slug
# explicitly, and every city-scoped target below passes it.
CITY ?= london
CITY_ARG = --city-slug $(CITY)
DB_URL ?= postgres://locale:locale@localhost:5432/locale?sslmode=disable

.PHONY: db-up db-down db-reset migrate migrate-down migrate-status psql check-sql eval typecheck typecheck-baseline schema seed-city seed-venues seed-venues-osm seed-venues-from-sources seed-document-venues seed-crawl-venues audit-venue-coordinates openactive-catalogue discover-ical-venues discover-seed discover-probe discover-trial discover-approve discover-export harvest-discovered discover-report project dedup refresh bench golden-bootstrap harvest-all harvest-run harvest-cities harvest-cities-run crawl-report readme-sources install-services uninstall-services services-status portfolio-snapshot portfolio

# -h 127.0.0.1 forces TCP: pg_isready with no host defaults to the unix socket,
# and the postgres entrypoint's temporary initdb server also accepts unix-socket
# connections while running init scripts. A socket-only check reports ready
# during that phase, before the real TCP server is listening; don't drop the
# -h, it looks like a harmless simplification but reintroduces the race.
# Timeout after 30s and fail loudly instead of hanging or racing migrate.
db-up:      ; docker compose up -d db && docker compose exec -T db sh -c 'for i in $$(seq 1 30); do pg_isready -h 127.0.0.1 -U locale -d locale >/dev/null 2>&1 && exit 0; sleep 1; done; echo "db-up: postgres not ready on TCP after 30s" >&2; exit 1'
db-down:    ; docker compose down
db-reset:   ; docker compose down -v && $(MAKE) db-up && $(MAKE) migrate
migrate:    ; goose -dir db/migrations postgres "$(DB_URL)" up
migrate-down: ; goose -dir db/migrations postgres "$(DB_URL)" down
migrate-status: ; goose -dir db/migrations postgres "$(DB_URL)" status
psql:       ; docker compose exec db psql -U locale -d locale

# Fails loudly if any migration is invalid. Run after every schema change.
check-sql:  ; $(MAKE) db-reset && $(MAKE) migrate-status

eval:       ; uv run python -m eval.harness.run

# ty over src, eval and scripts. Fails on any diagnostic not in ty-baseline.txt,
# and on any in the adapters that must be clean (see scripts/typecheck.py).
typecheck:  ; uv run python scripts/typecheck.py

# Rewrite ty-baseline.txt from the current diagnostics. Use it only to shrink
# the baseline after fixing entries, or after a deliberate decision to accept new ones.
typecheck-baseline: ; uv run python scripts/typecheck.py --update

# Regenerate packages/schema/event.schema.json, the SSOT for Go/TS codegen.
schema:     ; uv run python -m locale_pipeline.schema.export

# Seed `city` from OpenStreetMap/Nominatim, with the facts in packages/cities/$(CITY).yaml
# (query, tz, country). A new city is a new file there, not a Makefile edit.
seed-city:  ; uv run python -m locale_pipeline.seed.city --city $(CITY)

# Seed `venue` from the GLA Cultural Infrastructure Map.
# Also backfills venue.city_id against the city seeded above (ST_Covers); run seed-city first.
seed-venues: ; uv run python -m locale_pipeline.seed.cim $(CITY_ARG)

# Seed `venue` for CITY from OpenStreetMap (Overpass, one query per category inside
# the city's boundary relation, 10s apart, so it takes a few minutes): theatres, music
# venues, cinemas, bars, galleries, stadiums, libraries and the like, named features only.
# Idempotent: rows are keyed by OSM element id, and a feature that already matches a
# venue (same normalised name nearby) from any other source is skipped, not duplicated.
# Needs seed-city first. Always runs when called directly; MAX_AGE_DAYS=30 skips it when
# the city's OSM venues were refreshed more recently (harvest-all uses OSM_MAX_AGE_DAYS).
# ODbL: OpenStreetMap contributors, credited on the About page. DEV_CACHE as below.
seed-venues-osm:
	uv run python -m locale_pipeline.seed.osm_venues $(CITY_ARG) \
		$(if $(MAX_AGE_DAYS),--max-age-days $(MAX_AGE_DAYS),) $(if $(DEV_CACHE),--dev-cache,) \
		$(foreach c,$(CATEGORY),--category $(c))

# Create venue rows from the venue names and points sources state themselves, for
# sources marked `venue_coordinates_trusted: true` in packages/sources/*.yaml (default
# false) and serving CITY. Reads only source_event rows stamped with CITY; a venue is
# created only where no existing venue matches (so run seed-venues-osm and seed-venues
# first), with geocode_source='source:<slug>'. No network. Then prints near-duplicate
# venues in CITY (similar names within 150 m); it merges nothing.
seed-venues-from-sources:
	uv run python -m locale_pipeline.seed.source_venues $(CITY_ARG)
	uv run python -m locale_pipeline.seed.venue_duplicates $(CITY_ARG)

# Geocode the venues named by curated `documents:` entries and upsert a venue
# row each: the step that puts timetable occurrences
# on the map. Nominatim, cached, 1 req/s; re-runs hit no network at all.
# Refuses an ambiguous or out-of-boundary geocode and exits non-zero rather
# than placing a venue it had to guess at. Needs the asserted city seeded
# first (make seed-city CITY=<slug>).
seed-document-venues:
	uv run python -m locale_pipeline.seed.venues \
		--source-config packages/sources/community-timetables.yaml

# Geocode the venues of crawled events that published no coordinate (Meetup)
# and insert a venue row each, so `make project` can put those events on the
# map. Same rules as seed-document-venues (Nominatim, cached, 1 req/s,
# refuses ambiguous or out-of-boundary results) and it reports every refusal.
# CITY picks the city (default london); SOURCE limits it to one crawl source.
seed-crawl-venues:
	uv run python -m locale_pipeline.seed.crawl_venues \
		$(CITY_ARG) $(if $(SOURCE),--source $(SOURCE),)

# Check the venue coordinates sources state (Ticketmaster) against the venue
# table and the geocoded stated address, and record the ones that are wrong in
# venue_coordinate_check; `make project` then uses the corrected point.
# Nominatim, cached, 1 req/s. Run after harvests and seed-venues, before project.
# CITY picks the city (default london).
audit-venue-coordinates:
	uv run python -m locale_pipeline.seed.coordinate_audit $(CITY_ARG)

# List OpenActive publishers/feeds (discovery only, no DB, see catalogue.py).
openactive-catalogue: ; uv run python -m locale_pipeline.adapters.openactive.catalogue

# harvest-<name>: any source whose YAML in packages/sources names it as `harvest_target`
# (with `harvest_module` and optionally `harvest_options`; see adapters/cities.py). There
# is no per-source target: adding a source adds no line here. Explicit targets
# (harvest-all, harvest-discovered, ...) take precedence over this rule.
#
# Every harvest fetches live: conditional GETs where we hold validators, robots.txt and
# sitemaps kept for a day. DEV_CACHE=1 is development only: it replays any URL from
# var/cache forever, and replayed pages confirm nothing and block delisting.
# Variables, each passed only to adapters that list it in `harvest_options`:
#   MAX_PAGES      pages fetched this run (default: the YAML's crawl.max_pages; unset for a
#                  full drain of an API source). A capped run never delists.
#   DEV_CACHE      as above
#   MAX_FEEDS      (ical) feeds fetched this run
#   DAYS, MAX_REQUESTS   (ticketmaster) horizon in days, API requests this run
#   MAX_DOCUMENTS, FORCE (timetables) documents this run; FORCE=1 re-extracts unchanged ones
#   PLATFORM, MAX_ACCOUNTS (booking) one platform; cap on accounts read
harvest-%:
	uv run python -m locale_pipeline.adapters.cities run $@ --city $(CITY)

# Probe venue websites for a calendar feed and record results in `venue_feed`.
# Bounded by default (LIMIT=25): these are real,
# often-dead third-party hosts, not our infrastructure.
# Resumable: a venue with any venue_feed row already is skipped on the next run.
discover-ical-venues:
	uv run python -m locale_pipeline.adapters.ical.discover $(CITY_ARG) --limit $(if $(LIMIT),$(LIMIT),25) $(if $(DEV_CACHE),--dev-cache,)

# Discovery crawler (PLAN.md 5.3.1), steps 1 to 5. CITY picks the city (default london).
#
# Collect candidate business sites into `candidate_site` from organiser links in
# source_event and from OpenStreetMap (Overpass, one query per category, so it
# takes a few minutes and pauses between requests). Re-runs only add what is new.
# MANUAL=<url> adds one site by hand.
discover-seed:
	uv run python -m locale_pipeline.discovery.seed $(CITY_ARG) \
		$(if $(MANUAL),--manual $(MANUAL),) $(if $(DEV_CACHE),--dev-cache,)

# Probe unprobed candidates for cheap event signals: at most 5 requests per
# site, robots.txt first, each domain at most one request every 2s. Bounded by
# default (LIMIT=50). DOMAIN=<d> re-probes that one site.
discover-probe:
	uv run python -m locale_pipeline.discovery.probe $(CITY_ARG) \
		--limit $(if $(LIMIT),$(LIMIT),50) $(if $(DOMAIN),--domain $(DOMAIN),) $(if $(DEV_CACHE),--dev-cache,)

# Trial extract, primary-source test and auto-approval for probed, robots-allowed
# sites scoring at least MIN_SCORE (default 3): at most 3 pages each (an .ics link
# first, then the events page), JSON-LD or iCal else the local model (LLM_TIER1_*
# in .env; sites needing it are recorded llm_unavailable when it is down). Trial
# events are stored in candidate_trial_event, never as source_event. Bounded by
# default (LIMIT=20). DOMAIN=<d> re-trials that one site. Manual decisions win.
discover-trial:
	uv run python -m locale_pipeline.discovery.trial $(CITY_ARG) \
		--limit $(if $(LIMIT),$(LIMIT),20) $(if $(MIN_SCORE),--min-score $(MIN_SCORE),) \
		$(if $(DOMAIN),--domain $(DOMAIN),) $(if $(DEV_CACHE),--dev-cache,)

# Re-apply the auto-approval rules to every trialled site, e.g. after editing
# the approvals YAML. Sites with a manual decision are left alone.
discover-approve:
	uv run python -m locale_pipeline.discovery.approve $(CITY_ARG)

# Write packages/sources/discovered/<slug>.yaml for each approved site, in the
# crawl mode its trial read it by (jsonld, ics or llm_listing). Existing files are
# kept; a site that is no longer approved has its file set to enabled: false.
discover-export:
	uv run python -m locale_pipeline.discovery.export $(CITY_ARG)

# Harvest every generated discovered-site source tagged for CITY through the crawl adapter, one
# page each at 0.5 req/s: JSON-LD, an iCal feed, or a listing page read by the
# local model (LLM_TIER1_* in .env; an unchanged page costs no model call, and
# with the model down those pages are left as they were and nothing is delisted).
# A disabled file delists its site's rows. A failing site does not stop the rest;
# the target exits non-zero if any failed. DEV_CACHE as above.
harvest-discovered:
	files=$$(uv run python -m locale_pipeline.adapters.cities discovered --city $(CITY)) || exit 1; \
	fail=0; for f in $$files; do \
		uv run python -m locale_pipeline.adapters.crawl.generic --source-config $$f $(CITY_ARG) \
			$(if $(DEV_CACHE),--dev-cache,) || fail=1; \
	done; exit $$fail

# Write var/discovery/report.<city>.md and merge packages/discovery/approvals.<city>.yaml.
# Decisions a reviewer filled in there are applied back to candidate_site.
discover-report:
	uv run python -m locale_pipeline.discovery.report $(CITY_ARG)

# Local-LLM throughput benchmark: samples N venue websites,
# fetches politely, and reports pages/hour, reachability, JSON-LD free-lunch
# rate and VRAM used. N/SEED override the sample size/seed (defaults 150/42).
bench:
	uv run python -m eval.bench.run --n $(if $(N),$(N),150) --seed $(if $(SEED),$(SEED),42)

# Harvest free golden-set labels from pages carrying `Event` JSON-LD.
# N/SEED as above, default 400/42.
golden-bootstrap:
	uv run python -m eval.bench.golden_bootstrap --n $(if $(N),$(N),400) --seed $(if $(SEED),$(SEED),42)

# Harvest Ents24: sitemap discovery filtered to the city, one event page per
# request at 1 req/s. MAX_PAGES and DEV_CACHE as above.
harvest-ents24:
	uv run python -m locale_pipeline.adapters.ents24.adapter \
		--source-config packages/sources/ents24.yaml $(CITY_ARG) \
		$(if $(MAX_PAGES),--max-pages $(MAX_PAGES),) $(if $(DEV_CACHE),--dev-cache,)







# Regenerate the README source table from packages/sources/*.yaml (a test fails when it is stale).
readme-sources:
	uv run python -m locale_pipeline.adapters.readme_table

# Stage 1: link accumulated source_event rows into event_source_link and
# rebuild event/event_occurrence. Run after a
# harvest. DRY_RUN=1 runs the full projection and rolls back at the end.
project:
	uv run python -m locale_pipeline.project.run $(CITY_ARG) $(if $(DRY_RUN),--dry-run,)

# Stage 2, shadow mode: sweep for duplicate candidates and write
# merge_candidate rows. Merges nothing. Run after `make project`.
# CITY= limits the sweep to one city's events; without it every enabled city is swept in turn.
dedup:
	uv run python -m locale_pipeline.dedup.run $(if $(filter command line environment,$(origin CITY)),$(CITY_ARG),)

# Every harvest target whose source serves CITY (`cities:` and `harvest_target:` in
# packages/sources/*.yaml, plus harvest-discovered when discovered-site files are
# tagged for CITY; computed by locale_pipeline.adapters.cities, there is no list
# here), one job each, in parallel: each source is its own host with its own rate
# limit, and nothing changes within a source. A job's output goes to
# var/logs/<run timestamp>/<target>.log and its exit status and duration to
# <target>.status; a summary follows. One failing harvest does not stop the others.
# Then, in order and whatever failed: seed-venues-osm (skipped when the city's OSM
# venues are under OSM_MAX_AGE_DAYS old, default 30), seed-venues-from-sources (venues
# trusted sources state), seed-crawl-venues (geocode venues of newly crawled events),
# audit-venue-coordinates, refresh. Each downstream step is scoped to CITY. The target exits non-zero if
# any step failed. A failed or capped harvest never delists (see base.py), so
# running the downstream steps on a partial harvest is safe.
# Not included: discover-* (run them to find new feeds, sites and booking accounts)
# and anything disabled in packages/sources. A source that does not serve CITY is
# not run; run directly (`make harvest-dice CITY=nyc`) it refuses with a non-zero exit.
# A routine run is incremental: MAX_PAGES unset means each crawl source's yaml
# crawl.max_pages. FULL=1 lifts those caps (a very large MAX_PAGES; ticketmaster,
# ical, timetables and booking keep their own bounds). MAX_PAGES, DEV_CACHE and
# CITY pass through to every harvest that takes them. HARVESTS="harvest-sportas
# harvest-luma" runs a subset.
#
# Run one city's harvest at a time: sources share hosts and the Ticketmaster
# 5,000 calls/day quota, and rate limits are per process, not per host. A flock on
# var/harvest.lock makes a second harvest-all (or harvest-cities) refuse to start
# while one is running, with exit 75.
HARVEST_LOCK = var/harvest.lock
OSM_MAX_AGE_DAYS ?= 30
define with_harvest_lock
if [ -n "$$HARVEST_LOCK_HELD" ]; then $(1); else \
	mkdir -p var; flock -n -E 75 $(HARVEST_LOCK) env HARVEST_LOCK_HELD=1 $(1); rc=$$?; \
	[ $$rc != 75 ] || echo "harvest: another harvest is running (lock $(HARVEST_LOCK)); run one city's harvest at a time" >&2; \
	exit $$rc; fi
endef

harvest-all:
	@$(call with_harvest_lock,$(MAKE) --no-print-directory harvest-run)

# harvest-all without the lock; use harvest-all.
harvest-run:
	@targets="$(HARVESTS)"; \
	[ -n "$$targets" ] || targets=$$(uv run python -m locale_pipeline.adapters.cities targets --city $(CITY)) || exit 1; \
	[ -n "$$targets" ] || { echo "harvest-all: no source serves $(CITY)" >&2; exit 1; }; \
	run=var/logs/$$(date +%Y%m%dT%H%M%S); mkdir -p $$run; echo "city: $(CITY)  logs: $$run"; \
	$(MAKE) -k -j$$(echo $$targets | wc -w) --no-print-directory LOG_DIR=$$run \
		$(if $(or $(MAX_PAGES),$(FULL)),MAX_PAGES=$(or $(MAX_PAGES),1000000),) \
		$$(printf 'harvest-job/%s ' $$targets); \
	fail=0; printf '%-32s %-6s %s\n' TARGET EXIT SECONDS; \
	for t in $$targets; do \
		read rc secs < $$run/$$t.status 2>/dev/null || { rc=missing; secs=-; }; \
		printf '%-32s %-6s %s\n' $$t $$rc $$secs; \
		[ "$$rc" = 0 ] || fail=1; \
	done; \
	for t in "seed-venues-osm MAX_AGE_DAYS=$(OSM_MAX_AGE_DAYS)" seed-venues-from-sources seed-crawl-venues audit-venue-coordinates refresh; do \
		$(MAKE) --no-print-directory $$t || { echo "harvest-all: $$t failed" >&2; fail=1; }; \
	done; \
	uv run python -m locale_pipeline.report.crawl --city $(CITY) --markdown $$run/crawl-report.md --summary-only \
		|| echo "harvest-all: crawl report failed" >&2; \
	uv run python -m locale_pipeline.adapters.pagestore prune || echo "harvest-all: page prune failed" >&2; \
	[ $$fail = 0 ] || echo "harvest-all: failures, see $$run" >&2; exit $$fail

# Per-source status of the latest harvest run for CITY (read-only): what ran, what
# finished, new/delisted rows, live and mapped events, and flagged sources.
#   make crawl-report [CITY=london] [SINCE=30d] [MARKDOWN=path.md]
crawl-report:
	uv run python -m locale_pipeline.report.crawl --city $(CITY) \
		$(if $(SINCE),--since $(SINCE),) $(if $(MARKDOWN),--markdown $(MARKDOWN),)

harvest-job/%:
	@start=$$(date +%s); $(MAKE) --no-print-directory $* >$(LOG_DIR)/$*.log 2>&1; rc=$$?; \
	echo "$$rc $$(( $$(date +%s) - start ))" >$(LOG_DIR)/$*.status

# harvest-all for each city in CITIES, one after the other and under one lock, so
# two cities never share a host or the Ticketmaster quota at once. A failing city
# does not stop the rest; the target exits non-zero if any failed.
#   make harvest-cities CITIES="london nyc"
harvest-cities:
	@[ -n "$(CITIES)" ] || { echo 'harvest-cities: set CITIES, e.g. CITIES="london nyc"' >&2; exit 2; }; \
	$(call with_harvest_lock,$(MAKE) --no-print-directory harvest-cities-run)

# harvest-cities without the lock; use harvest-cities.
harvest-cities-run:
	@fail=0; for c in $(CITIES); do \
		echo "== $$c"; $(MAKE) --no-print-directory harvest-all CITY=$$c || { echo "harvest-cities: $$c failed" >&2; fail=1; }; \
	done; exit $$fail

# Everything downstream of a harvest, in order.
refresh:
	$(MAKE) project
	$(MAKE) dedup CITY=$(CITY)

# systemd user units (deploy/systemd): the API, web and ollama services plus the
# nightly and weekly harvest timers. Linked, not copied, so edits in the repo
# take effect after a daemon-reload.
SERVICES = locale-ollama.service locale-api.service locale-web.service
TIMERS = locale-harvest-nightly.timer locale-harvest-weekly.timer
UNIT_FILES = $(wildcard deploy/systemd/*.service deploy/systemd/*.timer)

install-services:
	systemctl --user link $(abspath $(UNIT_FILES))
	systemctl --user daemon-reload
	systemctl --user enable --now $(SERVICES) $(TIMERS)
	@echo "One-time, as root, so the units start at boot and outlive logout:"
	@echo "  sudo loginctl enable-linger $$USER"

uninstall-services:
	-systemctl --user disable --now $(TIMERS) $(SERVICES)
	rm -f $(addprefix $(HOME)/.config/systemd/user/,$(notdir $(UNIT_FILES)))
	systemctl --user daemon-reload

services-status:
	-systemctl --user --no-pager status $(SERVICES) $(TIMERS)
	systemctl --user --no-pager list-timers 'locale-*'

# Static portfolio demo of the web app (see apps/web/README.md). Both targets run in apps/web.
# Re-export the bundled London snapshot from the public read API (about 20 requests).
portfolio-snapshot:
	cd apps/web && node scripts/export-portfolio.mjs

# Static site into apps/web/build-portfolio. BASE_PATH='' serves from a domain root.
#   make portfolio BASE_PATH=/other
portfolio:
	cd apps/web && PORTFOLIO=1 $(if $(filter command line environment,$(origin BASE_PATH)),BASE_PATH='$(BASE_PATH)') npm run build && touch build-portfolio/.nojekyll
