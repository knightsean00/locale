# Locale — Platform Plan (v2)

> Event aggregation with isochrone-aware discovery. POC scope: **Greater London, rolling 90-day window.**
>
> v2 incorporates two adversarial reviews. Findings, evidence and measured numbers are in [`REVIEW-01.md`](./REVIEW-01.md) — read it before re-litigating anything here. Findings referenced inline as `[A1]`, `[B3]` etc.

---

## 0. The five decisions that shape everything

1. **Structured-data-first, not crawler-first.** Tier-1 platforms emit `schema.org/Event` JSON-LD at ~85–95% (measured: 27/30 Eventbrite pages). That path is free and exact. The LLM is the *fallback tier*. But note the inverse `[B/JSON-LD]`: independent London venues emit it at ~10–30%, and they are the actual product (§13).
2. **Occurrence, not instant.** An event is a set of `tstzrange` spans, never a scalar start time. Multi-day runs are a large fraction of "what's on in London" and a scalar model makes them invisible `[A1]`.
3. **`event` is a projection, never a row of record.** Everything is derived from immutable source observations plus explicit human overrides, so every merge is reversible and every re-crawl is idempotent `[A4]`.
4. **Only two sources are legally clean.** Ticketmaster (free API) and OpenActive (CC-BY). Everything else is contractually prohibited or unanswered. This constrains the product, not just the crawler (§9).
5. **The bottleneck is KV cache, not tokens/sec.** 12 GB of VRAM buys far less batching than it looks like. Window the input or the pipeline doesn't fit `[A11][B8]`.

---

## 0.5 Why Locale exists — the competitive position

Locale is a **non-profit public-interest project**. No revenue, no ads, no ticket sales; every listing links back to the original posting. Intended funding route is local government / sport & culture bodies. That is not a footnote — it changes the legal analysis (§9), the hosting options (§10), and the acquisition strategy (§5.4).

### What actually exists

| | What it is | Why it isn't this |
|---|---|---|
| **Ents24** | UK aggregator since 1999, ~14k new shows/month, music/comedy/theatre/arts | Closest thing that exists. But it's a **ticketing affiliate business** — it lists what it can monetise. No map, no travel-time search, no free/community events |
| **Dice, Eventbrite, Skiddle, Fever, Fatsoma** | Ticketing platforms with discovery UIs | **Platform-locked**: Dice shows Dice's events. Structurally cannot aggregate a rival |
| **Resident Advisor, Songkick, Bandsintown** | Vertical: electronic music, live music | One genre |
| **DesignMyNight** | Nightlife/bar/restaurant discovery, 20+ UK cities, since 2011 | Bookings-led and hospitality-shaped; strong on venues, thin on one-off and community events |
| **Sportas, OpenSports** | Casual/pickup sports | One vertical, and its data is largely already in OpenActive |
| **Time Out, Londonist, Secret London, IanVisits** | Editorial curation | Hand-picked dozens, not comprehensive. Complementary, not competing |
| **AllEvents.in, Evensi** | Genuine broad aggregators | Low quality, SEO-driven, no documented public API, widely distrusted |
| **Google event search** | The real incumbent — aggregates `schema.org/Event` markup | Has **exactly Locale's blind spot**: it only sees what already emits markup, i.e. the platforms. The independent tail is invisible to it too |
| **TravelTime, Geoapify, Iso4App** | Isochrone APIs and map utilities | Standalone tools. **Nobody has combined isochrone search with event discovery** |

### The three things that are actually differentiated

1. **Isochrone discovery.** "What can I get to in 30 minutes by tube" is a fundamentally different question from "what's near me", and no event product answers it. Verified: the isochrone tooling exists as standalone utilities; no one has paired it with events.
2. **Cross-platform union.** Every incumbent is either platform-locked or genre-locked. The union of Dice + Eventbrite + OpenActive + venue calendars, deduped, does not exist anywhere.
3. **No monetisation incentive to exclude.** This is the structural moat and it is a *consequence of being non-profit*, not a feature. Ents24 and Fever have affiliate economics, so a free pub quiz, a council library talk, a free park run and a community meeting are worth nothing to them and are therefore absent. Locale has no reason to exclude them — and they are a large share of what actually happens in London.

### The problem, in a funder's own words

London Sport, who have worked with OpenActive for six years: *"one fifth of adults have been put off doing a physical activity because it was too difficult to find or book online."* Their stated vision is that finding a local activity should be as easy as booking a hotel, and that it currently isn't — and they note that open data is specifically how **smaller providers get visibility they can't afford to buy**.

That is the mission statement, written by a prospective funder, for the exact product this plan describes. It also points at the honest scope: Locale's value is highest in the long tail of small, free, local, community events — which is precisely the part §13 flags as the expensive part to build.

---

## 1. Component validation

### 1.1 Confirmed
PostGIS + `pg_trgm` + `tsvector` instead of Elasticsearch. Postgres as the job queue (`FOR UPDATE SKIP LOCKED`) — no Redis, no Kafka. Go for the HTTP API. Next.js + MapLibre for the UI. Tiered LLM (local → hosted). Venue as a first-class geocoded entity. Non-destructive merge via a link table.

### 1.2 Changed from v1

| v1 | v2 | Why |
|---|---|---|
| Go crawler for concurrency/speed | **Go fetcher + Python pipeline** (or Python throughout) | At POC scale the work is network- and GPU-bound. Go buys nothing over `asyncio`; the extraction stack (`extruct`, `trafilatura`, `dateparser`, `pydantic`, `icalendar`) is Python. The **API stays Go**. |
| LLM assigns "likelihood of event happening" | **Three separate, separately-validatable numbers** | One column was doing four jobs and gating the API — it would hide the grassroots half of London `[A5]`. |
| Levenshtein on title | Blocking + **abstain-aware logistic regression** over 5 signals | Levenshtein punishes length differences; fixed weights that don't renormalise flood the review queue `[A7]`. |
| "Event Group" | **Series** (recurrence, v1) + **Organiser** (P3) | Two different concepts; without series, weekly events break dedup on day one. |
| Playwright pool for Eventbrite/Dice | Playwright pool for the **independent tail** only | Measured: Eventbrite and Dice serve 200 to a bare `Go-http-client` UA. RA, Southbank Centre and Ronnie Scott's return 403 `[B7]`. v1 had this backwards. |
| Discovery crawler in P3 | **20 hand-picked venue adapters in P1b**; discovery still P3 | You must find out whether the LLM tier works on real independent-venue HTML *before* building three phases on top of it. |

### 1.3 Components v1 omitted
Venue entity + geocoding policy · isochrone service · **admin review UI** · **golden dataset + eval harness** · job queue + observability · cost governor · politeness/compliance layer · timezone handling · event expiry/archival · search analytics · **iCal extraction tier** `[B/sources]` · `event_alias` + merge log `[A4]` · blocking-recall metric `[A12]`.

---

## 2. Data model

Postgres 15+; extensions `postgis`, `pg_trgm`, `unaccent`, `pgcrypto`, `btree_gist`.

### 2.1 Identity: three layers

There is no single natural key for an event. Use three:

- **Page identity** — `(source_id, url_hash)`. Dedupes re-crawls for free.
- **Observation identity** — `(page_id, within_page_key)` where `within_page_key = sha256(title_norm || start_date)`. A content-derived key, so one page can carry many events and stays stable when a listicle is reordered `[A3]`.
- **Real-world identity** — probabilistic, expressed as rows in `event_source_link`. **Never** a destructive merge.

