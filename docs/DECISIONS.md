# Decision log

ADR-lite. One entry per decision that would otherwise get re-litigated. Newest last.
Detail lives in [`PLAN.md`](./PLAN.md); evidence lives in [`REVIEW-01.md`](./REVIEW-01.md).

Status: **accepted** · **provisional** (revisit at a named point) · **superseded**

---

## D1 — Locale is a non-profit public-interest project
**2026-09-09 · accepted**

No revenue, no ads, no ticket sales. Every listing links back to the original posting. Intended funding route is local government / sport & culture bodies (London Sport, GLA, Sport England, foundations).

**Why it matters beyond framing:**
- **Legal.** *Ryanair v PR Aviation* involved a commercial competitor **reselling** scraped data. A non-commercial project driving free referral traffic is a different fact pattern with no damages worth pursuing. ToS still binds — this is mitigation, not a defence — but realistic escalation moves from "injunction" to "IP block, or a yes if asked."
- **Licensing.** Skiddle's API is *"non-commercial use only"*; a genuine non-profit plausibly qualifies. Vercel Hobby and Stadia Maps non-commercial tiers reopen.
- **Acquisition.** A commercial scraper has no route to permission. A non-profit does — see D2.
- **Product.** Every incumbent has affiliate economics, so unmonetisable events (free pub quiz, council library talk, park run, community meeting) are absent from all of them. Locale has no reason to exclude them. **This is the structural moat and nobody with a revenue model can copy it.**

**Consequence:** a CIC (~£65, asset-locked) is needed before any funding application. Budget it before P3.

---

## D2 — Ask before scraping; a granted feed outranks everything
**2026-09-09 · accepted**

Venues and promoters want discovery — their problem is that nobody knows their event is on. A granted feed (iCal, RSS, CSV, JSON) beats a scraper on every axis: better data, zero ToS risk, doesn't break on redesign.

Track permission as data, not memory: `tos_status: ask → granted | refused` in `packages/sources/*.yaml`, with date and contact. Frontier priority sorts `open|granted` sources first and crawls them most often.

**First emails:** Skiddle (dev@skiddle.com, before P0), Sportas, ~20 independent venues.

---

## D3 — Category breadth is the day-one differentiator, not the tail
**2026-09-09 · accepted · supersedes part of the "worse Dice.fm" risk framing**

Earlier framing said the independent tail was the only real differentiation, making P0 look like a weaker Dice. That was too narrow. **OpenActive (sport/activity), council and library listings, and venue iCal feeds are categories Dice structurally cannot have** — Dice lists what Dice sells.

Those are also exactly the legally clean sources (D1). So the clean core is simultaneously the safe subset, the funding story, **and** categorically beyond every incumbent on day one, before any scraping happens.

**Consequence:** P0's exit criterion carries a claim, not just a count — *sport + community + culture + music in one place, which no incumbent has* — not merely "1,000 events on a map."

---

## D4 — Containerise the awkward and stateful; run natively what you edit
**2026-09-09 · accepted**

| Component | Where | Rationale |
|---|---|---|
| Postgres + PostGIS | **Container** (`postgis/postgis:16-3.4`) | Extension pain disappears; pinned version; `compose down -v` resets the world |
| Valhalla | **Container** | Effectively only distributed as one; freezes the fiddly tile-build step |
| Go API | Native dev, container deploy | `go run` is a 1s loop; Cloud Run wants the container anyway, so write the Dockerfile early |
| Python pipeline | Native (uv) dev, container deploy | Same |
| **Ollama** | **Native — explicitly not containerised** | GPU passthrough needs `nvidia-container-toolkit` and buys nothing; model blobs belong in `~/.ollama` |

**The Postgres container is a dev fixture, not a deployment path.** Prod is managed (Supabase/Neon). Keep schema identical; never rely on anything Supabase lacks.

---

## D5 — Plain SQL migrations with goose. Not Alembic.
**2026-09-09 · accepted**

Alembic couples the schema to SQLAlchemy and Python. There are **two** consumer languages and neither should own the DDL. This schema is also PostGIS-heavy — `geography(Point,4326)`, GiST indexes, `tstzrange` generated columns, partial indexes (`WHERE locked_by IS NULL`), NULL-safe uniques on `coalesce(...)` — most of which would end up inside `op.execute()` anyway, leaving Alembic as a version ledger with extra coupling.

**goose**: single static binary, plain `.sql` with `-- +goose Up/Down`, trivial in CI and containers, no runtime dependency on Go or Python despite being written in Go.

`atlas` is the upgrade path if declarative schema + drift detection is ever wanted. Don't start there.

---

## D6 — sqlc for Go; psycopg3 + Pydantic for Python. No ORM.
**2026-09-09 · accepted**

Write SQL; sqlc generates typed Go structs and methods. Combined with D5 this means **the SQL is the schema, Go types are derived, and nothing can drift.** A data pipeline doesn't need an ORM.

---

## D7 — Build order: schema → extractor + eval harness → LLM tier → crawler
**2026-09-09 · accepted · changes the order in PLAN.md §12**

The crawler is **not** the experimental component — fetching, robots and queueing are well-understood plumbing. The uncertain things are **extraction quality on the independent tail** and **dedup**.

Extraction can be tested with no crawler at all: `curl` ~50 pages to `eval/golden/pages/` (half tier-1 platforms, half independent venues) and build the extractor as a pure function over a saved file, scored by a harness against hand-labelled JSON. No network, no queue, no scheduling — deterministic and instantly re-runnable.

**This is also how the golden set actually gets built** — the thing `REVIEW-01.md` §A12 warns will otherwise be skipped under time pressure.

---

## D8 — Ollama first, behind an OpenAI-compatible interface
**2026-09-09 · accepted**

Ollama's structured-output support is real and it gets a working pipeline running in an hour. Swap to `llama-server` when throughput bites (see `PLAN.md` §7.2) — kept cheap by writing the client against the OpenAI-compatible `/v1/chat/completions` shape, which Ollama, llama.cpp and vLLM all speak. Swapping engines becomes a base-URL change.

```python
class Backend(Protocol):
    def extract(self, text: str, schema: dict) -> Candidate | Abstain: ...
# tier1 → local 4B · tier2 → local 12B · tier3 → Gemini
# all three consume the SAME JSON Schema from packages/schema/
```

`packages/schema/` earns its keep here: one Pydantic model produces Ollama's `format`, Gemini's `response_schema`, the Go structs and the TS types.

### Ollama config footguns on a 12 GB card

| Setting | Value | Why |
|---|---|---|
| `num_ctx` | set explicitly (2048 with windowing) | **Silently truncates with no error** — a 6k-token page gets cut and returns plausible garbage. Assert on input length |
| `OLLAMA_MAX_LOADED_MODELS` | `1` | Otherwise it keeps 4B and 12B resident together and OOMs a card that also drives the display |
| `OLLAMA_KEEP_ALIVE` | `30m` | Default unloads after 5 min; reloading a 12B costs seconds, repeatedly, in a paused batch job |
| `OLLAMA_NUM_PARALLEL` | `4`, then benchmark | Parallel slots share the context pool (`PLAN.md` §7.1) |

---

## D9 — Accepted findings from adversarial review #1
**2026-09-09 · accepted · full detail in [`REVIEW-01.md`](./REVIEW-01.md)**

Recorded here so they aren't re-opened:

- **`event_occurrence` with a `tstzrange` span, in P0.** Scalar `starts_at_utc` makes multi-day runs invisible to date filters. The only finding genuinely expensive to retrofit `[A1]`.
- **`event` is a pure projection** of `event_source_link` + `source_event.payload` + `event_override`. Re-crawl calls `recompute_event`, never the insert path. Plus `event_alias` and `event_merge_log` `[A4]`.
- **`confidence` split three ways** — `extraction_confidence` (calibrated, validatable), `corroboration` (int, not a probability), `last_confirmed_at`. "Likelihood of event happening" as originally specified is **cut**: it would have hidden the grassroots half of London behind `min_confidence` `[A5]`.
- **Same source + non-overlapping spans → never merge.** Without it, Ronnie Scott's 18:30 and 21:30 houses auto-merge at exactly 0.85 `[A6d]`.
- **Abstain-aware scoring** (`Σwᵢsᵢ / Σwᵢ` over available signals), logistic regression fitted on the golden pairs, thresholds re-derived after `[A7]`.
- **Blocking recall is a distinct mandatory metric.** Scorer recall is structurally blind to blocking failures `[A12]`.
- **`price_state(known|unknown|free)`, never a bool.** `lowPrice: "0"` routinely means waitlist or "not published" `[A10a]`.
- **Hash a normalised projection, not raw text**; instrument `parse_skip_ratio` per source `[A10c]`.
- **Window LLM input to ±600 tokens** around the date match; 4B default, 12B escalation; llama.cpp over vLLM `[A11][B8]`.
- **RA and Instagram cut.** DataDome 403 + CMA s.1 exposure; login wall + UK GDPR.
- **Dice re-tiered to best single source** — 6,253 measured London URLs, city in the slug, full JSON-LD, serves 200 to a bare Go client `[B7]`.
- **Legal reasoning rewritten around contract, not copyright** `[B2]`.
- **Meetup API dropped** (needs ~$55/mo Pro); sitemap route instead `[B4]`.
- **Deploy Cloud Run to europe-west1**, not europe-west2 `[B9]`. **Cloudflare Pages over Vercel** `[B1]`. **R2 custom domain required** `[B10]`. **Paid Gemini key** `[B11]`. **OS Places primary, Nominatim 4 req/min fallback** `[B5]`.

