# Adversarial review #1 — findings log

Two independent reviews of `PLAN.md` v1, 2026-09-09. Review A attacked the data model, dedup and LLM economics. Review B verified factual claims against the live web and **fetched the target sites directly**. Measured numbers below are empirical, taken on 2026-09-09.

`PLAN.md` v2 incorporates the accepted findings. This file is the audit trail — read it before re-litigating a decision.

---

## Measured facts (review B, fetched 2026-09-09)

### Anti-bot reality — I was wrong about who is defended

| Site | Browser UA | `Go-http-client/2.0` |
|---|---|---|
| eventbrite.co.uk `/e/…` | 200 | **200** |
| dice.fm `/event/…` | 200 | **200** |
| skiddle.com `/whats-on/London/` | 200 | — |
| timeout.com/london | 200 | 200 |
| **ra.co** `/events/uk/london` | **403 (DataDome)** | — |
| **southbankcentre.co.uk** `/whats-on` | **403** | — |
| ronniescotts.co.uk | **403** | — |

v1 claimed Eventbrite and Dice sit behind Cloudflare. **They don't.** Only RA (DataDome) and several independent venues are defended. The Playwright fallback pool is not needed for the platforms — it's needed for the *independent tail*, which is the opposite of what v1 assumed.

### Eventbrite sitemap

| Fact | Measured |
|---|---|
| Total event URLs, eventbrite.co.uk | **85,739** (`event_pages00` 50,000 + `event_pages01` 35,739) |
| Distinct `lastmod` values across all 85,739 | **2** (`2026-09-08T05:01:56Z`, `…:57Z`) |
| Geo metadata in sitemap | **none** — URLs are `/e/<slug>-<id>` only |
| London share, 30-page random sample | **0/30** → 95% upper bound ≈ 10%, plausibly 3–5k not 5–10k |

Consequences: `lastmod` is the sitemap *build* timestamp, so sitemap diffing detects URL set membership only — never an edited event. And you cannot geo-filter from the sitemap, so finding London means fetching pages to read the address. At 1 req/s that is ~24 h for Eventbrite alone. Route discovery through `/d/united-kingdom--london/` instead (200 OK; `/d/` is not disallowed by robots.txt, `/directory/` is).

### Dice sitemap — the best source on the list, and v1 ranked it fifth

| Metric | Measured |
|---|---|
| Total URLs / event URLs | 30,391 / 22,219 |
| **URLs ending `-london-tickets`** | **6,253** |
| Next largest cities | paris 940, manchester 674, bristol 617 |

**Dice slugs embed the city**, so the frontier geo-filters for free from the sitemap. Detail pages return full `MusicEvent` JSON-LD with `startDate`, `endDate`, `eventStatus` and a `PostalAddress`.

Note Dice's robots.txt sets `Content-Signal: search=yes, ai-train=no, use=reference`, framed as an express Art. 4 DSM Directive reservation. Inference is not training, so parsing is arguably fine — but that must be a deliberate config decision, and it conflicts with the **free** Gemini tier (see below).

### JSON-LD prevalence — right for platforms, badly wrong for the tail

- Eventbrite 30-page sample: **27/30 (90%)** valid `Event` JSON-LD with `startDate`, `location.address`, `offers.AggregateOffer`.
- Independent London venues: Roundhouse **0** `Event` types; Barbican `/whats-on` **0** ld+json; RVT **0**; Fatsoma `/discover/london` **0**; Ronnie Scott's 403; ICA 404; Southbank Centre 403.

v1's "60–80%" is a blend of two very different populations. Tier-1 platforms ≈ **85–95%**; independent tail ≈ **10–30%**. This inverts the LLM cost model for P3.

---

## Corrections to v1's factual claims