### 2.2 Tables

```sql
source
  id, slug, name, base_url, tier(1..3), method(api|feed|ical|sitemap|crawl)
  robots_policy, rate_limit, tos_status(open|allowed|grey|prohibited)
  reliability_prior numeric, jsonld_trust numeric   -- both MEASURED, not guessed
  requires_browser bool default false               -- only true for the defended tail
  attribution_required text                          -- e.g. Skiddle's logo requirement
  enabled bool

fetched_page                       -- one URL, one fetch history
  id, source_id, url_canonical, url_hash
  raw_hash          -- sha256 of raw bytes: the fast "nothing at all changed" gate
  projection_hash   -- sha256(title|start|end|price|status|venue|desc[:500]) from tier 0
  raw_ref, etag, last_modified, fetched_at, http_status
  UNIQUE (source_id, url_hash)     -- per-source: two sources may canonicalise alike [A3]

source_event                       -- one observation. Immutable once written.
  id, page_id, within_page_key, source_native_id
  payload jsonb
  extraction_method(api|feed|ical|jsonld|microdata|adapter|llm_local|llm_hosted)
  model_id, prompt_version, parse_cost_usd
  extraction_confidence numeric     -- P(parse matches page). Calibrated. [A5]
  first_seen_at, last_seen_at, disappeared_at
  status(active|cancelled|delisted|rejected)
  UNIQUE (page_id, within_page_key)

venue                              -- seeded from London Datastore + OSM before any crawl
  id, name, name_norm, aliases text[], address, postcode_norm, city, country
  geog geography(Point,4326), extent_m int, match_radius_m int default 750  -- [A6b]
  tz text default 'Europe/London'
  geocode_source, geocode_confidence, geocoded_at
  UNIQUE (name_norm, coalesce(postcode_norm, ''))   -- NULL-safe [A6c]
  INDEX gist(geog), INDEX gin(name_norm gin_trgm_ops)

event                              -- PURE PROJECTION of links + overrides. Recomputable. [A4]
  id, series_id, title, title_norm, description_snippet, summary
  venue_id, geog geography(Point,4326)
  attendance_mode(offline|online|mixed), online_url          -- [A8]
  duration_kind(point|run|open_ended)
  price_min, price_max, currency, price_state(known|unknown|free)  -- NOT a bool [A10a]
  ticket_url, primary_url, image_url
  age_min, restrictions text[], capacity, is_sold_out
  status(scheduled|cancelled|postponed)
  corroboration int, max_source_tier int, last_confirmed_at   -- [A5]
  quality_score, search_tsv tsvector generated
  created_at, updated_at

event_occurrence                   -- THE addressable unit. [A1]
  id, event_id
  starts_at_utc, ends_at_utc, ends_at_estimated  -- estimated kept separate from observed
  starts_local timestamp, local_date date, tz, time_precision(exact|hour|day)
  span tstzrange GENERATED, room text
  INDEX gist(span), INDEX gist(geog, span), INDEX (local_date)

event_source_link                  -- the merge lives here, not in a column
  event_id, source_event_id, is_primary, match_score, match_method, linked_at

event_override                     -- human edits. Always win over recomputation. [A4]
  event_id, field, value, actor, reason, created_at

event_alias                        -- so unmerge doesn't break permalinks [A4]
  old_id, new_id, reason, created_at

event_merge_log                    -- full audit trail of every merge and split
series        id, title, venue_id, rrule, organiser_id, confidence
tag           id, slug, label, parent_id, kind        -- CLOSED vocabulary
event_tag     event_id, tag_id, source, score
organiser     id, name, url, source_id, kind, last_activity_at   -- P3
merge_candidate  a_event_id, b_event_id, score, features jsonb,
                 decision(pending|merge|split|reject), decided_by, decided_at
fetch_queue      id, url, source_id, priority, url_kind, scheduled_for,
                 attempts, locked_by, locked_at, last_status
```

**Every date query is range overlap**, never `BETWEEN`:

```sql
WHERE o.span && tstzrange($from, $to)
```

Point events get a per-category default duration (gig 3 h, film 2 h, exhibition open-ended) written to `ends_at_estimated` and used **only** for overlap — never confused with an observed end.

---

## 3. Deduplication

### 3.1 Blocking — three strategies, unioned

Blocking failures are invisible, which makes them worse than scoring failures. Measure **blocking recall** separately from scorer accuracy `[A12]`.

```sql
-- (1) timed + physical
WHERE o.span && tstzrange($start - '6 hours', $end + '6 hours')
  AND (e.venue_id = $venue_id OR ST_DWithin(e.geog, $geog, v.match_radius_m))

-- (2) day-precision on either side  [A2]
WHERE o.local_date BETWEEN $d - 1 AND $d + 1
  AND (e.venue_id = $venue_id OR ST_DWithin(e.geog, $geog, v.match_radius_m))

-- (3) online / hybrid: no geo predicate at all  [A8]
WHERE e.attendance_mode <> 'offline'
  AND o.span && tstzrange($start - '6 hours', $end + '6 hours')
  AND similarity(e.title_norm, $title_norm) > 0.4
```

Block window **equals** veto window (6 h) — in v1 they differed, making the veto dead code `[A6a]`.

### 3.2 Hard blockers (veto regardless of score)

- **Same `source_id` + non-overlapping spans** → never merge. A source has already deduped itself; two of its rows are evidence of *distinctness*. This is what stops Ronnie Scott's 18:30 and 21:30 houses being silently merged `[A6d]`.
- Different `local_date` (unless one side is day-precision) → never merge. Works on the first crawl, which series detection cannot `[A9]`.
- Same venue, same night, differing non-NULL `room` → never merge.
- `offline` vs `online` → never merge. `mixed` vs anything is allowed `[A8]`.
- `a.series_id IS NOT NULL AND b.series_id IS NOT NULL AND a.series_id <> b.series_id` — written this way deliberately; `IS DISTINCT FROM` would veto every merge between two unseriesed events `[A6]`.

### 3.3 Scoring — abstain-aware

```
score = Σ(wᵢ·sᵢ for i where availableᵢ) / Σ(wᵢ for i where availableᵢ)
```

| Signal | Method | Init weight | `available` when |
|---|---|---|---|
| Title | max(trigram on `title_norm`, token-set Jaccard) | 0.35 | always |
| Venue | `venue_id` equal → 1.0, else trigram on name | 0.25 | both venues resolved |
| Start time | `1 − min(1, Δmin/360)` | 0.20 | both `time_precision = exact` |
| Distance | `1 − min(1, m/radius)` | 0.10 | `venue_id IS NULL` on either side |
| Organiser/artist | token overlap | 0.10 | both extracted |

Never auto-merge on fewer than **3 available signals**. Ship these weights as the *initialisation* only — you are already labelling 100 pairs, so **fit a logistic regression** on them. It stays explainable (coefficients + per-feature contributions into `features jsonb`), stays deterministic, and turns the threshold into a cost tradeoff rather than a guess `[A7]`.

Thresholds are **re-derived from the golden pairs after the scorer changes** — v1's 0.85/0.62 were calibrated against a scorer that doesn't exist.

`title_norm` = lowercase, unaccent, strip punctuation, strip `the|presents|live|tickets|official|feat|w/|@|+ support`, strip the venue name *and all its aliases*, collapse whitespace.

### 3.4 Clustering, not greedy assignment

Incremental single-pass assignment is order-dependent and self-perpetuating `[A9]`:

- A candidate scoring above threshold against **≥2** existing events is evidence that *those events* should merge — enqueue an event-event `merge_candidate`, never pick arbitrarily.
- `merge_events(survivor, loser)` is specified: relink `event_source_link`, union `event_tag`, write `event_alias`, append to `event_merge_log`, recompute.
- **Nightly re-clustering** over the last 30 days: connected components on above-threshold pairs, with a max-cluster-diameter guard so one bad edge can't chain "Anz" to "Ben UFO". A component exceeding the guard goes to a human.

### 3.5 Re-crawl is an UPDATE path, not an insert path

Pipeline stage 8 asks first: *does this `source_event_id` already appear in `event_source_link`?* If yes → `recompute_event(event_id)`. Never the insert path. If recomputation moves the event outside merge tolerance of its siblings (a postponement, a venue change), emit a `split` candidate rather than deciding silently. Without this, a postponed Fabric show inserts a **second** event while the original keeps `status = scheduled` forever `[A4]`.

### 3.6 Merge policy

Field-level and provenance-aware. Highest-tier source wins per field; `event_override` always wins over everything. Union the tags. Earliest `first_seen_at`, latest `last_confirmed_at`. Keep **all** source URLs for display — "also listed on Skiddle, Dice" is both a feature and part of the §9 defence.

---

## 4. Ingestion pipeline

```
[1 FRONTIER]   scored queue in Postgres
               priority = source_tier·w1 + url_pattern·w2 + staleness·w3 + yield·w4
[2 FETCH]      robots → per-domain token bucket → conditional GET (ETag/If-Modified-Since)
               → raw bytes to R2.  requires_browser sources go to the Playwright pool.
[3 TRIAGE]     raw_hash unchanged?      → bump last_seen_at, STOP
               projection_hash unchanged? → bump last_confirmed_at, STOP   [A10c]
               classify: markup present? listing or detail? an event at all?
[4 EXTRACT]    TIER 0 — free, deterministic
               · API response (Ticketmaster) · OpenActive RPDE feed · iCal
               · schema.org/Event JSON-LD / microdata · per-source adapter
               ~85–95% of tier-1 platform volume, at zero token cost
[5 PARSE]      only the residue
               TIER 1 — local 4B-class, constrained decoding, WINDOWED input
               TIER 2 — local 12B, escalation on low extraction_confidence
               TIER 3 — hosted (paid Gemini key) — flyer images, PDFs, long editorials
[6 VALIDATE]   schema + semantics: date ∈ [now−1d, now+18mo]; point in London bbox;
               price ≥ 0; tags ∈ closed vocabulary; ABSTAIN path mandatory
[7 RESOLVE]    venue match (trigram + within 250 m) → geocode if new → tz → UTC + local
[8 DEDUPE]     already-linked? → recompute.  else: block → score → merge/queue/insert
[9 SCORE]      extraction_confidence · corroboration · last_confirmed_at · quality
```

### 4.1 Tier 0 is not terminal truth

Three guards, all from `[A10]`:

- **`price == 0` means unknown, never free.** `"offers": {"@type":"AggregateOffer","lowPrice":"0"}` routinely means a waitlist, a guestlist entry on a £25 gig, or "price not published". Setting `is_free` from it fills your headline `?free=true` filter with paid events — the fastest way to lose user trust, because they can check it instantly. Hence `price_state(known|unknown|free)`, and `free` requires an explicit token in the text or a second source.
- **Regex the rendered text** for `cancel|postponed|sold out|rescheduled|from £|free entry` and escalate on disagreement with the markup. A client-side CANCELLED banner over server-rendered `EventScheduled` is common, and the hash skip would hide it forever.
- **Tier 0 gets an abstain path too.** `Event` markup on a URL matching a `listing` pattern, or with a name matching `/(best|top|things to do|guide|what's on).*(london|week|month|20\d\d)/i`, is SEO/aggregator markup, not an event.

### 4.2 Instrument the short-circuit on day one

`projection_hash` exists because raw page text almost never repeats — relative-time strings ("in 3 days"), "14 people viewing", rotating rails, CSRF tokens. If you hash raw text, the skip never fires and you silently re-parse everything daily. Expose **`parse_skip_ratio` per source** on `/v1/meta/coverage` and alert below ~0.7 after warmup. That turns a surprise GPU bill into a dashboard line `[A10c]`.

---

## 5. Sources and crawl feasibility

### 5.1 The source table, re-tiered on measured data

| Source | Access | ToS | London volume | JSON-LD |
|---|---|---|---|---|
| **OpenActive** | RPDE feeds, **CC-BY 4.0** | **open** | activity/sport, thousands | n/a — native |
| **Ticketmaster Discovery v2** | Free API, 5k calls/day, 5 req/s | **allowed** | 2–4k | n/a |
| **Dice.fm** | Sitemap; **city is in the slug** | grey | **6,253 measured** | full `MusicEvent` |
| Eventbrite | `/d/united-kingdom--london/` directory | **prohibited** §13.1 | 3–5k (0/30 sample) | 27/30 |
| Meetup | Sitemap (`events-index-sitemap.xml`) | grey | few thousand | yes |
| Skiddle | API — **pending written permission** | **unanswered** | 2–4k | n/a |
| Time Out London | HTML, editorial, day-precision | grey | hundreds | partial |
| Venue iCal/RSS | `.ics` feeds | **open** | hundreds | n/a — native |
| **DesignMyNight** | HTML + JSON-LD; London-strong | grey | 1–2k | partial |
| **Sportas** | Casual/pickup sports; games load client-side, so the adapter reads the public site's GraphQL API. POC only, by the user's decision: ask Sportas for explicit permission and an official feed before going past the POC | grey | hundreds | — |
| **Ents24** | UK-wide, ~14k new shows/mo | grey | thousands | partial |
| Fever | Curated commercial experiences | grey | hundreds | partial |
| **Luma** | City and category discover pages (`/london`, `/discover/london/{category}`) carry `Event` JSON-LD; no event page fetched | grey | ~250 measured on the first page of each list | full, no description |
| Council / library / park listings | HTML listings only — **no iCal, no open data** (measured — see below) | **open** | 745 links measured, a floor; mostly free events | **0** |
| ~~Resident Advisor~~ | **CUT** — DataDome 403 | prohibited | ~1–2k | — |
| ~~Instagram~~ | **CUT** — login wall + UK GDPR | prohibited | — | — |

**Council, library and park listings are underrated.** Free, civic, ~~often published as open data or iCal~~, invisible to every commercial aggregator because there's nothing to monetise, and directly aligned with the funding pitch. Low volume per source but many sources, and zero ToS risk. They belong in P1b alongside the venue adapters.

**Corrected 2026-09-20 — the "open data or iCal" half is measured false.** Believed: councils, being public bodies with an open-data habit, would mostly hand us a feed. Measured, in [`SURVEY-COMMUNITY.md`](./SURVEY-COMMUNITY.md): across **43 London targets and 241 pages, zero iCal feeds and zero council pages carrying schema.org `Event` markup.** Fifteen council pages do carry JSON-LD — `WebSite`, `BreadcrumbList`, `Organization` — so the markup habit genuinely exists and is simply never applied to events. What is there instead is HTML: 28 targets publish structured listing pages, and of the boroughs only **14 publish a listing at a dedicated URL**; the other 12 offer a 2–8 item homepage teaser, which is not a listing.