---

## D10 — Toolchain
**2026-09-09 · partial**

Installed to user space, no root (**not yet on `PATH` persistently**):

| Tool | Version | Location |
|---|---|---|
| Go | 1.27.1 | `~/.local/opt/go`, symlinked `~/.local/bin` |
| Node LTS | 24.21.0 | `~/.local/opt/node`, symlinked `~/.local/bin` |
| uv | 0.12.11 | `~/.local/bin` |
| goose | v3.28.0 | `~/go/bin` |
| sqlc | v1.31.1 | `~/go/bin` |

**Outstanding — needs root:**

```bash
sudo pacman -S docker docker-compose ollama-cuda
sudo systemctl enable --now docker
sudo usermod -aG docker $USER      # log out and back in
```

**Outstanding — no root needed:**

```bash
echo 'export PATH="$HOME/.local/bin:$HOME/go/bin:$PATH"' >> ~/.bashrc
uv python install 3.12 && uv python pin 3.12   # 3.14 is new enough that some C-extension wheels are missing
```

`ollama-cuda` (not plain `ollama`) for the RTX 4070.

---

## D11 — `venue_id` and `geog` live on `event_occurrence`, not `event`
**2026-09-09 · accepted · refines D9 / REVIEW-01 A1**

`PLAN.md` put `geog` on `event` and the span on `event_occurrence`. That is wrong on two counts:

1. **Correctness.** A festival occupies a different venue each day, and a postponed event is frequently relocated (Brixton Academy → Hammersmith). Location is a property of *when*, not of *what*.
2. **Indexability.** The hot query is bbox + date range. With `geog` and `span` on different tables no single index can serve it — a multicolumn GiST cannot span two tables. Putting both on the occurrence enables `gist(geog, span)`, which is the index the map and isochrone paths depend on.

So `event` carries identity (title, description, tags, price, urls, status) and `event_occurrence` carries spacetime (venue, geog, span, tz, precision, room, sold-out, cancelled).

`geog` is NULL only for purely-online occurrences — which is why the online blocking strategy has no geo predicate at all (REVIEW-01 A8).

---

## D12 — Extractor verified against a live page before any crawler exists
**2026-09-09 · accepted · evidence for D7**

Tier-0 extraction was run end-to-end on a real Dice event page with no database, queue or crawler. It returned title, **both** start and end time, venue, price and ticket URL correctly at zero token cost — and correctly returned nothing for the JS-rendered browse page rather than a false positive.

Confirms the ordering in D7: the crawler is plumbing, and the risky component can be tested and scored the day the repo is created.

---

## D13 — `src/` layout, one Python package, `packages/` reserved for neutral contracts
**2026-09-10 · accepted · revises PLAN.md §11**

Reviewed the tree before the first commit. Three problems with the original layout:

1. **`packages/` was lying about what it is.** Its stated purpose (D8, PLAN §6) is the
   *cross-language* contract — one definition feeding Ollama's `format`, Gemini's
   `response_schema`, the Go structs and the TS types. But `packages/schema/` held Python
   source. The one directory whose entire job is to be language-neutral was the one that
   wasn't, which guarantees someone later puts Go in it.
2. **`packages` and `services` are unsafe Python import roots.** They resolved only because
   the repo root happened to be on `sys.path`; `pyproject.toml` declared a distribution but
   had no `[build-system]`, so nothing was ever installed. Any service containerised with a
   different `WORKDIR` would break.
3. Two empty dirs (`db/queries`, `infra/docker`) would have vanished on clone — git does not
   track directories.

**Decision:** all Python lives in `src/locale_pipeline/`, installed editable via hatchling.
`packages/` holds only language-neutral artifacts, with `event.schema.json` **generated**
from the Pydantic models (`make schema`) rather than hand-maintained.

**`locale_pipeline`, not `locale`.** `locale` is a stdlib module. Because stdlib precedes
site-packages on `sys.path`, `import locale` resolves to the stdlib and `from locale.schema
import ...` fails outright — an unreachable package, not a shadowed one, which is a more
confusing failure than a name clash. The name also matches the distribution name, which is
the normal convention.

**Not done, deliberately:** no uv workspace, no per-service `pyproject.toml`. The pipeline
stages share nearly all dependencies; five lockfiles would be ceremony. Revisit only if
stages get deployed separately.

Done pre-commit because it costs a directory move and four import edits now, versus ~30
files mid-P1 — at exactly the moment the Go API arrives and forces `packages/schema/` to be
neutral anyway.

---

## D14 — Venue seed: union three GLA CIM releases, exclude the pubs
**2026-09-10 · accepted**

The Cultural Infrastructure Map is published as three independent releases and **the newest
is not a superset** — a fact worth stating plainly because the obvious implementation
(take the latest) silently loses the most valuable category.

| Release | Contributes | Licence |
|---|---|---|
| 2026 (`2rj5o`) | xlsx, 1,557 rows but production/workspace-heavy — only `theatre`, `dance_performance`, `arts_centres` (~326) are public venues. Carries postcodes. | metadata blank; Datastore default is OGL |
| 2023 (`23697`) | Theatres, cinemas, libraries, museums, galleries, music venues, nightclubs, LGBTQ venues, archives | **OGL v3** |
| 2019 (`2ko88`) | **Community centres (904)**, outdoor spaces, skate parks — appear in no later release | **OGL v3** |

Community centres exist *only* in the 2019 file, and they are precisely the D3 "community"
category no incumbent carries. Union all three, newest-wins, filling nulls from older rows
(the older CSVs have `website` where the xlsx does not) and collecting name spellings into
`aliases`.

**`Pubs.csv` (4,098 rows) is deliberately excluded.** Pub quizzes and pub live music are
exactly the unmonetisable events D1 identifies as the moat, so the temptation is real. But
the dataset notes say *"Contains CAMRA data"* — the sub-licence is not OGL and is
unresolved — and the data is from 2019. This is a D2 **ask** (email CAMRA), not a scrape.

**Postcodes are reverse-geocoded, because no CIM CSV has a postcode column** (0–37% is
recoverable from address text). That matters more than it sounds: `venue_ident_uix` is
`(name_norm, coalesce(postcode_norm,''))`, so with postcodes null the index carries
everything on name alone. Measured collisions: 30 names across 1,888 rows, most of them
*desirable* (Koko appears in both the theatre and music files and should merge), but
`brookside community centre` (Hillingdon **and** Wandsworth) and `rose theatre` (Richmond
**and** Bexley) are genuinely distinct venues that would have silently collapsed.
**postcodes.io** fills them: free, no key, OGL, 100 locations per request.

**Coordinates outrank postcodes when they disagree.** 6 of 3,305 rows sit >2km from their own
postcode centroid. Since a reverse-geocoded postcode is derived *from* the coordinate and can
never disagree, every such row is one where a *source* postcode contradicts a *source*
coordinate. `The Postal Museum` had a sign-flipped longitude in the GLA's own Archives file
(`+0.11384` for `-0.11408`) — repaired by flip-detection, not preserved as a second venue.
The other five are organisation HQ postcodes attached to building coordinates; the coordinate
is UPRN-derived and is what `ST_DWithin` actually uses, so the postcode is replaced.

**Prefer false splits over false merges.** ~30 duplicate `name_norm` groups survive and are
left alone. Most are correct — `white cube` is two real galleries; `barking`, `fulham` and
`dagenham` are each a library *and* a skate park sharing a place name. A false split shows
two pins and an event matches one of them; a false merge collapses two real venues into one
location and the map lies, which is unrecoverable at query time. Residual duplicates are
P1b's dedup problem, not the seed's.