| # | v1 claim | Verdict | Correction |
|---|---|---|---|
| B1 | Vercel Hobby for the UI | **Wrong past a private POC** | Hobby is non-commercial only (Fair Use Guidelines + ToS); "commercial" is defined broadly enough to include ads, payments, or being paid to build it. Hobby also caps functions at 10s default / 60s max — bites any route calling the isochrone service synchronously. Use Cloudflare Pages/Workers (no such clause) or budget Vercel Pro $20/mo. |
| B2 | "Facts aren't copyrightable" as the legal defence | **Inverted** | The controlling issue is **contract**, not copyright. *Ryanair v PR Aviation* (C-30/14, retained in UK law): where a database is *not* protected by copyright or the sui generis right, the Directive's user-protections don't apply either — so the operator is **free to prohibit scraping by contract**, enforceably. "The data isn't protected" makes their position *stronger*. Separately, *BHB v William Hill* means Eventbrite probably can't claim database right over its own listings (investment in **creating** data doesn't count, only **obtaining/verifying**) — helpful, but it removes only one of three weapons. |
| B3 | Skiddle = "official free API", `tos_status: allowed` | **Wrong** | Skiddle's API terms: *"non-commercial use only… commercial use must be first approved in writing"* and *"You will not use the information on any website… which **directly competes with the business activity of Skiddle Ltd**."* Locale directly competes. Also requires crediting Skiddle by name and logo. **Email dev@skiddle.com before P0.** |
| B4 | Meetup GraphQL API | **Wrong — not free** | Creating an OAuth consumer requires an active **Meetup Pro** subscription (~$55/group/month), approval discretionary. Drop the API. Sitemap route verified working: `meetup.com/events-index-sitemap.xml` → `sw_events_N.xml.gz`, detail pages emit `Event` JSON-LD. That puts Meetup in the ToS-grey bucket, not the official-API bucket. |
| B5 | Nominatim public at 1 req/s | **Wrong limit** | 1 req/s is the *interactive* ceiling. OSMF policy: *"scripts that are run at regular intervals are restricted to **4 requests per minute**"*, bans systematic queries, requires a non-stock UA and client-side caching. 4/min = 5,760/day, still fine for venue-level caching — but config must say `4/min`. Better: **OS Places API as primary** (free tier, UK-only, purpose-built, no policy risk). |
| B6 | Full cold pass 25k pages ≈ 52 min | **Wrong for Eventbrite** | No geo in sitemap + useless `lastmod` ⇒ ~24 h for Eventbrite alone unless you route via `/d/london/`. Crawling *is* a bottleneck once volumes are honest. |
| B7 | vLLM `guided_json` | **Stale** | Deprecated as of vLLM v0.12.0. Use `structured_outputs: {json: …}` / `StructuredOutputsParams(json=…)`. Backends now xgrammar / guidance / lm-format-enforcer, `auto` default; Outlines no longer listed. Ollama `format: <schema>` and Gemini `response_schema` both **confirmed current**. |
| B8 | Batched local LLM 250–500 tok/s aggregate | **Optimistic ~3×** | In llama.cpp `n_ctx` is a **shared pool** across slots: `n_ctx=8192, n_parallel=8` gives each sequence 1,024 tokens. 12B Q4_K_M ≈ 7.3 GB weights on a 12 GB card leaves 3–4 GB for KV. Realistic: **2–4 slots, ~80–150 tok/s aggregate.** Single-stream 35–55 tok/s is **confirmed** (Gemma 3 12B Q4_K_M on a 4070 ≈ 42 tok/s). *No published benchmark exists for this exact batched config — benchmark before committing to P2 exit criteria.* |
| B9 | Cloud Run "genuinely free" | **Confirmed, with a trap** | 2M req / 180k vCPU-s / 360k GiB-s confirmed. But the free tier is *"a spending based discount using **Tier 1** pricing"* — and **europe-west2 (London) is Tier 2**. Deploy to **europe-west1 (Belgium)**, Tier 1, ~10 ms from London. Egress free tier is 1 GiB/mo **North America only**; London JSON egress is billable from request one. Artifact Registry free tier is 0.5 GB. |
| B10 | R2 10 GB + zero egress | **Confirmed, with a production gotcha** | Serving `.pmtiles` from the managed `r2.dev` domain is explicitly *"not intended for production usage"* — variably rate-limited (429s), throttled, and **no caching**. You must attach a **custom domain on Cloudflare** to get caching. ~£10/yr for the domain. |
| B11 | Gemini Flash free tier | **Confirmed, compliance flag** | Free-tier prompts may be used to improve Google's products. You'd be feeding third-party publisher content into that — directly against Dice's `ai-train=no` signal. **Use a paid key for anything scraped.** Small cost, large chunk of the §9 defence. |
| B12 | Supabase free | **Confirmed, one nit** | 500 MB DB, 1 GB storage, 5 GB egress, **max 2 active projects**, pauses after 1 week inactivity. PostGIS is one-click, **not preinstalled**. The pause is a demo-day failure mode, not just a dev nuisance — add a keepalive. |
| B13 | Neon free alt | **Confirmed** | 0.5 GB/project, 100 CU-hours, 10 branches. **Scale-to-zero after 5 min cannot be disabled on Free** — a real latency tax on a map UI. |
| B14 | Valhalla ~100 MB PBF, ~2 GB RAM | **Confirmed** | Geofabrik `greater-london-latest.osm.pbf` = 128.6 MB today. Memory-maps tiles on demand; 2 GB realistic. auto/bicycle/pedestrian isochrones confirmed. OTP2-for-transit-in-phase-3 is right. |
| B15 | Ticketmaster free, ~5k/day | **Confirmed** | 5,000 calls/day, 5 req/s, GB coverage in Discovery API v2. Note the separate *International* Discovery API is **closed to new keys** — don't follow a stale tutorial there. |
| B16 | Protomaps `.pmtiles` on R2 + MapLibre | **Confirmed** | Real, documented, widely used. Combine with B10 (custom domain). Cloudflare is noticeably slower than S3+Lambda for range requests. |
| B17 | Sentry free | **Confirmed** | 5,000 errors/mo, 1 user, 30-day retention. |