The strategic half of the claim survives intact — still free, still civic, still invisible to every aggregator with nothing to monetise, still the funding pitch, still zero ToS risk (43 of 43 hosts robots-allow us). What changes is the price. The route in is the **D23 listing-extraction tier, a model call per page**, not a cheap feed, so these sources are budgeted with the independent tail rather than with OpenActive and Ticketmaster. They still belong in P1b; they are no longer the free win the original note implied.

**Dice is the best single source and v1 ranked it fifth.** 6,253 London URLs, city embedded in the slug so the frontier geo-filters for free, full JSON-LD with `startDate`, `endDate`, `eventStatus` and a `PostalAddress`, and it serves 200 to a bare Go client `[B7]`.

**RA is cut.** ~1–2k events behind a commercial bot-defence product. A 403 you deliberately work around supplies the knowledge element of Computer Misuse Act s.1. Not worth 1,500 events.

Seed the `venue` table from the **London Datastore Cultural Infrastructure Map** (GLA, openly licensed, geocoded) plus OSM/Overpass *before any crawl runs*. That removes most cold-start geocoding and makes the venue signal fire from the first event `[B/sources]`.

### 5.2 Crawl throughput — v1 was wrong about Eventbrite

Eventbrite's sitemap has **85,739 URLs, exactly 2 distinct `lastmod` values** (the build timestamp), and **no geography**. So sitemap diffing detects set membership only — never an edited event — and finding London means fetching pages to read addresses. At 1 req/s that is **~24 h for Eventbrite alone**, not v1's "52 minutes for everything" `[B6]`.

Corrected: route Eventbrite through `/d/united-kingdom--london/` (200 OK; `/d/` is permitted by robots.txt, `/directory/` is not). Dice and Meetup geo-filter from the sitemap. With that, a full cold pass is **2–4 h** and daily incremental is minutes.

The real constraints, in order: **(1)** the independent tail is 403-defended and needs a browser pool; **(2)** LLM throughput (§7); **(3)** geocoding, solved by venue seeding + caching.

### 5.3 DFS vs BFS is the wrong axis

You rarely need traversal. Sitemaps give you the URL set; URL patterns route it (`/e/<slug>-<id>` = detail, `/d/london/` = listing); APIs and feeds need no crawling at all. Where a frontier *is* needed — a promoter's own site — use **best-first** with the §4 priority, a per-domain page budget (200) and max depth 3. Once the queue is scored, depth-order stops mattering.

### 5.3.1 Discovering primary-source businesses

Aggregators and marketplaces list what is already easy to find. The long tail is the studio, workshop, small venue or club that publishes its classes and events **only on its own website** (pottery, ring making, cooking, life drawing, a club night run from a pub back room). Nobody aggregates it, so it is where Locale adds the most. This is the P3 discovery crawler's job, and it is a *seeded, bounded, approved* search, not an open crawl of the web.

**The pipeline.** Five steps, each cheap before it is expensive:

1. **Collect candidates.** Seeds (below) become one `candidate_site` row per domain, with every seed that named it. Platforms and social domains are dropped here from a config list.
2. **Probe.** Cheap signals only, at most 5 requests per site: `robots.txt`, the homepage, the likely events pages its own links name (the sitemap is read instead when the links name too few). No forms, no logins, no query strings.
3. **Trial extract.** On the best events page: JSON-LD (tier 0), else the local LLM listing extractor (tier 1).
4. **Primary-source test.** The extracted events go through the dedup scorer against what we already hold.
5. **Approval.** Then the site joins the regular crawl through the existing crawl adapter, with its own `packages/sources` entry.

All five steps are built (`src/locale_pipeline/discovery/`, `make discover-seed discover-probe discover-trial discover-report discover-export`). Approved sites are fed to the crawl adapter as generated `packages/sources/discovered/` entries, each read by the method its trial used: JSON-LD, an iCal feed, or the local model over a listing page.

**Seeds that cost nothing.** Each is a list of candidate business websites, not events:

- **OpenStreetMap via Overpass.** Features in the city's area that carry a `website` (or `contact:website`) tag: `craft=*`, `shop=craft`, `shop=art`, `amenity=arts_centre`, `amenity=community_centre`, `amenity=theatre`, `leisure=*` (dance, climbing, sports clubs), `tourism=gallery`. Area comes from the city's boundary, never a hardcoded bbox. ODbL, so attribute.
- **Organiser link-outs from sources we already hold.** Marketplace and ticketing pages often name the host and link to its own site (a JSON-LD `organizer.url`, a teacher or venue profile). Every such URL is a seed, whether or not we are allowed to ingest the marketplace itself. [`SURVEY-MARKETPLACES.md`](./SURVEY-MARKETPLACES.md) records which sources expose it.
- **The GLA cultural infrastructure venue table** (§5.5): deferred. The table has no websites, so it needs a name-to-site lookup first; once that exists its venues are approved like any other candidate.
- **Link graphs between local sites.** "Find us / partners / what's on nearby" links from a business already judged relevant. This is the only way new domains enter without a seed list.

**A bounded traversal.** Per domain, §5.3 already applies: best-first, 200-page budget, depth 3. Across domains the walk is breadth-first but may only follow a link **out of a site that is already approved and relevant**, one hop at a time, and the number of candidate domains admitted per run is capped (a domain budget). A site that fails the classifier below is dropped and its outlinks are not followed, so the frontier cannot wander into the general web.

**The classifier: does this site host events?** Cheap signals first, a model call only for the residue:

- URL patterns on the domain: `/events`, `/classes`, `/workshops`, `/courses`, `/whats-on`, `/calendar`, `/book`.
- schema.org `Event`, `Course` or `CourseInstance` JSON-LD (tier 0, no model).
- An embedded booking widget or link. The widget's host is both a signal and a better thing to read than the shell page, so the probe records which platform each site uses: Glofox, Bookwhen, TicketTailor, TicketSource, Acuity, Mindbody, TeamUp, Momence, Gymcatch, ClassForKids, bsport, Eversports, SimplyBook, Bookeo, Eventbrite embeds and similar (the list is data, `packages/discovery/booking_widgets.yaml`). A platform used by many candidates may justify one platform adapter covering all of them, which is cheaper and sturdier than one scraper per site.
- An iCal link or `.ics` file, which is the best find: it goes straight to the existing iCal tier.

A site with none of these scores as "no events" and is rechecked rarely.

**The primary-source test.** Run the extracted events through the existing dedup scorer (§3.3) against everything already held. An event that matches nothing from another source is **primary-only** and is the most valuable thing the crawler can find; the domain's crawl priority rises with its primary-only yield. A business whose events all match records we already have through a platform adds nothing but a second copy, so it is skipped or crawled rarely (still useful as the authoritative link-back and for corrections).

**Approval.** A discovered domain is a *candidate* until it is approved; only an approved domain joins the regular crawl. The policy:

- **Auto-approve** a site when `robots.txt` allows us, the trial extract found real future events, and at least some of them match nothing we already hold.
- **Borderline sites go to a human**, plus a random sample of the auto-approved ones so the rule is audited.
- Review happens through a generated report file (`var/discovery/report.<city>.md`, sites grouped by score band with their signals and widgets) and an approvals YAML the reviewer edits (`packages/discovery/approvals.<city>.yaml`, domain to `approve`, `reject` or `ask`, a comment line of key signals above each). A re-run keeps the reviewer's decisions and applies them to the candidate row as a manual decision. An admin page in the web app is planned only if the project gains momentum.