**Verified outcome (2026-09-10).** 4,038 raw rows (2026: 326, 2023: 2,741, 2019: 971) →
**3,304 venues**. 1 coordinate repaired (the Postal Museum sign-flip), 7 source postcodes
discarded as HQ addresses, 101 raw-row postcodes unresolvable by postcodes.io. Every venue
has a postcode and a coordinate; **no venue is >2km from its own postcode centroid** (max
1,959m, Wimbledon Lawn Tennis Museum) and no coordinate-suffixed names survive to the final
set. Re-running the seed inserts 0 rows and leaves the count unchanged — idempotent.

Schema consequence: migration `00011` adds `website`, `uprn`, `borough`, `venue_type`.
`website` is the highest-value column — it is the seed list for per-venue feed discovery
*and* for the D2 permission emails (2,108 of 3,305 rows have one).

---

## D15 — OpenActive: SessionSeries is the event, ScheduledSession is the occurrence
**2026-09-10 · accepted**

Feeds verified live and **CC-BY 4.0** (`tos_status: open`). Data quality exceeds anything
scraping could produce: full `PostalAddress` with postcode, `organizer`, `activity`, plus
`eventStatus` and `remainingAttendeeCapacity` — a better cancelled/sold-out signal than the
§4.1 guards can infer from rendered text.

Three properties drive the adapter design:

1. **The two-feed join is mandatory.** `SessionSeries.eventSchedule` is a `PartialSchedule`
   with `startDate: 2022-11-08` and **no `endDate`** — recurring indefinitely. Occurrences
   cannot be materialised from it; `ScheduledSession` is authoritative and carries the real
   `startDate`/`endDate`, joined back via `superEvent`.
2. **RPDE feeds are ordered change logs, not snapshots.** Page one of Better's feed mixes
   2023- and 2026-dated sessions because ordering is by `modified`, not `startDate`. Drain
   the whole feed once, then poll forever from the `next` cursor (`afterTimestamp`+`afterId`).
   `state: deleted` items arrive with no `data`.
3. **Publishers are national, not London.** Page one of Better/GLL is Milton Keynes,
   Carlisle, Manchester, Cardiff, Plymouth, Bath. Geo-filtering is not optional.

**This maps onto the existing schema for free: one `SessionSeries` → one `event`; its
`ScheduledSession`s → many `event_occurrence` rows.** So the map shows one pin reading
"Yoga at Herne Hill — Saturdays 13:15" rather than 200 pins, and the A1 event/occurrence
split pays for itself a second time. Without that split, OpenActive would be unusable:
its content is overwhelmingly leisure-centre timetable (Swimming, Hatha Yoga, Body
Conditioning, Indoor Cycling), which is valuable as *sport* coverage but is not "what's on"
if rendered one pin per session.

---

## D16 — P0's exit criterion is a category claim, not an event count
**2026-09-10 · accepted**

D3 already says P0's exit carries a claim rather than a count. D15 makes the raw number
actively misleading: **Better/GLL alone plausibly clears "≥1,000 London events"**, and
hitting it that way would demonstrate nothing except that one national leisure operator
publishes an open feed.

Proposed replacement: *≥1,000 distinct events (series counted once, not per occurrence) with
≥150 in each of sport, community, culture and music.* That is the D3 claim stated as a
measurement, and it cannot be satisfied by any single source.

**Accepted 2026-09-10.** The exit criterion is now: *≥ 1,000 distinct events (series counted
once, not per occurrence) with ≥150 in each of sport, community, culture and music.*

---

## D17 — Cities are data. London is the first city, not the product.
**2026-09-10 · accepted**

Locale is a generic multi-city service; the goal is nearly all major cities, and smaller ones
if funding allows. That is an architectural constraint from today, not a later migration:
**no city may be hardcoded in logic**, and city identity — name, country, timezone, boundary —
is a row, not a constant.

**What this changed immediately.** `venue.city DEFAULT 'London'`, `venue.country DEFAULT 'GB'`,
`venue.tz DEFAULT 'Europe/London'` and `event_occurrence.tz DEFAULT 'Europe/London'` were
**dropped** (migration `00012`). Columns stay `NOT NULL`; callers must be explicit. A default
is exactly how a service becomes quietly single-city — every insert that forgets to say where
it is silently claims London, and nothing fails until the second city arrives and the data is
already wrong.

**`city` holds a real administrative boundary, not a bounding box.** London's bbox includes
chunks of Essex, Surrey and Kent; a bbox filter would ingest events from three counties and
call them London. `city.boundary` is `geography(MultiPolygon,4326)` with a GiST index, and
`venue.city_id` is assigned by `ST_Covers`.

**Boundaries come from OpenStreetMap via Nominatim**, because it is the only source that works
for *any* city on earth — verified live: Greater London (relation 175342, 12,919 points),
Manchester (146656), Lisbon (5400890). ODbL. Nominatim is a free community service, so: 1 req/s,
a real User-Agent, disk cache, and no bulk path. A UK-specific source (ONS, OS) would have been
easier and would have quietly re-lodged the London assumption one layer down.

**Timezone is never inferred from country.** It is an explicit argument validated against
`zoneinfo.available_timezones()`. Several countries span zones, and a wrong tz silently shifts
every event time in that city — a failure with no visible symptom until users miss things.

**Verified:** 3,304/3,304 venues matched the Greater London boundary, and `ST_Covers` correctly
*rejects* a Manchester coordinate — so the filter discriminates rather than matching everything.

**Consequence for the London-specific tooling in D14:** the GLA Cultural Infrastructure Map
(London only), postcodes.io (UK only) and OS AddressBase UPRN (UK only) are now understood as
*conveniences behind a pluggable interface*, never load-bearing. The globally-available
baseline for venue seeding is OSM/Overpass; CIM is a London enrichment on top of it.

---

## D18 — One module per source, discovered through a registry
**2026-09-10 · accepted**

Adding a data source must never mean editing shared crawler code. Each source is its own
module under `src/locale_pipeline/adapters/`, registered by a decorator and found by
`pkgutil` auto-discovery, with declarative per-source config in `packages/sources/*.yaml`.

**Why:** sources number in the hundreds by P3 and **each one breaks independently** — a site
redesign, a feed format change, an API deprecation. One file per source keeps a break local,
lets sources be enabled and disabled as data, and makes each testable in isolation. A shared
`if source == ...` dispatch would turn every source's failure into everyone's problem.

The framework — not each adapter — enforces the D2 permission gate: a source whose
`tos_status` is `refused` or `prohibited` cannot be harvested. Putting that check in the
adapters would make it a courtesy that a new adapter can forget; in the framework it is a
guarantee.

**Cursors are durable** (`00013_feed_cursor`, keyed `(source_id, feed_url)` since one source
publishes several feeds). RPDE is a resumable change log — an in-memory cursor would mean
re-draining hundreds of MB on every restart, and these are free community services.

---

## D19 — `source_event.payload` is the normalised candidate, not the source's own shape
**2026-09-10 · accepted**

`event`'s DDL already declares itself a *"PURE PROJECTION of event_source_link +
source_event.payload + event_override"*. That is only true if `payload` means the same thing
for every source. It did not:

| method | what was actually stored |
|---|---|
| `api` (OpenActive) | the raw schema.org RPDE item — `@type`, `superEvent`, `eventSchedule`, … |
| `ical` | an adapter-private dict — `{raw, recurrence_id, status, summary, uid}` |

Both adapters were already **building** `EventCandidate` objects and discarding them, using
them only for a console report. Projecting over that would have required per-source parsing
branches inside shared code — precisely what D18 forbids, and it would have grown a branch
per source forever.

**Decision:** `payload` holds the normalised `EventCandidate` (the Pydantic model that is
already the single source of truth, D8). `raw_payload` (migration `00015`) holds the
source-shaped record. The contract is enforced by a shared helper in `adapters/base.py`, not
re-implemented per adapter, so a third adapter cannot get it wrong by omission.

The schema had said so all along: `extraction_confidence` is documented as *"P(parsed fields
match the page)"* — **parsed**, not raw. The adapters simply hadn't honoured it.

**Raw is kept, not dropped.** `source_event` rows are immutable observations and that
immutability is what makes unmerge possible (A4). `fetched_page` currently stores only a
hash, not the body, so discarding raw would make any re-parse irreversible.

**Consequence:** the projection reads exactly one shape and knows nothing about any source.
Adding a source adds a file (D18) and changes no shared code — including the projection.

---