---

## Design findings (review A)

Ranked by severity = (breaks the product) × (fails silently).

### A1 — CRITICAL. Scalar `starts_at_utc` cannot represent a run; the date filter makes runs invisible
*Van Gogh: Poets and Lovers*, National Gallery, 14 Sep – 19 Jan: one JSON-LD blob, one row, `starts_at_utc = 14 Sep`. A user filtering "this week" on 3 November never sees it. Same for *The Mousetrap* (no end date at all — `ends_at_utc` NULL simultaneously means "unknown", "same day" and "runs forever"), All Points East, Open House. Fails silently. Also blocks dedup: a 4-month span can never match within a ±4h window.
**Fix:** `event_occurrence` with a `tstzrange span` and GiST index; every date query becomes `span && tstzrange($from,$to)`. **P0 — this is the only finding that is genuinely expensive to retrofit**, and A2/A4/A9 all depend on it.

### A2 — CRITICAL, silent. Day-precision events can never dedupe against timed ones
Time Out: "Bonobo — Saturday 8 November, Alexandra Palace" (no time). Dice: `2025-11-08T19:30:00Z`. Stored at local midnight, that's 19.5 h apart — outside the ±4h block, and vetoed by the >6h blocker even if retrieved. This kills dedup against exactly the editorial sources that are your differentiation, while working fine between the two APIs that already agree.
**Fix:** block on local calendar day when either side is day-precision; make the time signal **abstain** rather than score 0; condition the 6h veto on both sides being `exact`. Never store unknown time as `00:00` — users will be shown "midnight".

### A3 — HIGH. `UNIQUE (url_hash)` makes one-page-many-events structurally impossible
Time Out's "25 best things to do this weekend" = one URL, 25 events. Cafe OTO `/programme/` = a month. A PDF flyer = 6 dates. These are *exactly* what the LLM tier exists to serve. The obvious workaround (`url#1`…`url#25`) breaks re-crawl matching the moment the article is reordered → 25 fresh duplicates per crawl.
**Fix:** split `fetched_page` from `source_event`; key the latter on `(page_id, within_page_key)` where `within_page_key = sha256(title_norm || start_date)` — content-derived, stable across reordering. Also drop the global `UNIQUE(url_hash)` to per-source: two sources can legitimately `rel=canonical` to the same URL.

### A4 — HIGH. No update path for a re-crawled observation; unmerge is not implementable as specified
A Fabric show is postponed 12 Mar → 4 Jun and moves room. Re-parse blocks on the *new* time, retrieves nothing, inserts a **second** event. The original keeps `status = scheduled` and its URL still 200s, so `delisted` never fires and confidence never decays. **Ghost event.** Same for a venue move (Brixton → Hammersmith), which also breaks the 750m block. And on unmerge: the losing side has no `event` row, so you mint a new id — but `event_tag`, `series_id`, saved searches and shared permalinks all point at the survivor, with no alias table.
**Fix:** declare `event` a **pure projection** of `event_source_link` + `source_event.payload` + an `event_override` table that always wins. Re-crawl of a linked observation calls `recompute_event`, never the insert path. If recomputation moves an event outside merge tolerance of its siblings, emit a `split` candidate rather than deciding silently. Add `event_alias` (301 through it) and `event_merge_log`.