**Terms.** A site whose terms are a grey zone, meaning they do not explicitly prohibit automated access, is crawled like any other and recorded `tos_status: grey`, the same call made for DesignMyNight. Only an explicit prohibition, or a `robots.txt` disallow, sends a candidate to the outreach list (`ask`, §5.4) instead of the crawl. The probe applies the `robots.txt` half automatically; reading terms is a reviewer's job.

**Politeness.** Same fetcher as everywhere: robots.txt before any other request, an honest User-Agent, a per-domain token bucket well under one request per second, conditional GET, no login, no forms, no workarounds for a block. The trial fetch counts against the domain budget.

**Sites without structured data** are the common case for small businesses. They use the existing local LLM listing-extraction tier (§4, tiers 1 and 2) on the events page, with the same windowed input, validation and abstain path; confidence feeds the reviewer's decision and the recrawl rate.

**Worked example: Over Gravity Gymnastics** (`overgravitygymnastics.uk`). A WordPress site; `robots.txt` allows everything but `/wp-admin/`. No Event JSON-LD. Its workshops are free text on `/gymnastic-workshops/` with year-less dates ("25 July, 11.30 - 1pm", "10th OCT, 10.30 -"), so they need the LLM tier plus year inference. The weekly class timetable is not on the site at all: it lives in a Glofox portal (`app.glofox.com/portal/#/branch/<id>/classes-day-view`) linked from `/book-now/`, so classes need a Glofox adapter. None of this is held by any current source. The probe finds the Glofox widget and picks the workshops page as the page to extract from.

### 5.4 Ask before you scrape

Being a non-profit that links back changes the acquisition strategy from adversarial to cooperative, and this is probably worth more than any crawler improvement:

- **Venues and promoters want discovery.** A small venue's problem is nobody knows their gig is on. An email explaining that Locale is non-commercial, links back, and will send them traffic has a real hit rate — and a granted feed (iCal, RSS, a CSV, even a JSON dump) is worth more than a scraper: it's higher quality, zero ToS risk, and it doesn't break when they redesign.
- **Sportas** is the model case. One email, a small app with a shared interest in more people finding games. Ask for a feed rather than reverse-engineering one.
- **Aggregators are a different conversation.** Ents24, DesignMyNight and Fever are commercial and may see Locale as competitive despite the non-profit status. Ask anyway; take no for an answer.
- Track every request in `packages/sources/*.yaml` as `tos_status: ask` → `granted` / `refused`, with the date and the contact. Permission is data, not memory.
- **A granted feed outranks everything.** Sort the frontier priority so `tos_status: open|granted` sources are always crawled first and most often.

---

### 5.5 Open sources verified live (2026-09-10)

Measured, not assumed. Both are `tos_status: open` — no permission needed, attribution is.

| Source | Licence | Shape | Gotcha that would have cost a day |
|---|---|---|---|
| **GLA Cultural Infrastructure Map** (London Datastore, CKAN ids `2rj5o`/`23697`/`2ko88`) | OGL v3 | 3 releases, CSV + xlsx | Newest release is **not** a superset; community centres exist only in the 2019 file. No postcode column anywhere. `Pubs.csv` is CAMRA-licensed — excluded. |
| **OpenActive** (`openactive.io/data-catalogs/data-catalog-collection.jsonld` → 5 sub-catalogues → ~137 publishers) | CC-BY 4.0 | RPDE feeds, dataset sites are HTML with embedded JSON-LD | `SessionSeries.eventSchedule` has no `endDate` — the `ScheduledSession` join is mandatory. Feeds are change logs ordered by `modified`, not snapshots. Publishers are national; geo-filter or drown. |
| **postcodes.io** | OGL | REST, no key | 100 locations per bulk request, forward or reverse. |

See DECISIONS.md D14 and D15 for the full reasoning.

## 6. Schema enforcement

One JSON Schema in `packages/schema/` generates Go structs, TypeScript types, Pydantic models **and** the LLM response schema. They cannot drift.

- **llama.cpp**: GBNF grammar. **Ollama**: `format: <json-schema>` (current). **vLLM**: `structured_outputs: {json: …}` — `guided_json` was **deprecated in v0.12.0** `[B7]`. **Gemini**: `response_mime_type` + `response_schema` (current).
- Constrained decoding guarantees *syntactic* validity only. Semantic validation (§4 step 6) is separate and mandatory — valid JSON can still put a gig in 2049 at latitude 200.
- **The abstain path is a first-class schema branch**: `{"is_event": false, "reason": "..."}`. Without it, given a nav page or a listicle the model *will* invent a plausible event. This is the difference between missing data and poisoned data.
- Closed vocabularies only. Invented tags go to `suggested_tags`, which never reaches the UI until a human promotes it.
- `prompt_version` on every observation, so a regression traces to a specific change.

---

## 7. Local LLM — the memory arithmetic

### 7.1 What actually fills 12 GB

Not output tokens — **KV cache**. Two independent derivations agree here `[A11][B8]`:

- Mistral-Nemo-12B: 40 layers × 8 KV heads × 128 dim × 2 (K,V) × 2 bytes ≈ **160 KB/token**. Gemma-2-9B ≈ **344 KB/token**.
- A `trafilatura` extract of a venue page is 3–8k tokens.
- Batch 16 × 6k on Nemo = **15.7 GB of KV** on top of ~7 GB of weights, on a card also driving a display. OOM before the first token. Batch 8 × 4k ≈ 12.2 GB — still doesn't fit.
- In llama.cpp `n_ctx` is a **shared pool** across slots: `n_ctx=8192, n_parallel=8` gives each sequence 1,024 tokens.

Single-stream 35–55 tok/s is confirmed (Gemma 3 12B Q4_K_M on a 4070 ≈ 42 tok/s). **v1's "250–500 tok/s aggregate" was ~3× optimistic.** Realistic without changes: 2–4 slots, ~80–150 tok/s.

### 7.2 What makes it fit

1. **Window the input.** The §7.3 pre-filter already locates date-like tokens — send **±600 tokens around the best match**, not the page. Cuts KV 3–5× and is the single change that makes batching viable.
2. **Quantise the KV cache**: `--cache-type-k q8_0 --cache-type-v q8_0`. Roughly halves it again.
3. **Default tier 1 to a 4B-class model** (Gemma 3 4B / Qwen3 4B) with constrained decoding. On windowed field extraction it is close to the 12B and leaves ~9 GB for KV. Escalate to the 12B only on low `extraction_confidence`.
4. **llama.cpp with parallel slots, not vLLM** — weak GGUF support and no headroom at this VRAM.

**Benchmark this before committing to P2 exit criteria.** No published benchmark exists for this exact batched config; the arithmetic above says v1 was optimistic, but the number should be measured, not argued.

### 7.3 Pre-filter, and crop while you're there

In order: `raw_hash` unchanged → skip. `projection_hash` unchanged → skip. No date-like token → skip. No location-like token → skip. Bag-of-words page classifier says "not an event page" → skip. **Then crop to the window.** Each gate is microseconds against a multi-second stage.

### 7.4 Hosted tier

Flyer images, scanned PDFs, long editorials, low-confidence escalations. **Use a paid Gemini key, not the free tier** — free-tier prompts may be used to improve Google's products, and you would be feeding third-party publisher content into that, directly against Dice's `ai-train=no` signal. Small cost, large chunk of the §9 defence `[B11]`.

```yaml
cost_governor:
  daily_usd_cap: 2.00
  per_item_usd_cap: 0.01
  on_exceed: queue_for_tomorrow    # fail closed
```

Cache by `projection_hash` — never pay twice for the same content.