## D20 — The OpenActive series↔session join belongs in the database, not the harvest window
**2026-09-10 · accepted**

The adapter originally joined `SessionSeries` to `ScheduledSession` in memory, within one
harvest run. Measured: 25 of 1,000 series joined, 374 sessions orphaned.

That is not a tuning problem, it is structural. **RPDE orders by `modified`, not `startDate`**
(D15), so a series last touched in 2022 and a session touched last week are thousands of pages
apart. No window size fixes it, and a full drain doesn't either if the join is per-run.

**Decision:** both sides are persisted to `source_event`, and the join is a DB-side projection
over accumulated observations. An orphaned session — series never seen — is **counted and
skipped**, never emitted: without its series it has no title and no location.

Evidence that the change log really does reach far back: a harvest run today produced an
occurrence dated **2024-08-14**. The projection therefore also needs a staleness cutoff, which
is the same fact wearing a different hat.

---

## D21 — Occurrence dedup is cross-source only, and clusters anchor
**2026-09-10 · accepted**

A dedup bug in the projection silently destroyed ~85% of real occurrences: live
(non-cancelled, future) occurrences went **666 → 4,547** when fixed. Three linked defects,
each worth remembering because each looks reasonable in isolation.

**1. Single-linkage chaining.** Clustering compared each occurrence to the *last member* of
the growing cluster rather than its anchor, so with a 30-minute window, sessions at 09:00,
09:25, 09:50, 10:15 … chained indefinitely. A leisure centre's entire day collapsed into one
occurrence — 1,038 distinct start times became 465. **A cluster must never span more than
`tolerance` in total**, so compare against the anchor.

**2. Dedup must never run within one source.** Two distinct `ScheduledSession` `@id`s are the
publisher *asserting* these are different sessions; a 09:00 and a 09:15 swim slot are
separately bookable. Deduplication exists to reconcile **two sources describing the same
event**, not to second-guess one source about its own catalogue. Occurrences sharing a
`source_id` but carrying distinct `source_native_id`s are never merged, at any time distance.

**3. `is_cancelled = any(...)` is not "freshest wins".** One stale cancelled observation
poisoned a whole cluster permanently, even against fresher evidence that the event was on.
Event 525 projected 465 occurrences, **100% cancelled**, while its sources carried 18
`EventScheduled`. The rule is *freshest observation wins; `cancelled` only breaks a tie* —
the asymmetry being that showing a cancelled event that is on is a mild annoyance, while
sending someone across London to a cancelled one is not.

Tolerance narrowed 30 → 15 min: once dedup is cross-source only, the real spread is
doors-vs-stage-time (minutes), and a wide window is what made chaining dangerous.

**Not a bug — do not "fix" it later:** 471 occurrence pairs share an exact
`(event_id, starts_at_utc)`. Checked against raw: distinct `@id`s and distinct
`remainingAttendeeCapacity` (e.g. 20 vs 6) — genuinely concurrent bookable sessions at one
venue. Collapsing them for display is a serving-layer choice; the projection is right to keep
them distinct.

---

## D22 — A permanent attraction is a place wearing an event's clothes
**2026-09-18 · accepted**

Ticketmaster sells dated entry to permanent venues the same way it sells tickets to a gig, so
each day or timed slot arrives as a separate "event". Next week that is 244 slots for Twist
Museum, 165 for The View from The Shard, 7 for the Tower of London (one per day, forever).
Left alone these outnumber and bury the things a person actually chooses to go to.

**The distinction is whether the listing ends.** The Tower of London, the London Eye, Madame
Tussauds and Sea Life are open every day with no end date: they are **places**. *Ramses and
the Pharaoh's Gold*, *FRAMELESS 2026* and *David Bowie: You're Not Alone* run for a season and
close: they are **events**, and are exactly the multi-day case A1 was written for.

The schema already carries the distinction — `event.duration_kind` (`point` / `run` /
`open_ended`) exists and is, as of this decision, unused; everything is `point`.

**Decision:**
- Permanent attractions project as `duration_kind = 'open_ended'` and are **excluded from the
  default feed**, reachable only by explicit filter or direct link. Not deleted: someone
  searching "London Eye" should still find it.
- Time-limited exhibitions project as `duration_kind = 'run'`, carry the `exhibition` tag, and
  appear normally.

**Classification stays in the adapter, never in the projection** (D18/D19). Measured signal
quality on Ticketmaster, next 7 days:
- segment `Miscellaneous` — 18 events, nearly all attractions; misses Shrek's Adventure, which
  the publisher files under Arts & Theatre.
- title matching `standard|all day|admission|entry|experience` — 13 right, but wrongly catches
  *Faulty Towers the Dining Experience* (a show) and *Ultimate RnB Experience Live* (a gig),
  and misses The Shard and FRAMELESS entirely.
- **"open 6+ days a week" is not usable**: 31 West End shows clear that bar too — *The
  Mousetrap*, *Oliver!*, *The Book Of Mormon*.

So: segment as the primary signal, title pattern as a secondary, and neither alone.

**Deliberately unresolved:** private hire. Better's feed has **no "private" flag**, and the
obvious proxies fail — a ticket option carrying a group size fires on *Family Cycling*
(1 adult + 1 child), and "party" in a title catches *Mamma Mia! The Party*, *Abigail's Party*
and *The Freshers Frat Party*, all public. Only 3 series carry an offer literally named
"Party". See the open question in PLAN.md.

**Amended 2026-09-18 — collapse, not hide.** The rule above said permanent attractions are
*excluded* from the default feed. Measuring day-density (distinct local days carrying live
occurrences in a 30-day window) showed the same shape appears in Better's data far more often
than in Ticketmaster's: **55 Better events run 28+ days straight** — Swim For All, Soft Play,
Play Park, Public Skating — against 8 Ticketmaster attractions at 21+ days. Those Better
sessions are most of our sport count, and someone searching "swimming near me on Saturday"
wants them.

So the problem was never that these listings are *unwanted*, it is that they are **the wrong
shape**: 2,464 pins instead of one card. `duration_kind = 'open_ended'` therefore means
**collapse to a single card and rank below one-off events**, not hide. The London Eye and Swim
For All get identical treatment, neither disappears, and the map stops flooding.

Day-density is a **candidate signal only, never a classifier**, for two measured reasons:
- The threshold sits one day from a large true-negative cluster: attractions open 7 days a
  week reach 21+ days in 30, while West End theatre is dark one day a week and caps at exactly
  20 — Hamilton, The Lion King, The Mousetrap, Les Misérables and 17 others sit on 20.
- **Density measures our crawl, not the world.** Ticketmaster's ~1,000-result paging cap
  truncates the busiest attractions worst: The View from The Shard has 915 harvested
  performances but only **17 distinct live days**, FRAMELESS 18, Ramses 17. A low density is
  therefore never evidence *against* attraction-hood; it only fails to nominate.

**Amended again, same day — the horizon probe was built on a false premise.** D22 asserted that
"a permanent attraction sells a year ahead". Measured directly against the Discovery API on
2026-09-18, events on sale in a 7-day window at each horizon:

| group | +30d | +120d | +180d | +365d |
|---|---|---|---|---|
| The View from The Shard | 127 | 0 | 0 | 0 |
| Tower of London | 13 | 7 | 0 | 0 |
| Madame Tussauds | 7 | 0 | 0 | 0 |
| London Eye | 8 | 0 | 7 | 0 |
| **Hamilton** | 8 | 8 | 8 | **8** |
| The Mousetrap | 18 | 7 | 9 | 0 |
| Disney's THE LION KING | 8 | 7 | 8 | 0 |

**Exactly backwards.** Walk-in attractions release on a short rolling window; hit West End shows
batch-release a year at once. The probe measured *ticket-release policy*, which correlates with
a show's commercial confidence, not with whether the listing is a place. Implemented faithfully,
it classified Hamilton, Wicked and The Lion King as `open_ended` and the Tower of London and Sea
Life as `run`.

**The collapse amendment had already dissolved the question the probe was answering.** Once
`open_ended` means "one card, not 244 pins" rather than "hidden", permanence stops mattering.
What matters is **cadence shape**: does this listing sell many interchangeable slots per day, or
distinct performances people choose between? Ramses closes in months and still wants collapsing.

**Decision — two free, source-agnostic cadence signals, no API call:**

```
collapse (open_ended)  ⇔  weekday_coverage == 7  OR  slots_per_day >= 4
```

