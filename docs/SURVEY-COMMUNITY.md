# Community-source survey — London, 2026-09-20

What London's community organisations actually publish, and in what format. Run to unblock
the **community** category, which had zero events while every other category had real data.

Method: `eval/survey/` — `uv run python -m eval.survey.probe --city london`, then
`uv run python -m eval.survey.report eval/survey/reports/london-community-2026-09-20.json`.
Raw per-page results are in that JSON; every number below is recomputed from it.

**Scope:** 43 targets — the 32 London boroughs plus the City of London, 3 city-wide
aggregators, 4 library services/platforms, 3 leisure operators other than Better/GLL.
241 pages fetched at <=1 req/s with an identifying User-Agent, robots.txt checked first on
every host. No paid service was used.

---

## The headline

**No London council publishes its events in any format that is cheap for us.**

| Format | Cost to us | Targets |
|---|---|---|
| iCal feed | none — adapter exists and is tested | **0** |
| JSON-LD `Event` | none — extractor exists | **1** (Visit London, a commercial tourism site; no council) |
| Structured listing HTML | a model call per page (D23) | **28** |
| PDF timetable | the recurrence work | **0** |
| JS-only | a browser we do not have | 1 |
| Nothing found | — | 7 |
| Bot-blocked | an email (D2) | 5 |
| Unreachable | — | 1 |

Across **241 pages on 43 hosts: zero `.ics` links, and zero council pages carrying
schema.org `Event` markup.** Fifteen cached pages do carry JSON-LD — `WebSite`,
`BreadcrumbList`, `Organization`, `WebPage`, `ListItem`, `SearchAction` — so the markup habit
exists; it is simply never applied to events. Exactly one cached page carries an `Event`
node: visitlondon.com's homepage, which is not a community source and blocks us anyway
(below).

**This settles the priority question the survey was run to answer.** The parallel recurrence
/ PDF-timetable work is **not** on the critical path for community data: not one council
publishes a PDF timetable as its events listing. The D23 listing-extraction tier is the only
path to this category, and it already exists. Nothing here is free.

## robots.txt

**43 of 43 hosts allow us. Zero disallows.** robots.txt was fetched before any other request
to each host, and no page below was fetched against a stated restriction.

Not one refusal is a genuine result, not an absence of checking: Camden, for example, serves
a long `Disallow` list (`/web/guest/signin`, various confirmation pages) that simply does not
cover its events pages.

Permission is a separate question and the answer there is "nobody has been asked" — the seed
config stays `tos_status: ask` (D2).

## Reachability

| | |
|---|---|
| Targets | 43 |
| robots-allowed | 43 |
| Read successfully (not blocked) | 37 |
| Yielding a usable format | 29 |
| HTTP statuses across 241 pages | 142×200, 75×404, 21×403, 3×400 |
| Redirects followed | 23 |

### Bot-blocked — 5 targets, all D2 "ask" candidates

These answer a plain, rate-limited, robots-respecting GET from an identifying User-Agent with
a refusal. **They are not worked around.** A block is an email to send, not an obstacle to
route past — and these are public sector bodies who would very likely say yes.

| Target | How it blocks |
|---|---|
| **Barnet** (`barnet.gov.uk`) | HTTP **200** with an Imperva "Pardon Our Interruption" interstitial — costs a page fetch and looks like a JS-only site unless you check for it |
| **Enfield** (`enfield.gov.uk`) | HTTP 403, every path |
| **Lewisham** (`lewisham.gov.uk`) | HTTP 403, every path |
| **`merton.events.mylibrary.digital`** | HTTP 403, every path |
| **`newham.events.mylibrary.digital`** | HTTP 403, every path |

The last two matter more than two boroughs' worth. `*.events.mylibrary.digital` is **Civica's
shared library-events platform**, found by the survey itself: Merton's and Newham's "Libraries
events" links both leave the council domain for it. One adapter would serve however many
boroughs run it, and library events are exactly the D3/D1 unmonetisable community content no
incumbent carries. **It is the single highest-value email on this list** — one conversation
with Civica or with the boroughs potentially unlocks a multi-borough source.

Visit London (`visitlondon.com`) also blocks: its homepage let us through once, carrying 9
JSON-LD `Event` nodes, while `/events`, `/things-to-do` and every deeper path returned 403.
Intermittent, commercial, and not a community source — ignore it.

### Unreachable — 1

**Hammersmith and Fulham** (`lbhf.gov.uk`) returns HTTP 404 for every path tried *including
its own root*, to an identifying User-Agent. A council website that 404s its own homepage is
almost certainly refusing the client rather than genuinely missing, but that was not verified
and no User-Agent was spoofed to find out. Treat as "ask".

## What the 28 listing sources actually contain

`extract.listing.is_listing_page` is a structural test — >=2 DOM rows of (title, nearby date),
never a URL guess — so "listing" here means the page really carries dated event rows.