---

## 8. Backend, search, isochrones, map

### 8.1 API (Go)

`chi` + `pgx`, single binary. Keyset pagination on `(starts_at_utc, id)`, never OFFSET.

```
GET  /v1/events        ?bbox= | ?near=lat,lng&radius= &from= &to= &tags=
                       &price_max= &free= &include_online= &q= &sort= &cursor=
POST /v1/events/search  isochrone: {origin, mode, minutes, filters}
GET  /v1/events/:id     301s through event_alias
GET  /v1/tiles/events/{z}/{x}/{y}.mvt    -- ST_AsMVT, see §8.4
GET  /v1/venues/:id
GET  /v1/meta/coverage  freshness + parse_skip_ratio per source
```

Text search: `websearch_to_tsquery` + trigram fallback for typos. Rank on `ts_rank × quality × recency_decay` — **not** on a confidence probability `[A5]`.

### 8.2 Isochrones

Two-stage, which is what makes it fast:

1. **Cheap circular pre-filter** — `ST_DWithin(geog, origin, minutes × max_speed(mode))`, index-backed, cuts to hundreds.
2. **Exact polygon test** — `ST_Within(geog, polygon)` on the survivors.

**Valhalla in Docker** with `greater-london-latest.osm.pbf` (128.6 MB today, ~2 GB RAM, memory-maps tiles on demand). Free, offline, unlimited; auto/bicycle/pedestrian. Transit needs GTFS and OTP2 (~4–8 GB) — **P3**.

Cache polygons on `(origin snapped to 250 m, mode, minutes)`; users cluster on stations and postcodes. **State the exit criterion cold vs warm**: a cold 45-minute drive isochrone over a London extract can exceed a second. Only the warm path meets 500 ms `[A12]`.

### 8.3 Map display — the free stack

**Renderer: MapLibre GL JS.** BSD-licensed fork of Mapbox GL JS v1. No token, no vendor account, no per-load billing. Vector rendering with smooth zoom, which matters when the map is the primary interface.

**Basemap tiles — the actual cost centre.** A single user panning around burns 500–1,000 tile requests, so metered free tiers evaporate fast:

| Option | Free allowance | Verdict |
|---|---|---|
| **Protomaps `.pmtiles` on R2** | 10 GB storage, **zero egress** | **Chosen.** One file, range requests straight from the browser, no tile server, no metering |
| MapTiler | 100k tiles/mo | ≈100–200 sessions. Fine as a same-day fallback, not for launch |
| Stadia Maps | 200k credits/mo, non-commercial | **Now viable** given non-profit status; needs domain allowlisting. Good fallback, but still metered — Protomaps stays the default |
| `tile.openstreetmap.org` | — | **Don't.** Usage policy forbids this |

How Protomaps works: the whole basemap is a **single `.pmtiles` archive** with an internal index, so the browser fetches only the byte ranges it needs via HTTP range requests. No tile server exists in the architecture at all. Build a Greater London extract with `pmtiles extract` against a planet build; it's a few hundred MB, comfortably inside R2's free 10 GB, and Protomaps ships free light/dark styles that pair with the theme.

**One production gotcha `[B10]`:** serving from the managed `r2.dev` domain is explicitly *"not intended for production usage"* — variably rate-limited (429s), throttled, **and uncached**. You must attach a **custom domain on Cloudflare** to get caching. That means owning a domain, ~£10/yr. It is the only unavoidable cash cost in the POC stack.

### 8.4 Rendering 10k events on the map

This is the part that's usually underestimated. DOM markers die around a thousand points.

- **P0–P1: GeoJSON source + MapLibre's built-in clustering** (`cluster: true`, `clusterRadius: 50`). Handles a few thousand points client-side, costs nothing, ~20 lines.
- **P2: server-side vector tiles** — `ST_AsMVT` in Postgres, served from `/v1/tiles/events/{z}/{x}/{y}.mvt` through the Go API and cached at Cloudflare. Payload stays constant regardless of how many events exist, filters push down into the SQL, and it scales past London without a rewrite.
- Isochrone polygons come back from Valhalla as GeoJSON — add as a `fill` layer with the event source filtered against it.
- Style both themes from the start; a map that assumes light mode looks broken for half your users.

---

## 9. Legal — rewritten, because v1 had the reasoning inverted

v1 argued "facts aren't copyrightable, so store facts and link back." That is US-shaped and answers the wrong question. **Being non-commercial improves the position materially but does not void it** — the honest reading is below.