- **`slots_per_day`** catches timed-entry venues. Measured gap is wide: Twist Museum 34.2, The
  Shard 34.0, Ramses 12.1, FRAMELESS 12.1 / 8.3 — then **nothing until 2.4** (Titanique), with
  West End matinee weeks sitting at ~1.4. Crucially it **survives pagination truncation**,
  because the ~1,000-result cap drops trailing *days* while leaving early days intact.
- **`weekday_coverage`** catches all-day-ticket attractions that sell ~1 slot a day — Tower of
  London, Madame Tussauds, Sea Life, London Eye, London Dungeon, Paddington Bear, Shrek's
  Adventure. They cover all 7 weekdays; **every West End show covers exactly 6**, being dark one
  day. Measured: coverage 7 → 11 events, 9 of them attractions; coverage 6 → 42 events, all of
  them shows.

Each signal covers the other's blind spot, and neither can veto. Known limitation: heavily
truncated low-cadence attractions (Hampton Court, Kensington Palace, Chessington showed only 5
weekdays covered) are missed until harvest coverage improves — a harvest-completeness problem,
not a classification one.

The probe, its cache table and its budget reserve are removed. Day-density as a *count* is
superseded by weekday coverage, which measures the same thing without being distorted by how
much of the window we managed to fetch.

**Refinement, same day — count empty weekdays, not covered ones.** "Open all 7 weekdays" breaks
on a single closed date. Measured: **London Eye** appears on all 7 weekdays but is missing one
individual date, so a strict "present on every date of every weekday" test scores it 6 and files
it with the shows. A Christmas closure would do the same to any attraction whose span happened
to be thin on that weekday.

The distinction that actually holds is between a date and a weekday. A West End show is dark
*every* Monday for the whole month; an attraction closing on Christmas Day loses one Thursday out
of four. So count the weekdays that are **entirely empty**:

```
dark_weekdays = weekdays with zero occurrences across the group's observed span
open_ended  ⇔  dark_weekdays == 0  OR  slots_per_day >= 4
```

Measured, span >= 14 days: `dark_weekdays == 0` gives Tower of London, Paddington Bear, Sea Life,
Madame Tussauds, London Dungeon, London Eye, Twist Museum, Shrek's Adventure — every attraction.
`dark_weekdays == 1` gives The Lion King, Hamilton, Les Miserables, Hadestown, Matilda, Avenue Q,
Beetlejuice, Cabaret, Moulin Rouge, My Neighbour Totoro and the rest — **every West End show,
without exception**.

Guarded by a **14-day minimum span**, since each weekday needs more than one chance to appear;
below that, cadence alone decides.

**Residual gap, accepted:** a museum genuinely closed one weekday year-round, selling one all-day
ticket, is indistinguishable from a weekly-dark show by either signal. Separating them needs venue
opening hours, which the extraction tier will supply later.

**Outcome (verified in the DB, 2026-09-18):** 16 events `open_ended`, 1,854 `point`, **zero West
End false positives** — Hamilton, Wicked, The Lion King and The Mousetrap all `point`. Signals
fired 10 dark-weekday only, 5 cadence only, 1 both. The collapsed set is Tower of London, London
Eye, Madame Tussauds, Sea Life, London Dungeon, Paddington Bear, Shrek's Adventure, Twist Museum
(peak + standard), The View from The Shard, FRAMELESS, FRAMELESS 2026, Frameless Gift Card
Redemption, Ramses, plus two daily fringe runs (Affluenza, Franz & Marie) which are genuinely
daily and collapse correctly.

Two consequences of the amendments worth stating plainly rather than leaving implied:

- **`duration_kind = 'run'` is now unused (0 events).** The original record routed time-limited
  exhibitions there, but collapse absorbed the distinction: Ramses is timed-entry and wants
  collapsing whether or not it closes in March. `exhibition` survives as a *tag*, which is where
  it always belonged — it describes what a thing is, not how its dates behave. `run` stays in the
  enum for genuinely multi-day single-listing events (a festival weekend) and is currently unclaimed.
- **The `exhibition` tag inherits Ticketmaster's inconsistency.** FRAMELESS carries it, FRAMELESS
  2026 does not, because the publisher gives one a `Venue Based / Museum` type and the other no
  type at all. Inferring the second from its title would be a hack; the extraction tier will do
  this properly from the venue's own page.

---

## D23 — The tail is listing pages, so extraction is multi-event and guarded
**2026-09-18 · accepted**

The extractor was built for one event per page. Measured against 736 real venue pages, that is
the wrong shape: what independent venues publish is a **"What's On" listing**, and detail pages
are often thin or absent. Asked to extract from a listing, the model correctly abstained ten
times out of ten, because the prompt tells it to abstain on "a listing/index of many events".
The abstain rate was not a quality problem, it was a shape mismatch.

A listing already carries a complete event skeleton — title, date and a link per row — so the
tier extracts **many candidates from one page**, and fetches a detail page only to enrich
(price, description, accessibility). One fetch per venue instead of one per event.

**Model: `gemma3:4b`.** Head-to-head on 8 identical listing pages:

| | `qwen3:4b` | `gemma3:4b` |
|---|---|---|
| events found | **0 on every page** | 34, 12, 15, 0, 2, 14, 22, 30 |
| mean latency | 23.8 s | 9.4 s (2.5–7.3 s once budgeted properly) |

A reasoning model is the wrong tool here: `qwen3:4b` spent its entire completion budget thinking
and was truncated before emitting JSON, which the validator then correctly turned into an
abstain. Nearly 1,000 completion tokens bought a three-line answer. `/no_think` did not take
through the OpenAI-compatible endpoint; completions got *longer*.

**Fidelity: 60 extracted events, zero hallucinated.** Both apparent failures were ours:

- One page produced 15 events titled with the literal string `"null"`. `trafilatura` had stripped
  the titles and kept the cookie banner, handing the model dates with no titles: *"15 - 26
  September 2026 29 September - 3 October … This site uses cookies to provide you with a great
  user experience."* **Boilerplate extraction tuned for articles destroys listing pages** — the
  preprocessor must preserve anchor text, `href` and nearby dates instead of flattening to prose.
- Two titles were paraphrased, not copied: *"AGM Notification 7pm 17th October 2024"* became
  *"AGM 2024"*. Defensible, but it rules out an exact-substring provenance check. They were also
  2023 and 2024 dates, i.e. events we should drop for staleness regardless.

**Guards are deterministic and never rely on the model's goodwill:** fuzzy token-overlap against
the source text (paraphrase survives, invention does not), junk-title rejection, a staleness
cutoff, and **dates parsed in code, never by the model** — it returns `"19 September 2026"`
however the schema is worded.

**Chunk on truncation.** A 34-event page overran a 3,000-token budget and truncated mid-JSON.
`finish_reason == "length"` must split and retry; a truncated response must never be read as
"no events".

**Cost of the tier: nothing but electricity.** ~3.2 GB resident of 12 GB, and at the measured
rate a full sweep of ~3,300 London venues is a few hours single-stream.

## D24 — A weekly timetable states a rule, so store the rule and bound the expansion
**2026-09-20 · accepted**

The PDF tier reads community-centre timetables correctly and then loses every row. Measured on
the three Firstenburg Community Center PDFs: **47 rows extracted, 47 dropped by
`unparseable_date`** — and the guard was right every time. A timetable says "MONDAY, 8-9am".
There is no calendar date anywhere in the document, and `parse_date_phrase` must not invent one.

This is not a corner case. Community centres, leisure centres and libraries publish
**recurrence, not dated events**, and `community` sat at **zero events**.

**The candidate shape gains a rule, not a fudged date.** `RecurringCandidate` carries title +
weekday + time range and no date at all; the model copies each verbatim and
`parse.recurrence` does every piece of arithmetic, exactly as D23 ruled for dates. The rule is
stored as an RFC 5545 `RRULE` in `series.rrule` — a column the schema has carried since
00006_event.sql with nothing to put in it until now.

**Bounded expansion was lifted out of the iCal adapter** into `expand.recurrence`, the same
move `classify.cadence` made out of Ticketmaster's (D22). The iCal path imports it back
unchanged. Nothing about an RRULE was ever iCal-specific; a PDF timetable recurs just as hard
and states its rule in English.

**Expansion policy is data** (`RecurrencePolicy`, `from_config`, mirroring `CadencePolicy`):
8-week horizon, weekly re-crawl, expire on content change. The horizon is **ours, not the
document's** — nothing in a group-exercise PDF says when the schedule stops being true — which
is why it is configurable rather than a literal. `fetched_page.raw_hash` already answers "did
this document change", so expiry needed no new schema: an unchanged document is re-expanded
with **zero model calls** (rolling the window forward), a changed one is re-extracted and rows
it no longer produces are delisted by content key.