**26 boroughs, but that number needs a caveat, and the caveat is half of them.** For **12 of
the 26**, the only dated rows found were on the **borough homepage** — a featured-events
teaser of 2 to 8 items, not a listing. Only **14 boroughs publish a listing at a dedicated
URL.** Both figures are in `packages/sources/london-council-listings.yaml`, flagged per
borough with `homepage_only`.

Measured volume, distinct event links, one page each, no pagination followed — so a floor:

| | Distinct links |
|---|---|
| **Sutton** (`/events`) | **486** |
| Royal Greenwich | 31 |
| Lambeth | 20 |
| Haringey | 19 |
| Kingston | 18 |
| Barking and Dagenham | 15 |
| Kensington and Chelsea | 13 |
| Merton | 12 |
| every other borough | 1–11 |
| **Total across all 28** | **745** |

**Sutton alone is two thirds of everything found**, and it is council *and* library events in
one paginated listing (Talk Club, Teen Tech Club, Bumps & Babies, library anniversaries) —
precisely the D3 category. Rows over-count events roughly 1.5× on that site: a title anchor
and an age-range anchor point at the same event id, which is why volume is reported as
distinct links rather than rows.

## Nothing found — 7

Reachable, robots-allowed, and no dated rows at the homepage, at `/events`, `/whats-on` or
`/things-to-do`, nor one hop on from those.

- **Boroughs: Croydon, Hounslow, Islington.** Croydon 404s all three conventional paths.
  Hounslow and Islington serve `/events` as a *hub* — nav links to sub-topics, no dates.
  Islington's real event search lives at `/results.page?searchtype=event&...`, which 404s for
  us. Read this as **"not found at depth 2"**, not "does not exist".
- **Leisure operators: Everyone Active, Places Leisure, Fusion Lifestyle** — all three 404 on
  every conventional path. They sell class bookings through JS booking widgets; none exposes
  a listing. **Better/GLL's OpenActive feed remains the only open leisure source**, and no
  second leisure operator publishes anything comparable.
- **Libraries Connected** is a sector membership body — webinars, not public events.

Camden's library service runs on **Spydus** (`camden.spydus.co.uk`), which serves an empty
body server-side — JS-only, and out of reach without a browser.

## Recommendations

**Worth wiring up, in order:**

1. **Sutton (`/events`), 486 links.** More community events than the other 25 boroughs
   combined, already structured, robots-allowed. One source, one page shape, immediate
   volume against D16's ≥150-community threshold.
2. **The 13 other dedicated-URL borough listings** (Greenwich, Lambeth, Haringey, Kingston,
   Barking and Dagenham, RBKC, Merton, Havering, Bromley, Tower Hamlets, City of London,
   Southwark, Bexley). ~180 links between them, all the same D23 listing shape, so they cost
   one adapter rather than thirteen.
3. **Email Civica about `*.events.mylibrary.digital`** (D2). Cheapest possible route to a
   multi-borough library-events source, and it needs no code until they answer.

**Not worth the effort:**

- **The 12 homepage-teaser boroughs.** 2–8 featured items each, refreshed on the council's
  editorial whim, duplicating what a proper listing would carry if we asked for one. Ask
  before crawling.
- **All three non-GLL leisure operators.** Nothing machine-readable, and their content is
  sport sessions that Better already covers in kind.
- **Visit London.** Commercial, blocks us, and outside the category.
- **Any attempt to work around the five bot-blocks.** They are emails.

**Verified but not seeded:** the GLA (`london.gov.uk/events`, 3 rows) and The Royal Parks
(`/whats-on`, 9 links) both publish real listings and are both robots-allowed. They are not
in `packages/sources/` because 12 events between two unrelated publishers with different
licences do not justify two source rows before an adapter exists to read them.

## Caveat on the method

"Nothing found" means nothing found by this procedure — homepage, three conventional paths,
and one conditional hop onward, capped at a handful of requests per target. It is deliberately
shallow because these are public sector servers we intend to talk to. A deeper crawl would
find more; it would not find iCal or JSON-LD, because those were searched for across all 241
pages and the count is zero either way.

## Incidental finding — tier 0 abstains on exactly the URLs councils publish at

`extract.jsonld.extract` runs `guards.listing_guard`, which abstains on **any URL matching a
listing pattern**. `/events` and `/whats-on` match. So tier 0 as written cannot harvest a
council's events page even when the markup is there: in the test fixture it returns zero
candidates from a page carrying one valid `Event` node, purely because of the URL.

It did not distort this survey — `eval.survey.formats.event_markup_count` reads the markup
directly for that reason, and the measured markup count is zero regardless. But it will bite
the moment a source does publish `Event` markup on a listing URL, which is the normal place
to publish it. Flagged, not fixed: `extract/guards.py` is owned elsewhere right now.