**The controlling issue is contract, not copyright.** [*Ryanair v PR Aviation* (C-30/14)](https://www.pinsentmasons.com/out-law/news/website-operators-can-prohibit-screen-scraping-of-unprotected-data-via-terms-and-conditions-says-eu-court-in-ryanair-case) — a price-comparison aggregator scraping an airline — held that where a database is **not** protected by copyright or the sui generis right, the Database Directive's *user protections* don't apply either, leaving the operator **free to prohibit scraping by contract**, enforceably. Retained in UK law. So "the data isn't protected" makes Eventbrite's position **stronger**, not weaker `[B2]`.

Eventbrite ToS §13.1, verbatim: *"You have no right to, and you agree not to, scrape, crawl, or employ any automated means to extract data from the Sites."* No carve-out for facts.

Three weapons, assessed separately per source:

| | Risk | Note |
|---|---|---|
| Copyright | **Low** | If you store a snippet, not the description |
| Database right (sui generis) | **Low, untested** | [*BHB v William Hill*](https://www.pinsentmasons.com/out-law/guides/british-horseracing-board-v-wi): investment in **creating** data doesn't count, only **obtaining/verifying** — so a platform probably can't claim it over its own listings |
| **Contract (ToS)** | **HIGH** | The live risk. *Ryanair* makes it enforceable |
| Computer Misuse Act s.1 | **High if you circumvent anti-bot** | A 403 you deliberately work around supplies the knowledge element. Why RA is cut |

### 9.1 What non-profit status actually changes

**It helps, genuinely:**

- **Skiddle's licence may now fit.** Their terms are *"non-commercial use only"* — and a genuine non-profit with no revenue, ads or ticket sales is plausibly exactly that. The separate *"directly competes with the business activity of Skiddle Ltd"* clause is arguable rather than fatal: Locale sells nothing, and every listing sends traffic **to** Skiddle. That's a materially better email than the one v1 assumed you'd be sending `[B3]`.
- **The enforcement calculus shifts hard.** *Ryanair v PR Aviation* involved a **commercial competitor reselling** the scraped product. A non-commercial public-interest project that drives free referral traffic is a different fact pattern, a worse PR target, and yields no damages worth pursuing. Contract still binds — but the realistic outcome moves from "C&D and injunction" toward "block, or ignore, or say yes if asked."
- **You can ask, and plausibly get a yes.** This is the biggest change (§5.4). A commercial scraper has no route to permission; a non-profit does.
- **Non-commercial free tiers open up** — see §10.

**It does not help with:**

- **ToS is contract, and contract doesn't care about your motives.** Eventbrite §13.1 prohibits scraping full stop; there is no non-commercial carve-out. Being a non-profit is mitigation, not a defence.
- **Computer Misuse Act s.1 is unaffected.** Circumventing a 403 is the same offence whoever you are. RA stays cut.
- **UK GDPR is unaffected.** Organiser names and Instagram-style personal pages are personal data regardless of your purpose.
- **Grant funding may count as "commercial"** under some free-tier terms. Read them again the day money arrives.

### 9.2 Governance — a real workstream, not a formality

To take money from a council, the GLA, Sport England or a foundation you will need a legal entity: most likely a **CIC** (Community Interest Company, ~£65 to register, asset-locked, designed for exactly this) or a charity if the purpose qualifies. This also gives you something to put in the "who are you" paragraph of every permission email, which measurably improves the hit rate. Budget it before P3, not after.

**Actions:**
- Email **dev@skiddle.com before P0**, leading with non-commercial status, no ads, no ticket sales, link-back-always, and referral traffic to them. Get it in writing `[B3]`. Their terms also require crediting Skiddle by name **and logo** — capture that in `source.attribution_required`.
- Email **Sportas**, and a first batch of ~20 independent venues, asking for a feed (§5.4).
- Drop the Meetup API. It needs a **Meetup Pro** subscription (~$55/group/month) with discretionary approval — more than the entire hosting budget. The sitemap route works; re-tier Meetup as grey rather than pretending it's an official-API source `[B4]`.
- Record `tos_status` per source in config and **gate the crawler on it**, so "are we allowed to do this" is a data question, not a memory question.
- Honour robots.txt, ≤1 req/s/domain, a User-Agent naming Locale with a contact URL, respect `Retry-After`, exponential backoff on 429/503, publish a takedown address.
- Dice's robots.txt carries `Content-Signal: search=yes, ai-train=no, use=reference` as an express Art. 4 DSM reservation. Inference is not training, so parsing is arguably compliant — but record that as a deliberate config decision, and it is why §7.4 mandates a **paid** Gemini key.
- **Store facts + a snippet + a prominent link back, always.** Not a complete defence, but it is both a product feature and mitigation.

**Practical risk:** a private POC on your own machine is genuinely low risk. Public and non-commercial with link-backs is **moderate** — realistic escalation from Eventbrite is a silent IP/ASN block, then a templated C&D citing §13.1. An interim injunction against an unfunded non-profit that sends them traffic is possible but poorly motivated. The mitigation is the same either way: **build the clean core first** (OpenActive, Ticketmaster, iCal, granted feeds, council data), so that if a grey source has to be dropped overnight, the product survives it. Never let a prohibited source become load-bearing.

---

## 10. Hosting

| Layer | POC | Correction from v1 | Scale path |
|---|---|---|---|
| **Database** | **Supabase** free — 500 MB, 1 GB storage, 5 GB egress, max 2 projects | PostGIS is **one-click, not preinstalled**. Pauses after **1 week inactivity** — a demo-day failure mode, so add a keepalive ping `[B12]` | Supabase Pro $25 |
| *alt* | Neon free — 0.5 GB, 100 CU-h, 10 branches | **Scale-to-zero after 5 min cannot be disabled on Free** — a real latency tax on a map UI `[B13]` | — |
| **API** | **Cloud Run**, 2M req / 180k vCPU-s / 360k GiB-s | **Deploy europe-west1 (Belgium), NOT europe-west2 (London)** — the free tier is a discount at **Tier 1** pricing and London is Tier 2. Egress free tier is North America only. Artifact Registry free tier is 0.5 GB `[B9]` | Same container |
| **Web UI** | **Cloudflare Pages/Workers** | Vercel Hobby is non-commercial only — **a genuine non-profit likely qualifies**, but grant funding is a grey area and the 10s/60s function cap still bites. Cloudflare has no such clause, so it stays the default `[B1]` | Vercel Pro $20 if needed |
| **Object storage** | **Cloudflare R2** — 10 GB, zero egress | **`r2.dev` is not for production** — rate-limited, throttled, uncached. Needs a **custom domain**, ~£10/yr `[B10]` | Same |
| **Map tiles** | Protomaps `.pmtiles` on R2 + MapLibre | See §8.3 | Same |
| **Queue** | **Postgres** `FOR UPDATE SKIP LOCKED` | unchanged | River/Temporal past ~1k jobs/s |
| **Pipeline + LLM** | Your machine — llama.cpp, 4B default | See §7 | Hetzner ~€5/mo, or Cloud Run Jobs |
| **Hosted LLM** | Gemini Flash, **paid key** | Free tier trains on your prompts `[B11]` | Same, higher cap |
| **Geocoding** | **OS Places API** primary (UK, free tier, purpose-built) | Nominatim's limit for scheduled scripts is **4 req/min, not 1 req/s** `[B5]` — fine as fallback with venue caching | Self-hosted Nominatim |
| **Isochrones** | Valhalla in Docker | 128.6 MB PBF, ~2 GB RAM — confirmed | Same on a small VM |
| **Errors** | Sentry free — 5k errors/mo, 30-day retention | unchanged | Grafana Cloud |

### 10.1 The honest cost floor

v1 said "$0 and nothing is a dead end." Half true. These free tiers don't have smaller numbers than the paid ones — they have **different failure semantics**: Supabase pauses itself, Neon's cold start can't be disabled, Vercel Hobby forbids commercial use, and your desktop is the SPOF for fetching, GPU and Valhalla simultaneously.

- **POC, private, your machine:** ~£10/yr (domain) + a few $ of Gemini.
- **Public, non-commercial, Cloudflare + Supabase free:** ~£10/yr + Gemini. Viable for longer than v1 assumed, because the non-commercial tiers are actually available to you.
- **Public with real traffic:** **~$25–50/mo** — Supabase Pro $25 (the free tier's 500 MB and self-pausing are the first walls you hit) + domain + paid Gemini, with the UI staying free on Cloudflare.
- **Add a CIC registration** (~£65 one-off) before applying for any funding.

That is a grant-fundable running cost — which is the point of the non-profit framing. It is also small enough to self-fund if grants don't land, which is the honest fallback.

---

## 11. Monorepo layout

Revised 2026-09-10 — see [`DECISIONS.md`](./DECISIONS.md) D13 for why.

```
locale/
├── src/locale_pipeline/        # ONE python package, one venv, one lockfile
│   ├── schema/                 # ⭐ pydantic = single source of truth
│   ├── extract/                # tier 0: api | feed | ical | jsonld | adapter
│   ├── parse/                  # windowing, constrained decode, escalation
│   ├── resolve/                # geocode, venue match, tz, dedupe, cluster
│   ├── fetch/                  # frontier, politeness, browser pool
│   └── score/                  # extraction_confidence, corroboration, quality
├── packages/                   # language-NEUTRAL contracts only
│   ├── schema/event.schema.json  # GENERATED from src — Go + TS + LLM consume this
│   ├── taxonomy.yaml           # closed tag vocabulary
│   └── sources/                # per-source YAML incl. tos_status, jsonld_trust
├── apps/
│   ├── web/                    # Next.js + MapLibre
│   ├── api/                    # Go HTTP API + ST_AsMVT tiles
│   └── admin/                  # review queue: merge / split / reject
├── db/{migrations,queries,seeds}/  # seeds: London Datastore venues, OSM, TfL stops
├── eval/
│   ├── golden/                 # 200 labelled pages, 100 labelled pairs
│   └── harness/                # blocking recall · scorer PR · ECE · skip ratio
├── infra/docker/               # valhalla, llama.cpp, local postgres, pmtiles build
└── docs/                       # PLAN.md, REVIEW-01.md, DECISIONS.md
```

**The package is `locale_pipeline`, never `locale`** — `locale` is a Python stdlib
module, and stdlib precedes site-packages on `sys.path`, so a package by that name
would be *unreachable*, not merely shadowed.

```yaml
# packages/sources/dice.yaml
slug: dice
tier: 1
method: sitemap
tos_status: grey
requires_browser: false          # measured 2026-09-09: 200 to bare Go UA
rate_limit: 1/s
jsonld_trust: 0.95               # measured, not guessed
geo_filter: slug_suffix          # "-london-tickets" — free geo filtering
url_patterns:
  detail: '^https://dice\.fm/event/.+$'
extraction: jsonld
content_signal: {search: yes, ai_train: no, use: reference}
```

---

## 12. Phases

**The bar the MVP has to clear.** For now the goal is an MVP for London: enough data to
demonstrate that we can crawl a high number of events, and then a UI that displays them. That is
the whole bar — volume, geocoded, in a browser, each listing linking back. Presentation quality
is not on it. If the project gets picked up, *that* is when the feature enhancements start
getting picked up too; until then anything that changes how events **read** rather than whether
they are **there** is deferred by default (§12.1).

**This is a delivery order, not a retraction of D17.** London is still the first city and not the
product, and nothing city-specific may be hardcoded — city identity stays a row, timezones stay
explicit, boundaries stay OSM. That constraint is load-bearing today, not aspirational: the
pipeline has already been demonstrated end-to-end on a Vancouver, Washington source (D25), and
the same-city containment guard there fires against a mislabelled coordinate. London-first
describes only what ships first.

**P0 — Skeleton (wk 1–2).** Schema **including `event_occurrence`** — this is the one thing too expensive to retrofit `[A1]`. Venue table seeded from London Datastore + OSM. Ticketmaster + OpenActive adapters. Go API with range-overlap date filtering. MapLibre + Protomaps. **Golden dataset started** against the two APIs. Skiddle permission email sent.
*Exit:* ≥1,000 London events on a map, filterable, each linking to source. Multi-day events appear on every day they run.
**Under revision — see DECISIONS.md D16:** OpenActive alone can clear a raw count, so the criterion is proposed to become *≥1,000 distinct events (series counted once) with ≥150 in each of sport, community, culture and music.*

**P1a — Ingestion (wk 3–4).** Fetcher, frontier, robots, politeness. Dice + Meetup sitemaps, Eventbrite via `/d/london/`. iCal tier. JSON-LD extractor with the §4.1 guards. Venue resolution. **Exact-id dedup only.**
*Exit:* ≥5,000 events from ≥5 sources. `parse_skip_ratio` > 0.7. Daily incremental < 15 min.

**P1b — Dedup + review (wk 5–6).** Three blocking strategies, hard blockers, abstain-aware scorer, logistic regression fitted on the golden pairs. Admin review UI. `event_alias`, merge log, the recompute path. **20 hand-picked independent venue adapters** — the thin tail slice.
**Also in P1b — a listability classifier.** D22's attraction rule is a hand-tuned depth-2 tree
(`dark_weekdays == 0 OR slots_per_day >= 4`). It is worth replacing with a fitted shallow tree once
there are labels, because the thresholds are calibrated on one source in one city and will not
transfer. **Two labels, not one:** *collapse* (a facility selling interchangeable slots) and *do not
list* (gift-card redemptions, VIP add-on packages, private hire, car parking). Our own collapsed set
already contains "Frameless Gift Card Redemption", which is not an event at any cadence.

Reuse the labelling session and review UI this phase already needs for dedup — the same
infrastructure, a different target. **Cheap action to take before then:** persist the cadence features
per group at classification time, so a training set accumulates instead of being reconstructible only
as today's snapshot. Features worth logging beyond the two in use: time-of-day spread (attractions
spread evenly across opening hours, shows cluster at 19:30), price variance across occurrences,
whether the listing name matches its venue name (generic across cities, unlike a title pattern), and
the venue's total distinct listings. Keep the rule as the baseline and adopt a model only if it beats
it on held-out data; disagreement between the two is a good review queue.

*Exit:* **Blocking recall ≥90%** (the metric that catches what scorer recall cannot `[A12]`), scorer precision ≥95%, review queue < 50 pending/day. Ronnie Scott's two houses stay separate.

**P2 — Intelligence (wk 7–10).** llama.cpp with windowed input, 4B default, 12B escalation. Gemini vision tier behind the cost governor. `extraction_confidence` calibrated. Valhalla + two-stage query. `ST_AsMVT` tiles. Full-text search.
*Exit:* **ECE < 0.10**, bottom decile ≥5× the error rate of the top decile on 200 held-out pages. Warm isochrone p95 < 500 ms (cold stated separately). Hosted LLM < $1/wk **and** GPU time < 2 h/day.

**P3 — Growth.** Discovery crawler with human-in-the-loop source approval (§5.3.1: seeds from OSM, organiser link-outs and the GLA venue table; the primary-source test). Organisers. Transit isochrones (OTP2). Accounts, saved searches, alerts. A second city.

### 12.1 Deferred — title normalisation

Titles are stored exactly as the source states them. The community-timetable source (D24) states
them like this, and these are real rows in the database now:

```text
Cycle**
$ Pre-Ballet 3-5yrs.
ZUMBA®
Zumba® Melody
Gentle Yoga Angie
```

Footnote markers and trailing punctuation carried out of a PDF cell, a price marker glued to the
front, case that varies inside one document, a bare trademark, and twice the instructor's name
sitting in the title. **Every one is a faithful extraction** — the cell really does read
`Cycle**` — which is the part worth recording: this is presentation-layer normalisation, not an
extraction bug, and the extractor is behaving correctly and has tests asserting exactly this
output. A fix that reached into the extractor would be making it lie about the document.

The cost is not only cosmetic. An instructor name in the title splits one weekly class into six
separate events, one per instructor, so it degrades dedup as well as display: `ZUMBA®` and
`Zumba® Melody` do not block together and are therefore never scored as the same class.

Deferred under the bar above — it changes how events read, not whether they are there. No design
here on purpose.

---

## 13. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| **ToS/contract, post-*Ryanair*** | Moderate once public (non-profit + link-back lowers it, doesn't remove it) | Clean core (OpenActive, Ticketmaster, iCal, granted feeds, council data) must stand alone; ask before scraping; `tos_status` gates the crawler; no prohibited source is load-bearing |
| **Sustainability of a non-profit** | The project dies of attrition, not litigation | Running cost must stay grant-fundable *and* self-fundable (§10.1); CIC registered before P3; ingestion must survive you not touching it for a month |
| **The tail is the product and it's the expensive part** | You ship a worse Dice.fm | Independent venues have ~10–30% JSON-LD, several 403s, no sitemaps — i.e. ~100% LLM. **20 venue adapters in P1b** to find out early whether the LLM tier works on real HTML, before three phases depend on it |
| Occurrence model retrofitted late | Rewrite | It's in P0 migrations. Non-negotiable |
| Blocking failures invisible to scorer metrics | Miss a third of London while reporting 95% | Blocking recall as a distinct mandatory metric |
| `is_free` poisoned by `lowPrice: 0` | Instant loss of trust | `price_state`, never a bool; free requires a token or a second source |
| `projection_hash` never matches | Silent 5× cost | `parse_skip_ratio` on the coverage endpoint from day one |
| KV cache OOM / 3× GPU time | P2 slips | Window input, quantise KV, 4B default. **Benchmark before committing** |
| Single-machine SPOF + self-pausing DB | Silent staleness, dead demo | Freshness alert at 48 h; Supabase keepalive; know the $50/mo floor |
| Golden set skipped under time pressure | Every threshold a guess | Named owner, hour budget, started in P0 |