**The premise "these documents carry no validity window" was half wrong.** Four cells state
their own run of dates — `9/14-10/26`, `11/4-11/25`, `9/24-11/5`, and `9/2-9/16 & 11/18-11/25`
(one class with a seven-week hole in it). Those windows are parsed (`parse_date_windows`) and
intersected with the horizon, never unioned: without them the climbing wall's Monday Open Climb
would be advertised for five weeks after it stops running.

**The model cannot map a cell to its column, and does not have to.** `gemma3:4b` named all 24
sessions on the group-exercise page correctly and put roughly two thirds of them under the
wrong day — it reads a pipe-delimited row as a list and loses which position is which header.
The grid is right there in `pdfplumber`'s own output, so the weekday is read off it in code
(`timetable_cells`) and a row is kept only where a cell corroborates it. Two consequences:

- **Containment must be exact for grounding**, unlike `provenance_guard`'s 0.5. At 0.5,
  "Zumba® Hollie" matches the Brandy and Andrew cells too and one class claims three evenings.
- **Cell contention is resolved across the whole page**: "ZUMBA®" and "Zumba® Melody" are
  equally far from the Melody cell in isolation; seen together, Melody names it.

**One model call per table, not per page.** Given both tables of the group-exercise page at
once, the model extracted all 24 sessions from the first and **none** from the second, well
inside its budget, so no truncation signal fired and nothing looked wrong. Splitting per table
recovered 17 more cells and narrows each call's grid to its own table.

**Measured end to end** (2026-09-20, `gemma3:4b`, 29.6s of local inference, $0.00): 4 tables,
71 rows extracted, 68 surviving guards, 41 rules stored, **506 occurrences** in the database,
41 `series` rows with RRULEs, and `community` at 41 events. Three rows were dropped as
`unparseable_recurrence` — all three cells print both a date range and a time, and the model
copied the wrong one into `time`. Dropping is correct there: the cell's several "Pickleball"
entries run at different times, so nothing in the document disambiguates which the row meant.

**Two shapes are deliberately refused rather than guessed.** `3-5yrs` (an age range, written
exactly like a 24-hour time range) and `830-9:15am` (a real typo in the Thursday Chair Yoga
cell, correct on Tuesday). The second costs one real session; repairing it to 8:30 is a guess,
and falling through to the "9:15am" later in the string would silently move the class 45
minutes, which is worse than missing it.

---

## D25 — A curated venue name is geocoded once, in a seed step, and refused when ambiguous
**2026-09-26 · accepted**

D24 got timetable events into the model and left them off the map: **42 events, 512
occurrences, every one with `venue_id` and `geog` NULL**. They were addressable by date and
invisible to the query the whole project is judged on — "what is on within ten minutes' walk of
my house". `link_timetables` was explicit about why (a document asserts a venue NAME, and
`project.venue_match` must not match on a name alone), and that reasoning was right about the
constraint and wrong about the conclusion: geocoding a name a person curated is legitimate,
cheap and one-off. It just does not belong in projection.

**So it is a seed step** (`seed.venues`), beside `seed.city` and `seed.cim`. Projection keeps
its properties — no network I/O, invents no venue rows — and what is left there is a lookup by
the database's own `norm_title`, constrained to the city the document asserts, requiring
**exactly one** row. Zero or several leaves `venue_id`/`geog` NULL as before, now **counted and
named in `TimetableLinkStats`**: a row that is off the map says so in the run report instead of
being quietly NULL.

**One Nominatim client** (`seed.nominatim`), shared with `seed.city`, because the usage policy —
1 req/s, identifying User-Agent, every response cached to disk — has to hold across callers, not
per caller. Zero spend, OSM only. A second cached rate-limited fetcher is how one caller ends up
polite and the other not.

**`city_slug` on a document is checked, not trusted.** The geocoded point must fall inside that
city's `boundary` (`ST_Covers`) or it is refused, not stored — and it fires: a curator-stated
coordinate at Kings Cross under `city_slug: vancouver-wa` was rejected with both cities named,
and nothing was written. **The guard turned out to be the second line of defence, not the
first**: because the query carries the asserted city's own display name, asking OSM for
"Firstenburg Community Center, Greater London, England, United Kingdom" returns **no results at
all**, so the wrong city fails before containment is ever tested. Worth keeping anyway — it is
the only thing that checks a `venue_lat`/`venue_lon` override, which reaches the database
without a geocoder in the loop.

**Ambiguity is refused, not ranked** (`AMBIGUITY_RADIUS_M = 250`), in the spirit of `seed.cim`'s
"prefer false splits over false merges": a wrong venue puts every session at the wrong address
and nothing downstream ever re-examines it. Measured both sides of the line — Firstenburg
returns three OSM objects (`amenity=community_centre`, `leisure=swimming_pool`,
`leisure=fitness_centre`) **41m apart**, one site described three ways, where the top hit is
safe; a generic "Community Centre" in London returns three matches **17km apart**, which is
refused and demands an explicit `venue_lat`/`venue_lon`. There is no fuzzy middle: the only
escape hatch is a person stating the coordinate (`geocode_source='config'`, confidence 1.0,
versus `'nominatim'` at 0.8 — a name match corroborated by a boundary and nothing else).

**`venue.tz` comes from the document, never from the run's city.** Same reason D24 gives for
occurrence times: the projected city is London and these venues are American. City and country
text come from the covering `city` row, and the seed refuses rather than inventing them.

**Measured end to end** (2026-09-26, one cached Nominatim request, $0.00): venue seeded at
`45.6258717, -122.5359375`, `city_id=vancouver-wa`; projection resolved **42/42** timetable rows
to it, and **all 514 of their occurrences now carry `venue_id` and `geog`** where all 512 carried
neither. The proximity query 388m away returns 41 events, Adult Volleyball among them at Monday
18:15 America/Los_Angeles (01:15 UTC before the DST change, 02:15 after), and London's Kings
Cross result is byte-identical before and after.

---

## D26 — Dedup ships in shadow mode: detect every candidate, merge nothing
**2026-09-29 · provisional** (revisit when 100 pairs in `merge_candidate` have a `decision`)

`merge_candidate`, `event_merge_log` and `event_alias` have existed since the original schema
with **zero rows in all three**. PLAN.md 3.1–3.6 specifies the whole of dedup — blocking,
vetoes, abstain-aware scoring, clustering, merge policy — and it is implemented here as
`src/locale_pipeline/dedup/`. What is deliberately *not* implemented is the last step.

**The deliverable is an observable candidate list, not a smaller event count.** The sweep writes
`merge_candidate` rows with the per-signal breakdown in `features` jsonb and touches nothing
else; `merge_candidate_review` (migration 00017) is that list as a SQL view, and
`python -m locale_pipeline.dedup.run` prints it highest-score-first with both titles, both
venues, both start times and every signal's contribution.

**Why nothing merges.** There are no labelled duplicate pairs. `eval/golden/labels.jsonl` labels
*extraction* (does this page yield this event), not *identity* (are these two events the same),
and it holds 4 rows. So no merge this code could make is checkable, and `seed.cim`'s rule
settles which way to err: a false split shows two pins and an event matches one of them, while a
false merge collapses two real things and **nothing downstream ever re-examines it**.
`merge_events(survivor, loser)` is implemented and tested to PLAN.md 3.4 — relink
`event_source_link`, union `event_tag`, write `event_alias`, append `event_merge_log`, recompute
— behind two independent locks: `DedupPolicy.allow_merges` defaults to false and the function
raises without it, and `dedup.run` does not import `dedup.merge` at all (asserted by a test
against the import graph, not against a comment).

**No thresholds were invented.** PLAN.md 3.3 says to fit a logistic regression on 100 labelled
pairs and records that v1's 0.85/0.62 were "calibrated against a scorer that doesn't exist";
repeating that is the specific failure to avoid. So the weights are 3.3's table shipped as an
*initialisation*, documented as unvalidated in `packages/dedup.yaml`, the fit is a documented
hook (`dedup.score.fit_hook`) rather than a model fitted on nothing, and the triage cutoff is
**0.0** — every surviving pair is written and the list is sorted. The only merge-facing gate is
structural: 3.3's "never auto-merge on fewer than 3 available signals".

**Not a learned embedding over title/venue/time, and possibly never.** The signals here are
already structured — an exact timestamp, a metric distance, a trigram overlap — a linear model
over them stays explainable *per pair*, which is exactly what `features` jsonb is for, and it is
deterministic. An embedding model would need the same labels a logistic regression needs (so it
is no cheaper to validate), costs GPU time under a zero-spend rule, and when it merges two wrong
events it gives no readable reason. The option stays open on one condition, written down so it
is not forgotten: **if measured precision/recall on real labelled pairs is insufficient with the
linear model, that is when a learned representation earns consideration** — not before.