### A5 — HIGH. `confidence` is four quantities in one column, and it gates the API
It currently means: P(this is real, not hallucinated) ∧ P(it happens) ∧ trust-in-parse ∧ source prior. A Ticketmaster arena show 11 months out scores high; a hand-typed Windmill Brixton listing for tomorrow scores low. **Both are certainly happening** — and `min_confidence` now hides the grassroots half of London, which is the half an aggregator exists to surface. The P2 exit criterion ("correlates with manual spot-checks") is unmeasurable: a human looking at a page cannot label *probability it happens*.
**Fix:** split into `extraction_confidence` (P(parse matches page) — directly validatable on the golden set; features: extraction method, completeness, validator warnings, cross-source agreement, mean token logprob; logistic regression + isotonic calibration), `corroboration` (int source count + max tier — **not** laundered into a probability; surfaced as "also on Skiddle, Dice"), and `last_confirmed_at` (rank on age, don't blend). New exit criterion: *ECE < 0.10 and the bottom decile has ≥5× the error rate of the top decile, on 200 held-out pages.* True cancellation-probability needs a year of observed cancellations at a 1–3% base rate — a model that always says "not cancelled" is 97–99% accurate and useless; it must be scored PR-AUC on the cancelled class.

### A6 — HIGH. Blocking geometry is internally inconsistent and auto-merges distinct events
**(a)** Block retrieves ±4h; veto fires >6h. The 4–6h band is unreachable — the veto is dead code.
**(b)** 750m doesn't cover large sites: postcode centroid vs building entrance vs OSM polygon centroid spans >1 km at Alexandra Palace; ExCeL is 1.5 km end to end. Also Kew, Hampton Court, the Olympic Park, Crystal Palace.
**(c)** `UNIQUE (name_norm, postcode)` — JSON-LD `PostalAddress` often carries only `addressLocality: "London"`, and Postgres treats NULLs as distinct, so "The Windmill Brixton" is inserted once per source and the venue signal (0.25, second-heaviest) **silently never fires for exactly the tail venues that need it**.
**(d)** Same-source pairs are scored as independent observations. They're the opposite — a source has already deduped itself.
**Failure:** Ronnie Scott's first house 18:30 and late show 21:30, same artist, same title, same room, both from Ronnie Scott's own site: title 0.35 + venue 0.25 + distance 0.10 + organiser 0.10 + time (180 min → 0.25 × 0.20 = 0.05) = **0.85 → auto-merge.** You delete half their programme. Same shape at the Comedy Store, Soho Theatre, every multi-room club night.
**Fix:** block window = veto window (pick 6h). Per-venue `match_radius_m`, default 750, set from OSM polygon extent for large sites. `UNIQUE (name_norm, coalesce(upper(replace(postcode,' ','')), ''))` + a resolve step (existing venue within 250m with `similarity > 0.6`), and never create a venue without a successful geocode. **Hard blocker: same `source_id` + non-overlapping spans → never merge**, and require `room` match before any same-venue same-night merge. Also `series_id` veto must be `a.series_id IS NOT NULL AND b.series_id IS NOT NULL AND a.series_id <> b.series_id` — with `IS DISTINCT FROM` it vetoes every merge between two unseriesed events.

### A7 — HIGH. Fixed weights don't renormalise over available signals, so the review queue floods
A missing signal scores 0, not "unknown". Neither Ticketmaster nor Skiddle exposes a promoter, so organiser (0.10) is always absent → achievable max ≈ 0.90 → the 0.85 gate is really 0.94 on available signals. Fontaines D.C. at O2 Academy Brixton from two APIs scores 0.90 and merges; change the Skiddle title to "Fontaines D.C. (Brixton Academy)" so the venue-name strip misses and it drops to 0.83 → **the most obvious duplicate in the database needs a human.** Worse: any pair where venue resolution failed on one side caps at 0.75 — above the review floor, below the merge gate — so **every unresolved-venue pair lands in review permanently**, and the queue is unusable by week 4.
**Fix:** `score = Σ(wᵢsᵢ over available i) / Σ(wᵢ over available i)`, with an explicit `available` predicate per signal and a minimum-evidence rule (never auto-merge on <3 available signals). Re-derive thresholds afterwards — the current numbers are calibrated against a scorer that doesn't exist. Distance and venue-match are near-duplicates of one fact (0.35 of weight), so a venue typo double-penalises: make distance blocking-only, or condition it on `venue_id IS NULL`. And since 100 labelled pairs are already mandated, **fit a logistic regression** — still explainable (coefficients + per-feature contributions in `features jsonb`), still deterministic, and it makes the threshold a cost tradeoff instead of a guess. Ship the hand weights as the initialisation.

### A8 — MEDIUM-HIGH. Online and hybrid events fall out of the system entirely
`ST_DWithin(NULL, …)` yields NULL, so online events are never retrieved, never deduped, and the "one is online, one is physical" veto has no online↔online counterpart. "London Futurists — hybrid" on Meetup (`OnlineEventAttendanceMode`) and on Conway Hall's site (25 Red Lion Square) is vetoed outright. And with only `?bbox=` / `?near=` / isochrone as spatial entry points, online events are ingested, stored, deduped badly, and **never displayed**.
**Fix:** `attendance_mode enum(offline|online|mixed)` matching schema.org; hybrid carries both `venue_id` and an online URL. Second blocking strategy for non-`offline`: time + title trigram + organiser, no geo predicate. Veto only `offline` vs `online`, never `mixed`. Add `?include_online=` and decide deliberately whether online events appear in isochrone results.

### A9 — MEDIUM-HIGH. Dedup is order-dependent greedy clustering with no event↔event merge
Corsica Studios, one night, 23:00. A = Dice "Anz", B = RA "Anz b2b Or:la", C = venue site "Or:la". Order A, C, B: A/C score ~0.55 and don't merge; B then scores ≥0.85 against **both**, the pipeline picks one, and the loser is a **permanent** duplicate no future crawl can fix. Order B, A, C resolves correctly. Your eval won't catch it because the harness has its own fixed insertion order. Also `merge_candidate(a_event_id, b_event_id)` implies an event-event merge that §3 never specifies — not id survivorship, not the loser's tags or links.
**Fix:** when a candidate scores above threshold against ≥2 events, that is evidence *those* events should merge — enqueue an event-event candidate rather than picking arbitrarily. Specify `merge_events(survivor, loser)`. Add a nightly re-clustering pass (connected components over the last 30 days, with a max-cluster-diameter guard so one bad edge can't chain "Anz" to "Ben UFO", escalating to a human when the guard trips). And don't lean on series for correctness — the unconditional *different local calendar date → never merge* blocker works on the first crawl, which series detection cannot (it needs 3 observations, i.e. 3 weeks). Note the "regular interval" detector also misses monthly-by-weekday patterns (28/35/28 days) — a large slice of London's club calendar.

### A10 — MEDIUM-HIGH. Tier 0 treated as terminal truth; both directions of the `content_hash` short-circuit fail
**(a) `is_free` poisoning.** Very common: `"offers": {"@type":"AggregateOffer", "lowPrice":"0"}` where £0 is a waitlist, a guestlist entry on a £25 gig, or "price not published". `?free=true` — a headline feature — fills with paid events. Most trust-destroying bug on the list, because users can check it instantly.
**(b) Stale markup outlives the truth.** A red CANCELLED banner injected client-side while server-rendered JSON-LD still says `EventScheduled`. Tier 0 never reads visible text; combined with the hash skip, the event stays scheduled and you send someone to Hackney on a Tuesday.
**(c) The hash never matches and the economics silently invert.** Pages carry relative-time strings ("in 3 days"), "14 people viewing", rotating related-event rails, CSRF tokens. Hash differs every fetch → re-parse everything daily → you find out from a GPU/Gemini bill weeks later.
**Fix:** hash a **normalised projection** (`title|start|end|price|status|venue|first 500 chars`) from the tier-0 extractor, keeping a raw-bytes hash as the separate fast gate. Instrument `parse_skip_ratio` per source on `/v1/meta/coverage`, alert below ~0.7 after warmup — turns (c) from a bill into a dashboard line on day one. Regex rendered text for `cancel|postponed|sold out|rescheduled|from £|free entry` and escalate on disagreement with markup. Treat `price == 0` as **unknown**. Give tier 0 an abstain path too: `Event` markup on a URL matching a `listing` pattern, or with a name matching `/(best|top|things to do|guide|what's on).*(london|week|month|20\d\d)/i`, is SEO/aggregator markup. Add a measured per-source `jsonld_trust`.

### A11 — MEDIUM. KV-cache arithmetic, not output tokens, is what fills a 12 GB card
Mistral-Nemo-12B: 40 layers × 8 KV heads × 128 head_dim × 2 (K,V) × 2 bytes ≈ **160 KB/token**. Gemma-2-9B ≈ **344 KB/token** (unusually large head_dim). A trafilatura extract of a venue page is 3–8k tokens. Batch 16 × 6k on Nemo = **15.7 GB of KV** on top of 7 GB of weights, on a card also driving a display — OOM before the first token. Batch 8 × 4k ≈ 5.2 + 7 = 12.2 GB — still doesn't fit. Prefill also dominates: 6k input at 1.5–3k tok/s is 2–4 s before any decode, so "6–9 s/event" is really 8–13 s.
*Review B reached the same conclusion independently by a different route (llama.cpp's shared `n_ctx` pool). Two independent derivations agreeing is the strongest signal in this document.*
**Fix:** **window the input** — §7.3's pre-filter already locates date-like tokens, so send ±600 tokens around the best match, not the page. Cuts KV 3–5× and is the single change that makes batching fit. Enable KV quantisation (`--cache-type-k q8_0 --cache-type-v q8_0`), roughly halving KV again. Default tier 1 to a **4B-class** model with constrained decoding and reserve the 12B for low-confidence escalation. Prefer llama.cpp with parallel slots over vLLM (weak GGUF support, no headroom at this VRAM).

### A12 — MEDIUM. P1 is three phases wearing one hat, and its recall metric is structurally blind
P1 contains: fetcher + frontier + politeness, sitemap ingestion for three sites, the JSON-LD extractor, venue resolution + geocoding, dedup v1, an admin review UI (a second application), *and* the golden dataset — in three weeks. Any two of those is three weeks. The golden set alone is 20–40 h of human labelling, not parallelisable with the work that consumes it, and listed as a trailing clause: it will be skipped, and then every threshold is a guess, which is the exact outcome it exists to prevent.
Worse, "dedup recall ≥85% on golden pairs" **cannot detect A2, A6b or A8** — those are *blocking* failures, so the pairs never reach the scorer, and a curated pair set doesn't sample the pairs your blocker fails to generate. **You can hit 95%/85% with a blocker that misses a third of London.**
**Fix:** split into P1a (fetch + politeness + JSON-LD + venue/geocode; exit: 5k events, exact-id dedup only) and P1b (dedup + review UI; exit: the quality gates). Start the golden set in P0 against the two APIs, with its own owner and hour budget. Add **blocking recall** as a distinct mandatory metric: of the golden positive pairs, what fraction does the block query even retrieve? That one number would have caught A2, A6b and A8 before they shipped. Also split P2's isochrone criterion cold/warm — a cold 45-min drive isochrone over a London extract can exceed a second; only the warm path meets 500 ms, which is fine but must be stated.

---

## Sources v1 missed

1. **OpenActive** — the biggest miss. UK-wide open-data standard for activity/sport/physical-activity events, published as RPDE feeds under **CC-BY 4.0**, explicitly designed for third-party aggregators, with a public status dashboard of every publisher. The **only** meaningful London event source with an affirmative open licence. Belongs in P0 next to Ticketmaster, because it is the one you can build a *public* product on with zero legal ambiguity.
2. **London Datastore — Cultural Infrastructure Map.** GLA-maintained, openly licensed, geocoded register of London's venues, theatres, music venues, galleries, studios. A free authoritative seed for the `venue` table that removes most cold-start geocoding. Ships with a WMS/query service.
3. **OSM/Overpass + Wikidata** for venue seeding and alias resolution — complements #2, and you're already running an OSM extract for Valhalla.
4. **Bandsintown API** — self-serve keys still available. (Songkick is **not** processing new API key applications.)
5. **iCal/RSS from venues and universities** — Barbican, LSE, UCL, KCL, museums. Deterministic, cheap, explicitly published for consumption, Tier-0 parseable, zero ToS risk. v1's extraction tiers have **no iCal path at all**; it's ~50 lines.
6. **TfL Unified API** (no key needed for metadata) — station/stop geometry for the isochrone UI and "nearest tube" on event pages.

---

---

## Measured facts (review C, fetched 2026-09-10)

### Independent venue tail — iCal is rare and the websites are rotting

Sampled 40 seeded London venues holding a `website` value (music venues, theatres, arts
centres, cinemas, museums, galleries, libraries, community centres), homepage only, 1 req/s.

| Signal | Result |
|---|---|
| Website value that isn't a URL at all | 1 of 40 (the literal string `unicorn theatre`) |
| **Host unreachable** | **11 of 39 — 28% link rot** |
| iCal *link* advertised | 2 of 28 reachable — 7% |
| **iCal feed that actually serves iCalendar** | **1 of 28 — 3.6%** |
| Any JSON-LD present | 14 of 28 — 50% |
| **`Event` JSON-LD present** | **1 of 28 — 3.6%** |

Both hits were the WordPress *The Events Calendar* convention `<site>/events/?ical=1`, so
that convention is worth probing directly rather than only scanning for `href`s.

**A discovered link is not a feed — validate by parsing.** Of the two, only
`stmagnusmartyr.org.uk` serves real iCalendar (14,983 bytes, `text/calendar`, 30 VEVENTs).
`mapstudiocafe.com/events/?ical=1` returns **HTTP 200 with a zero-byte `text/html` body**
while its `/events/` page still visibly runs the plugin. A second independent sweep of 30
further venues found **9 of 26 candidate URLs were this same HTTP-200-but-HTML false
positive** (`cadoganhall.com`, `chickenshed.org.uk`, `criterion-theatre.co.uk`, …) and **zero**
validated feeds. So discovery MUST fetch the candidate and require ≥1 `VEVENT` before
recording a hit; counting links overstates the rate by roughly 2×.

**Combined across both sweeps: ~58 venues probed, 1 working iCal feed.**

**Method caveat, stated because it bounds the conclusion:** homepages only. `Event` markup
normally lives on event *detail* pages, so **3.6% is a floor, not the tail's true tier-0
rate** — it does not yet refute the 10–30% estimate in "JSON-LD prevalence" above. Sampling
event pages is the follow-up that would settle it. n=40 is also small.

**What it does support regardless of that caveat:**
1. **iCal is not a volume play.** At ~2-4% *validated* it is worth building — it is the
   cleanest possible source (D2) and a genuinely different adapter shape — but it will not
   fill the map, and the naive link-scan rate is about double the real one.
2. **The CIM `website` column needs validation and refresh, not trust.** 28% dead and
   unvalidated free text. It is still the best available seed for feed discovery and the D2
   permission emails; it just cannot be treated as clean.
3. **The independent tail will need the LLM tier**, and the P2 cost model should not assume
   tier-0 rescues it.

## What both reviews said not to second-guess

Structured-data-first over LLM-first (empirically vindicated: 27/30 Eventbrite pages carry complete `Event` JSON-LD with price and address) · `source_event` never merged + `event_source_link` for provenance · venue as a first-class geocoded entity with a permanent cache · Postgres as the queue · PostGIS `geography` not `geometry`, GiST on `(geog, span)`, keyset pagination, `pg_trgm` over Elasticsearch · the golden dataset as a named deliverable · `delisted ≠ cancelled` with decaying confidence · the abstain path as a cheap first-class schema branch (the difference between missing data and *poisoned* data) · cutting Instagram · storing local time + IANA tz alongside UTC · `prompt_version` on every observation · the cost governor failing closed · one JSON Schema as codegen source for Go/TS/Py/LLM · Valhalla self-host with the two-stage `ST_DWithin` → `ST_Within` query and a grid-snapped cache key · Protomaps `.pmtiles` + MapLibre.

---

## Explicitly unverified — do not rely on these

- Whether Cloud Run's free tier is region-restricted to us-central1/us-east1/us-west1. Secondary sources claim it; Google's pricing page instead describes a spending-based discount at Tier 1 pricing. Irreconcilable from public docs. **Safe action is the same either way: deploy europe-west1.**
- Batched tok/s for a 12B Q4 on a 12 GB 4070. No published benchmark for this config. The memory arithmetic says v1 was optimistic; **benchmark before committing to P2 exit criteria.**
- Total Meetup London event count — sitemaps confirmed fetchable, not enumerated.
- **`Event` JSON-LD rate on independent venue *detail* pages.** Review C measured 3.6% on
  homepages, which is a floor and not comparable to the 85–95% tier-1 figure. Sample event
  pages before using either number in a cost model.
- Whether Skiddle would grant commercial permission. Only they can answer. **Ask before P0.**