**Blocking recall is measured separately, and the raw number is a trap.** PLAN.md 3.1 warns that
blocking failures are invisible. Measured 2026-09-29 by scoring all 432,915 pairs in the pool
(26 s) and asking how many high scorers blocking retrieved: **recall at score ≥0.90 is 9/9, and
at ≥0.80 it is 13/1,078 (1.2%)**. The second figure is not a blocking failure. Every one of the
1,754 "missed" pairs is two events **at different venues beyond the match radius** (`unexplained
= 0`), and they score 0.846 because `Soft Play` at Burnt Oak and `Soft Play` 28 km away share a
title and a 10:00 slot while **the distance signal carries 0.10 of the 0.65 available weight**.
Blocking is protecting the scorer from itself. That is a real flaw in 3.3's init weights, left
unfixed on purpose rather than patched by taste: the candidate list is unaffected (blocking never
offers those pairs), and the principled fix — making "beyond `match_radius_m`" a hard blocker so
the scorer and 3.1's geo predicate agree, which is A6a's rule applied to space instead of time —
is a change to 3.2's veto list and should be decided with labelled pairs in hand.

**Two places the design met the schema and lost.** (1) PLAN.md 2.2 puts `venue_id`/`geog` on
`event`; they are on `event_occurrence`, and 3.1's blocking SQL is written for one incoming
observation with one `$start`. A batch sweep is a self-join over 99,330 occurrence rows —
measured 13.5 s and quadratic — so occurrences are pre-aggregated to one row per
(event, venue, `local_date`) first: 10,329 rows, **0.4 s, identical pair set, zero pairs lost**,
and provably a superset because a day bucket's span contains every occurrence span inside it.
(2) 3.2's same-source veto says "non-overlapping spans", and `span` is generated with
**inclusive** bounds while Ticketmaster states no `ends_at_utc` for any of its 3,913
occurrences. Two of Better's back-to-back leisure slots therefore "overlap" at one instant, and
the literal rule fails to separate `SEND Soft Play` from `Soft Play` 30 minutes apart at one
pool. The default rule is instead "one source's two rows must start within 15 minutes"
(`recompute.OCCURRENCE_DEDUP_TOLERANCE`, the same measured line), with 3.2's literal wording kept
as a config option. Neither rule dominates: measured over 4,649 blocked pairs it vetoes 37 pairs
the literal rule admits (all same-venue leisure products at 0.65–0.82) and admits 25 it vetoes
(all unrelated Ticketmaster rows 1–15 minutes apart, ≤0.57).

**Measured end to end** (2026-09-29, 3.4 s, $0.00): 931 events in the pool — the other **981
events have no occurrence rows and cannot block**, exactly as `project/link.py`'s docstring
warned whoever built this — 10,329 day buckets, **4,649 blocked pairs** (4,643 timed+physical, 23
day-precision, 0 online: there are no online events and only 36 day-precision occurrences),
**2,753 vetoed** (2,735 same-source, 236 different-series), **1,896 candidates written**, of which
132 score ≥0.5 and 9 ≥0.9. Every signal's availability: title 100%, start time 100%, venue 54%,
distance 46%, **organiser 0%** — nothing extracts a performer (the `organiser` table is P3 and
D19's normalised candidate has no field for one), so 1,894 of 1,896 pairs sit *exactly* on the
3-signal floor, and the fourth signal arriving is a loader change, not a scorer change.

**Today's three sources barely overlap, and the honest top of the list says so**: the highest
scorers are *intra*-source duplicates one publisher shipped twice — Ticketmaster's `Oh, Mary!`
vs `Oh Mary!` and two `The Mousetrap` rows at St Martin's, Better's `Swim for All` vs
`Swim For All` at Thamesmere — plus false positives that prove why nothing auto-merges:
`Quiet Soft Play` vs `Soft Play` at 0.854 are different products. The first *real* cross-source
duplicates arrive with Dice. Checked against the 472 unlinked Dice observations already
harvested: **49 cross-source pairs at ≥0.5, and the top 15 all score 1.000** — Matt Maeson at
Shepherds Bush Empire, Vanessa Paradis at KOKO, Laibach at Islington Assembly Hall, and
`LuAnna: The Big Party` matched matinee-to-matinee and evening-to-evening rather than to each
other. The candidate list lights up the moment those observations are linked.

## D27 — A crawl source is discovery plus tier 0, and the page it fetches is not always the event
**2026-09-29 · accepted**

Every source before this one arrived pre-structured: an API response, an RPDE change log, an
`.ics` file, a curated PDF. Dice and Meetup are the first that arrive as a **set of URLs**, and
they establish one shape (`adapters/crawl/`) for the three or four crawl sources after them:
discovery → `page_url_pattern` → politeness → **tier 0 only** → `source_event`. A source module
is what is genuinely source-specific and nothing else — `dice/adapter.py` is a `slug` and a
docstring; `meetup/adapter.py` adds one regex. Everything else is `packages/sources/*.yaml`.

**Discovery is a filter, not a traversal.** Both publish their sitemaps in `robots.txt`, so
PLAN.md §5.3 holds: there is no frontier to score. What matters is where the filter sits. Dice
puts the city in the slug, so **6,010 London event pages fall out of 29,973 URLs for the price of
three sitemap requests and zero page fetches** — measured, and almost exactly PLAN.md §5.1's
6,253. The contrast with Eventbrite (no geography in the sitemap, ~24h of fetching to find one
city) is the whole argument for ranking Dice first.

**Tier 0 is not a cost-saving here, it is the entire extraction path.** Measured on 489 Dice
detail pages: **JSON-LD hit rate 99%**, `$0.00`, no model in the loop. A page with no usable
`Event` markup is counted (`pages_without_events`) and never escalated — escalating would destroy
the one number PLAN.md §4.2 asks for per source.

**Meetup falsified the premise that a browse page is only for discovery.** That is true of Dice
(`/browse/london/events` carries no `Event` markup at all), and it is false of Meetup:
`/find/gb--london/` and its **945 topic variants** each carry 14–56 complete `Event` blocks, with
the same `location` data as the detail page and a longer-description difference that is the only
thing lost. So Meetup fetches **no event detail pages at all** — ~30 events per request instead
of one, a ~30× reduction in requests against someone else's servers. `page_url_pattern` is
therefore config, not a rule: the skeleton must not care whether a page is one event or thirty.

It does have to care in one place. **Page text may only speak for an event when the page
describes exactly one** (`page._page_text_for`). PLAN.md §4.1's guards exist because a
client-side CANCELLED banner contradicts server-rendered `EventScheduled` markup — but on a
30-event browse page, one "SOLD OUT" would cancel all thirty. On a multi-event page the markup
therefore stands unchallenged, which errs conservative: `price_state` stays `unknown` rather than
becoming `free`.

**Meetup's geography has an answer, and it is not the one the obvious route suggests.** Event
URLs (`/{group}/events/{id}/`) carry no geography and the global events sitemap is 12 gzipped
shards covering the planet; fetching the world to filter one city was never acceptable. Probed
live instead: `find/?location=gb--london` is **robots-DISALLOWED** (`Disallow: /*?location=*`, in
a *later* `User-agent: *` group — Meetup publishes several, and the restrictions that matter are
not in the first); `/cities/gb/17/london/` 302s to the path form; and `cities_sitemap_index.xml`
plus `find-international-index-sitemap.xml` yield **946 London-scoped browse URLs**, all
path-based and allowed. The whole London corpus is ~946 requests, ~16 minutes at 1 req/s.

**A city in the URL is a marketing claim, not a geographic fact — the boundary check is what
makes it true.** All four Dice events rejected by `ST_Covers` in the first 1,989 pages had
`-london-tickets` slugs and were the Cliffs Pavilion in **Southend**, The Library in **Oxford**,
Bitterzoet in **Amsterdam**, and a "venue TBC" listing published at **`0, 0`**. The URL filter is
a cheap pre-filter that saves thousands of fetches; D17's precise cut at link time is what stops
it being wrong. Neither can replace the other.

**But Meetup publishes no coordinate anywhere, and that is what decides its value.** Not on the
browse page, not on the detail page, and no `postalCode` either — the postcode is buried in a
free-text `streetAddress`. `project.venue_match` needs a coordinate and must not be loosened to
match on a name alone (`seed.cim`: a false merge is unrecoverable). So **Dice's events reach the
map and Meetup's do not**: measured, 100% of Dice events carry `location.geo`, 0% of Meetup's.
Meetup events are in the model and addressable by date, and invisible to "what is on within ten
minutes' walk" — counted and named in the projection report (`CrawlLinkStats.events_on_map`),
never quietly NULL. The route out is D25's shape (geocode once, in a seed step), not a looser
matcher, and it is not built here.

**Three tier-0 bugs surfaced, all measured, all fixed in `extract.jsonld` where they belonged:**

- **A `PostalAddress` with no `postalCode` key lost its `streetAddress` entirely.** The address
  node was selected by `"postalCode" in a`, and *neither* launch source publishes that key — so
  every Dice and Meetup event had `address=None` despite a full street address being right there.
- **An over-long description threw the whole event away.** `EventCandidate.description` caps at
  4,000 characters and Dice blurbs run 7–9k; pydantic rejects the candidate, not the field. Four
  of the first 489 London pages lost a complete, valid event — title, date, venue, coordinate —
  to a long blurb. Truncated at the boundary now, which costs nothing: `description_snippet` is
  280 characters.
- **A stated UTC offset was discarded.** `Occurrence.starts_local` is local wall clock, and
  `_parse_dt` dropped `tzinfo`. Harmless for Dice (`+01:00`, already local) and an hour wrong all
  summer for Meetup (`...Z`). `node_to_candidate(tz=...)` now resolves the offset against the
  target city's own zone; with no city given the old behaviour stands, because a caller with no
  city has no zone to convert to.

**Bounded, and the bound is incremental.** `--max-pages` defaults to the source YAML's own value
(300 for Dice, 120 for Meetup), because there is no polite "full drain" of someone's website to
fall back on. Runs are ordered never-fetched-first, then least-recently-fetched (`prioritise`) —
PLAN.md §4's staleness term and nothing more — so running the target twice covers twice as many
events instead of re-reading the same first N from cache. Re-crawl still happens, just last.

**`tos_status: grey` for both, and it stays there.** robots.txt permits every URL either adapter
touches, and that is permission from the robots protocol, not from Dice or Meetup: no terms have
been read and nobody has been emailed. D2 — permission is data, not memory — so the outstanding
ask is recorded in each YAML's `tos_note` with `permission_asked_at: null`, and a promotion must
arrive with a date and a contact.

---

## D28 — Venue matching needs name evidence proportional to distance, and Meetup is geocoded by seed
**2026-10-04 · accepted**

**`match_venue` no longer accepts a name-less or placeholder hit, and weak name evidence only counts
up close.** Measured on Dice, ~70 of 1,596 matches were wrong: a shared area word alone cleared the
0.3 trigram bar ("Camden Comedy Club" -> "Curzon Camden", 579m; "Windmill Brixton" -> "Electric
Brixton", 746m), a missing name took the nearest venue within 750m, and "Venue TBA, London" matched
"W London". Now a placeholder or empty name never matches; similarity >= 0.6 qualifies anywhere in
the venue's own radius; 0.3-0.6 qualifies only within 150m. The distance filter sits in the SQL so a
nearer, weaker candidate is not hidden behind a farther, stronger one. Dice matches 1,597 -> 1,533
event-level on the same venue table; the same cut takes OpenActive from 487 to 179 of 908, and
every sampled loss was a wrong venue (a library, a different leisure centre). The cost is real
true matches lost between 0.5 and 0.6 beyond 150m ("Queen Elizabeth Hall - Southbank Centre").
The 150m bound is a measured trade, not a calibrated threshold.

**Meetup gets coordinates the way D25 does: a seed step, not a looser matcher.**
`seed.crawl_venues` geocodes each distinct crawl venue once (address when it carries a digit, else
the name; bounded to the city's bounding box; coarse OSM results dropped; ambiguity and boundary
refused) and `link_crawl` looks the venue up by exact normalised name in the run's city. A
same-named venue already in the table is reused if it is within 250m of the geocode and is a
refusal otherwise, because the lookup is by name alone. 645 distinct names: 438 placed, 207
refused (128 no OSM match, 64 ambiguous, 7 name collisions, 4 one name at several places, 4
outside the city); 658 of 1,293 Meetup events now have a coordinate, 389 more are online or have
no usable name. Name-only geocodes of generic places ("Kings Cross", "London Fields") do become
venue rows and can be matched by Dice names at close range; that is the weakest part of this and
worth a review once there is a labelled set.

---

## D29 — An observation is identified by its source's id, kept honest by conditional GETs, and retracted only by runs that looked everywhere
**2026-10-05 · accepted** · supersedes the "immutable observation" wording in D19 and 00005

Three linked defects sat under every source: identity followed the page, the HTTP cache never
expired, and nothing was ever withdrawn.

**Identity.** `source_event` was unique on `(page_id, within_page_key)`, so the same item on another
page was a new row: Ticketmaster held 22,361 rows for 6,644 event ids, Meetup 1,993 for 1,293, and
a re-slugged Dice event (`2w3d57` and `nvndyq` both turned up at new URLs in a live run) would have
been a second event. It is now unique on `(source_id, observation_key)`, a stable id each adapter
takes from its source: the Ticketmaster event id, `<kind>:<id>` for OpenActive, UID plus
RECURRENCE-ID for iCal, Dice's short id prefix and Meetup's numeric id through
`CrawlAdapter.canonical_event_id()`, and a hash of document and rule for a timetable cell. The page
is only `last_seen_page_id`. Rows are overwritten in place with `last_seen_at`; there is no version
history, which would have cost a table nothing reads. D19's claim that rows are immutable was never
true (the upsert overwrote payload) and unmerge does not need it, since links, not rows, carry the
merge. Migration 00018 backfilled the keys, kept the freshest row per key, and repointed
`event_source_link`; a row linked to two events keeps the oldest, so event ids stay stable.

**Freshness.** The permanent disk cache is now a development mode (`--dev-cache` or
`LOCALE_HTTP_DEV_CACHE=1`). Normal runs send If-None-Match / If-Modified-Since from
`fetched_page`; robots.txt and sitemaps are kept a day and revalidated; RPDE feed pages are never
cached or conditional. `last_seen_at` moves only on server confirmation: a 200 carrying the item,
or a 304 for the page it was last seen on. A cache replay stores content and confirms nothing.
Measured: Dice and Meetup event pages send no ETag or Last-Modified, so every page is a 200; their
robots.txt and Meetup's sitemaps do, and revalidate as 304s. Politeness is unchanged: same rate
limit, same robots gate, fewer bytes.

**Retraction.** Every adapter run writes `harvest_run`. A row leaves the map by being delisted:
absent from a re-fetched page, its page returning 404/410, an RPDE tombstone (scoped to the
source), or unseen by a run that covered its whole scope. Only a complete run may delist the
unseen: a Ticketmaster date window fetched to its last page (rows in it, inside the city), a
sitemap walk whose every in-city URL was fetched, a feed drained from its start. A page cap, an
error, a robots refusal or a replay makes the run partial and it delists nothing. Projection reaches
withdrawn events through the links, not through any source: an event with no live observation is
projected to zero occurrences (`withdraw_unobserved_events`), and a relisted row brings it back
through the normal recompute.

**Not done.** Events left with no links by the migration keep their rows (eight, none with
occurrences) rather than being deleted, because `merge_candidate` and aliases may point at them.
iCal keys on UID alone across feeds, so one UID published by two venues is one observation whose
venue follows the page it was last seen on.

## D30 — A source's stated venue coordinate is corroborated by its own address before a venue row overrides it
**accepted**

Ticketmaster stated the Copper Box Arena 3.6 km from where it stands. `match_venue` only searches around
the stated point, so the correctly named venue row was never reached and the wrong point was used. A name
alone cannot override a coordinate, since different venues share names (two Rose Theatres in London), so a
third signal decides. `seed.coordinate_audit` (`make audit-venue-coordinates`) takes each source venue whose
point is more than 300 m from every same-named venue row in the city, geocodes the source's own address and
postcode through the cached Nominatim client (never the name, which would find the same OSM object the row
came from), and sides with whichever point the address lands within 300 m of; if it is near both, the nearer.
No agreement keeps the stated point and records the disagreement. Outcomes live in `venue_coordinate_check`,
keyed by source and the source's own venue id, and projection reads them offline; a correction applies only
while the source still states the point the audit saw. Of the Ticketmaster venues audited, two were corrected (Copper Box Arena, Noel Coward Theatre) and three
were left as stated because the address would not geocode or agreed with neither point.
