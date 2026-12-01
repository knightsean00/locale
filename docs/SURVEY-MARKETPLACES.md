# Marketplace-source survey — London, 2026-10-06

Whether four class and event marketplaces are usable as Locale sources, to widen "things to do" (pottery, ring making, cooking classes) beyond Ticketmaster, Better, Dice, Meetup and PDF timetables. Read-only: nothing was ingested or written to the database, and no code or `packages/` file was changed.

Candidates: **Obby** (obby.co.uk), **ClassBento** (classbento.co.uk), **Eventbrite** (eventbrite.co.uk), **DesignMyNight** (designmynight.com).

Method: `robots.txt` fetched first on every host, then terms of use, sitemaps, and 5 to 8 sample detail pages per site, parsed for JSON-LD. User-Agent `LocaleEventMap/0.1 (non-profit research; contact via repo)`, at least 2.2 s between requests per host, no login, no forms, no paid tools, no disallowed path fetched. Raw responses were kept in the session scratchpad only. Every number below is from those fetches unless marked **unverified**.

Request counts (including robots.txt, terms, sitemaps): **Obby 13** (11 on `obby.co.uk`, 2 on `www.obby.co.uk`), **ClassBento 13**, **Eventbrite 17**, **DesignMyNight 17** (16 on `www`, 1 on the apex for robots.txt). Sitemap shards are large (ClassBento 1.8 to 5.7 MB each, DesignMyNight about 11.5 MB each), which is why they are counted as single requests but cost real bandwidth.

---

## Summary

| Source | tos_status | robots verdict | Discovery | Est. London listings | JSON-LD | Concrete dates? | Recommended tier / shape | Effort |
|---|---|---|---|---|---|---|---|---|
| **ClassBento** | **prohibited** without written consent (`ask`) | Allows everything (`User-agent: *` with no Disallow) | Sitemap index, 7 `sitemap-classes-N.xml` shards, city in the slug | 1,170 floor (2 of 7 shards counted, 18% and 37% London); **unverified** total, plausibly 3k to 6k | `EducationEvent` on 5 of 5 class pages: one product node plus one node per upcoming session | **Yes**: dated sessions, 0 to 20 per page, with price | Tier 1, extends the sitemap crawl adapter; one event per session node | M |
| **DesignMyNight** | **grey** (no scraping clause; commercial use needs a licence) | Allows `/london/*`, `/sitemap*`; disallows `/book/`, `/api/`, `*search?` and other cities' `/whats-on` | Sitemap index, 6 shards of about 40k URLs, city in the path, per-URL `lastmod` | 101,218 London event-shaped URLs, but only **2,477** modified since 2026-09 and **55** class pages modified in 2026; live inventory **unverified** | `Event` on 7 of 7 pages | **Mixed**: one `startDate` per page, often years old (2014 to 2017 pages are still served) or a rolling next date | Tier 1 with a recency filter on `lastmod`; weak for classes | M |
| **Eventbrite** | **prohibited** (ToS 13.1, re-read today) | Allows `/e/`, `/d/`, `/o/`; disallows `/directory/`, `/api/v3/destination/events/` and tracking parameters | `/d/united-kingdom--london/<category>/` listings (JSON-LD `ItemList`); sitemap has 82,103 event URLs, no geography | **Unverified**: listings cap at 49 pages of 20 | `EducationEvent` or `SocialEvent` on 6 of 6 | **Yes**, but series span a date range, not one session | Do not build without permission | M |
| **Obby** | **prohibited** (screen-scraping clause) | No robots.txt (404): nothing restricted | Sitemap lists **6 URLs** only; classes reachable from `/classes` and category pages | **Unverified**; Obby states it "has been acquired by ClassBento" | `EducationEvent` on 3 of 5 class pages; the other 2 now serve ClassBento category pages | **No**: `startDate` is the render time, not a session | Skip; fold into the ClassBento conversation | n/a |

`tos_status` follows `packages/sources/*.yaml`: `open` (licence or explicit permission), `grey` (unclear, nobody asked), `ask` (permission required, route to it known), `prohibited` (written ban). ClassBento, Obby and Eventbrite carry an explicit written ban, so they are `prohibited`; for the first two the ban names a consent route, so the action is an email, not a crawl. No `Content-Signal` or `ai-train` lines exist in any of the four robots.txt files.

---

## ClassBento

### robots.txt

`https://classbento.co.uk/robots.txt` (200, 247 bytes). Named groups only for scrapers we are not (`MJ12bot` Crawl-Delay 10, `SeekportBot` 2, `AwarioRssBot` and `AwarioSmartBot` 10, `Pinterestbot` 1). The group that applies to us:

```
User-agent: *

Sitemap: https://classbento.co.uk/sitemap.xml
```

An empty `*` group disallows nothing, so every path is permitted. No content-signal line, no per-agent AI rule.

### Terms of use

`/terms-and-conditions` (200). Clause 5.1:

> "(d) conduct any systematic or automated data collection activities (including without limitation scraping, data mining, data extraction and data harvesting) on or in relation to our website without our express written consent; (e) access or otherwise interact with the Platform using any robot, spider or other automated means, except for the purpose of search engine indexing"

Clause 4.5 also forbids republishing material from the platform on another site and exploiting it for a commercial purpose. **tos_status: prohibited, absent written consent.** The consent route is explicit, which makes this an `ask` email, not a dead end.

### Discovery

`/sitemap.xml` is an index of 13 shards: `sitemap-classes-1` to `-7`, `-teachers-1` and `-2`, `-venues-1`, `-articles-1`, `-pages-1`, all `lastmod` 2026-10-05 (index-level only, no per-URL dates). Class URLs are flat slugs, `https://classbento.co.uk/<slug>`, and the city is usually the last word of the slug.

| Shard | URLs | London in slug |
|---|---|---|
| `classes-1` | 2,500 | 445 (18%) |
| `classes-7` | 1,977 | 725 (37%) |
| `venues-1` | 269 | 6 |
| `teachers-1` | 2,500 | not counted |

Shards `classes-2` to `-6` were **not fetched**. If they are full at 2,500 each, the sitemap holds about 16,977 class pages in total; London is **at least 1,170** on the two shards counted. Not every London class has `london` in its slug (a minority use a neighbourhood), so the slug filter would undercount slightly. A London total is **unverified**.

### Structured data

Five class pages fetched (a sixth `obby.co.uk` URL canonicalised to ClassBento, see Obby). All server-rendered, 200 to a plain client, 530 to 660 KB, no JavaScript needed.

| Page | Event nodes | First session | Price | Location |
|---|---|---|---|---|
| `bubble-tea-making-class-london` | 21 (1 product + 20 sessions) | 2026-10-10T10:00+01:00 to 11:30 | 82 to 92 GBP | Archway, geo 51.5607, -0.1373 |
| `pottery-experience-class-london` | 16 (1 + 15) | 2026-10-20T16:00+01:00 | 75 GBP | Earlsfield, geo present |
| `indian-cooking-masterclass-london` | 21 (1 + 20) | 2026-10-13T10:30+01:00 | 89 GBP | Hounslow, geo present |
| `creative-life-drawing-art-class-london` | 1 | 2026-10-07T15:00+01:00 | 25 GBP | Shoreditch, geo present |
| `sip-wick-and-pause-a-mindful-candle-making-experience-london` | 1 | 2026-10-07T15:00+01:00 | 40 GBP | Clerkenwell, geo present |

Fields on a session node: `name`, `description`, `image`, `startDate`, `endDate`, `eventStatus` (`EventScheduled`), `eventAttendanceMode` (offline), `location` (`Place` with `name`, `address` as a string, `geo`), `organizer`, `offers` (`price`, `priceCurrency`, `availability`, `validFrom`). The product node adds `sku`, `mpn`, `duration` (`PT1H30M`), `brand`, `aggregateRating`.

Points to handle in an adapter:

- **Concrete session dates**, with timezone offsets (some `+00:00` for winter dates, which are correct UTC offsets, not a bug).
- The product node's `startDate` and `endDate` (for example 2026-10-09 to 2027-10-24) are a booking window, not an event; they must not become an event. Only the per-session nodes are events.
- **Location precision is a neighbourhood, not a venue**: `"address": "Archway, London"` and a geo point for that area. The exact studio address is not in the page. Events would geocode to a neighbourhood centroid, so `geo_precision` must be low and the venue-based dedup signal will not fire.
- No `eventSchedule`. No `offers` price per ticket type, only a session price.

### Organiser link-out

The JSON-LD `organizer` is always **ClassBento itself** (`https://classbento.co.uk`), not the host. The host is named in the page HTML as an internal link (`/qian-ceramics`, `/cooking-with-monisha`, `/art-hood`, `/seka-candles`), a teacher or venue profile on ClassBento. On the one profile fetched (`/simon-and-hannas-foodie-kitchen`) there was **no external website link** in the static HTML (only a Google Maps link). Terms 4.6 refer to external "Teacher's Instagram" links, so some profiles may carry one; not verified beyond the one profile. For Task B, ClassBento names the host but does not reliably yield the host's own domain.

---

## DesignMyNight

### robots.txt

`https://designmynight.com/robots.txt` (200, 1,033 bytes). The group that applies to us (`User-agent: *`):

```
Disallow: /users/  /wishlist  /checkout  /ticket-partners  /book/  /emails/  /dmn-admin/
Disallow: /pf/  /images/  /api/  /collins/  /*search?
Disallow: /belfast/whats-on  /bournemouth/whats-on  /brisbane/whats-on  /cambridge/whats-on
          /canberra/whats-on  /dublin/whats-on  /essex/whats-on  /leicester/whats-on
          /oxford/whats-on  /perth/whats-on  /reading/whats-on  /york/whats-on
Sitemap: https://www.designmynight.com/sitemap.xml
```

London, Manchester, Birmingham and the other large cities are not listed. Everything we fetched (`/london/whats-on`, `/london/whats-on/...`, `/london/bars/...`, `/terms-and-conditions`, the sitemaps) is permitted. Other groups are crawl delays for SEO tools (Semrush 5 s, Pinterest 5 s); none names us. No content-signal or AI rule.

### Terms of use

`/terms-and-conditions` (200, no automated-access or scraping clause found by text search for scrap, crawl, robot, spider, harvest, extract). The relevant clauses:

> "9.3 The User must not use any part of the materials on the Website for commercial purposes without obtaining a licence to do so from DesignMyNight."

> "9.1 ... all Intellectual Property Rights in the design, text, graphics ... and the selection or arrangement thereof are owned by DesignMyNight or ... other third parties."

Locale is non-commercial, so 9.3 arguably does not bite, but the "selection or arrangement" claim and the licence requirement make this unclear. **tos_status: grey**, as PLAN 5.1 already has it, and nobody has been asked. DesignMyNight is a commercial aggregator; PLAN 5.4 says to ask anyway.

### Discovery

`/sitemap.xml` is an index of 6 shards, `sitemap-1.xml` to `sitemap-6.xml`, all fetched. They hold **211,151 URLs**, each with its own `lastmod`; the shards are ordered by `lastmod`, oldest first.

| Measure | Count |
|---|---|
| URLs with `/london/` | 112,369 |
| London URLs shaped like an event page (`/london/whats-on/<category>/<slug>` or `/london/<bars\|pubs\|clubs\|restaurants\|event-space>/<area>/<venue>/<slug>`) | 101,218 |
| of those, `lastmod` in 2026 | 11,765 |
| of those, `lastmod` since 2026-09-01 | 2,477 |
| London class pages (`/london/whats-on/classes/...`) with `lastmod` in 2026 | 55 |

The sitemap is full of long-expired events: shard 1 London event pages are dated 2013 to 2017, shard 3 mostly 2021 to 2023. The city is in the path, so geo-filtering is free, and `lastmod` is the free recency filter. The shape heuristic is mine and will include some venue sub-pages, so 101,218 is an upper bound. Live London inventory is **unverified**; the `lastmod` counts suggest low thousands, mostly nightlife (clubbing, food and drink, live music, comedy). The static `/london/whats-on` page links only about ten live event pages, so listing pages are not a usable discovery route.

### Structured data

Seven pages fetched, all 200, server-rendered, 100 KB to 1.4 MB: four old class and workshop pages from the sitemap and three live pages from `/london/whats-on`. All seven carry a single `Event` node (plus `BreadcrumbList`, `Organization`).

- Fields: `name`, `description`, `image`, `startDate`, `endDate`, `eventStatus`, `eventAttendanceMode`, `location` (`Place` with `name`, `PostalAddress` with street and postcode, and `geo`), `organizer` (name and `url`), `performer`, `url`. `offers` appears on 2 of the 3 live pages and on none of the 4 old ones. `aggregateRating` and `review` on some. No `eventSchedule`.
- **Dates are unreliable.** The four archive pages were 2014 to 2017 events (for example `/london/whats-on/classes/paint-banksys-maid`, 2015-10-08) and are still served with 200 and `EventScheduled`. The live pages show one date per page: Alcotraz 2026-10-06T23:00, Frameless 2026-10-01T22:00 (already in the past on the survey date), Silent Disco Boat 2026-10-31 with `geo` 0,0 and "Various Locations". A date-in-the-past guard and the `lastmod` filter are mandatory.
- Class-type events are rare: 284 `/london/whats-on/classes/` pages in shard 1 alone, but 55 modified in 2026 across all shards.

### Organiser link-out

**Yes.** Every `Event` has an `organizer` with the host's name and its own URL: `popuppainting.com`, `londonpaellaschool.co.uk`, `imakeknots.com`, `wonderlandceramics.com`, `frameless.com`, `silentsoundsparty.co.uk`. One URL is a tracked referral link (`alcotraz.co.uk/locations/london/?utm_source=designmynight...`) and would need its tracking parameters stripped. This is the best link-out of the four for Task B.

---

## Eventbrite

### robots.txt

`https://www.eventbrite.co.uk/robots.txt` (200, 7,563 bytes). The `*` group:

```
Disallow: /esi_cache/  /atom/  /tickets-external?*  /rss/  /events/rss/  /events/atom/  /upload/
Disallow: *&calendar*  *?calendar*  *&x*  *?x*  *?orderid*  *&i*  *?i*  *&client_token*  *&ebtv*  *&id*  *&spellcheck*
Allow: /directory/sitemap/
Disallow: /directory/
Disallow: /checkout-external*  /api/v3/promoted/events  /api/v3/destination/events/ (and other /api/v3/ log and feedback paths)
Disallow: /logout/*  /login/*  /signin/*  /land-browse-bff  /valkyrie-playground/*
Sitemap: https://www.eventbrite.co.uk/sitemap_xml/sitemap_index.xml
```

Event detail pages (`/e/`), listings (`/d/`) and organiser pages (`/o/`) are not disallowed, but any URL with the listed query parameters (`?x`, `?i`, `&id` and so on) is. `Python-urllib`, `Wget` and about 100 other tool UAs are fully disallowed, so a default Python client would be refused by robots; our own UA is not named. Crawl-delay is set only for Facebot, Slurp, CCBot and AhrefsBot. No content-signal or AI rule.

### Terms of use

`/help/en-gb/articles/251210/eventbrite-terms-of-service/` (200), re-read today, section 13:

> "13.1 ... You have no right to use, and you agree not to use, any Site Content for your own commercial purposes. You have no right to, and you agree not to, scrape, crawl, or employ any automated means to extract data from the Sites."

**tos_status: prohibited.** Matches PLAN 9 and 5.1. There is no consent route in the clause. Eventbrite also offers an API under separate terms (`/help/en-gb/articles/833731/eventbrite-api-terms-of-use/`, linked from the legal page, not read here); whether it permits public event search for a non-profit is **unverified**.

### Discovery

- Sitemap index: 24 shards. The event shards `event_pages00` (50,000 URLs) and `event_pages01` (32,103) hold **82,103 event URLs**, each shard with a single distinct `lastmod`, and the URLs (`/e/<slug>-tickets-<id>`) carry no city. PLAN 5.2 measured 85,739 earlier; the count moves daily. Finding London from the sitemap would mean fetching pages.
- Listings: `/d/united-kingdom--london/pottery/` and `/d/united-kingdom--london/classes/` return 200 with 20 events per page in a JSON-LD `ItemList` and 20 `/e/` links. Both report `"object_count":10000,"page_count":49,"page_size":20`, so the listing is capped near 980 reachable events per category page; a London total is **unverified**. PLAN 5.1 has 3 to 5k.

### Structured data

Six London pottery and craft event pages fetched, all 200, server-rendered, 180 to 200 KB. All six carry one `Event`-family node (`EducationEvent` ×5, `SocialEvent` ×1) plus `WebPage` and `BreadcrumbList`.

- Fields: `name`, `description`, `image`, `inLanguage`, `startDate`, `endDate`, `eventStatus`, `eventAttendanceMode`, `url`, `location` (`Place` with `name` and `PostalAddress`, **no `geo`**), `organizer` (`Organization` with name and an Eventbrite `/o/` URL), `offers` as `AggregateOffer` with `lowPrice`, `highPrice`, `availability`. No `eventSchedule`.
- **Dates are often a range spanning many sessions**, not one occurrence: a "BYOB pottery class" runs 2026-10-02 to 2026-10-23; two others run from 2025-02-22 to 2026-12-07 and 2023-08-18 to 2026-12-20. Only some pages are a single session. A multi-session page needs the on-page session list or a model, which JSON-LD alone does not provide.
- Timezones are mixed (`+01:00` and `Z`), and one event is virtual.

### Organiser link-out

The `organizer.url` points to an Eventbrite organiser page (`/o/<name>-<id>`), not the business. One organiser page fetched (`/o/the-paxton-centre-12615056555`) showed a Facebook page and an X account and no website link. Eventbrite organiser descriptions are in the JSON-LD. Link-out to a business domain is **partial and unverified** beyond that one page.

---

## Obby

### robots.txt

`https://obby.co.uk/robots.txt` and `https://www.obby.co.uk/robots.txt` both return **404** (an HTML page). Under RFC 9309 a missing robots.txt means no restrictions, so no path is excluded by robots. Robots does not grant permission here; the terms do forbid it (below).

### Terms of use

`/terms` (200, headed "last updated May 2018"). Intellectual property section:

> "You must not ... use, or cause others to use, any automated system or software to extract content or data from this Website ("screen scraping"), except in cases where you or any applicable third party has entered into a written licence agreement directly with us that expressly permits such activity"

and:

> "You may only view, print out, use, quote from and cite the Website and the Materials for your own personal, non-commercial use"

The site names `partners@obby.co.uk` for linking and partnership requests. **tos_status: prohibited, absent a written licence.**

### Status of the business

`/about-us`: "**Obby has been acquired by ClassBento.** Click to book now!" Every page header carries that banner and a link to ClassBento. Two of the five class URLs fetched (`/classes/crafts/jewellery-making/make-a-silver-ring-workshop-at-oxo-tower-wharf-1644595262`, `/classes/crafts/sewing/pattern-cutting-class-1533651876`) returned 200 but their canonical URL and JSON-LD are a **ClassBento category page** ("Jewellery Making Courses and Classes London | ClassBento"). Obby is being folded into ClassBento, so a separate Obby source would double-count and then disappear.

### Discovery

`https://www.obby.co.uk/sitemap.xml` and `https://obby.co.uk/sitemap.xml` list **6 URLs** (home, about, a group-workshops page, two "best of" pages, `/classes`), none a class. Classes are reachable only from `/classes` (20 class links in the static HTML) and category pages, a crawl rather than a sitemap read. London count **unverified**.

### Structured data

Three Obby-native class pages fetched (pinch-a-pot pottery in Stockwell, dim sum cookery, woodcut printing in Limehouse). All carry `EducationEvent` with `name`, `performer` (the host business), `organizer` (Obby), `eventStatus`, `location`, `startDate`, `endDate`, `offers` (price, currency, `validFrom`, `priceValidUntil`), `aggregateRating`, `remainingAttendeeCapacity`.

**The dates are not real sessions.** The pottery page had `startDate` "2026-10-06T04:53:37 BST" and the printing page "2026-10-06T04:54:17 BST", one hour before `endDate` and within a minute of the request, so the page generates "now" as the start. `priceValidUntil` is now plus 30 days. `location` was an empty object `{}` on the pottery page and a `Place` with address on the printing page. Real availability is in the page's embedded `__NEXT_DATA__` as a weekly schedule (`groupScheduleBriefing`: days of the week, times, duration 120 min, price in pence), which is a recurrence, not a list of dates. Product-with-recurrence, no concrete instances.

### Organiser link-out

The visible HTML has no host link, but the embedded `__NEXT_DATA__` carries a `schoolWebsite` field: `http://www.art4space.co.uk` for the pottery class and `https://bookerprinthouse.myshopify.com/` for the printing class. The same payload includes the host's staff email and phone, which must not be harvested; only the business domain would be of use. Link-out is therefore **present in embedded JSON for 2 of 2 native pages**, but reading it means scraping a site whose terms forbid it.

---

## Ranked recommendation

1. **ClassBento: ask first, then build.** Best data for the goal: server-rendered `EducationEvent` with real dated sessions, prices and geo points, a sitemap with the city in the slug, at least 1,170 London classes and probably several thousand. It is the one source here that is mostly pottery, ring making, cooking and similar. Cost: the terms prohibit automated collection without written consent, the geo is a neighbourhood, and the JSON-LD organiser is ClassBento, not the host. Send the permission email first (PLAN 5.4); build as a sitemap-crawl adapter once yes, at tier 1, with a low `geo_precision` flag and a `ticket_url` back to the class page. Permission contact from its own JSON-LD: `hi@classbento.co.uk`. A refusal ends it; it must not be crawled on the strength of robots.txt.
2. **DesignMyNight: ask, then use `lastmod`.** Grey, not prohibited, with the richest link-out (host name and own URL on every event) and exact venue address and geo. Poor for classes (55 touched in 2026), strong for nightlife, comedy and live music, which overlaps Dice and Ticketmaster and so adds mainly dedup load. The adapter is the Dice shape with a `lastmod` recency filter; the old sitemap entries must be dropped, not crawled. No contact address was found in the pages read, so the email target is **unverified**.
3. **Eventbrite: do not build without permission.** Clear written ban, no consent route in the terms, and the JSON-LD gives date ranges for multi-session classes. PLAN 5.1 and P1a currently list Eventbrite via `/d/london/`; this survey measured that robots allows it and the ToS forbids it. If Eventbrite is wanted, the realistic route is its API under its own terms (unverified) or an email; it should not be crawled on robots.txt alone.
4. **Obby: skip.** Acquired by ClassBento, a 6-URL sitemap, synthetic start dates, and a terms-forbidden scrape. Its listings will reappear on ClassBento. Fold it into the ClassBento email, and note that Obby's own terms name `partners@obby.co.uk`.

## Permission emails needed before any crawl (PLAN 5.4, "Ask before you scrape")

| Source | Email needed? | Why |
|---|---|---|
| ClassBento | **Yes, first** | Explicit prohibition with a written-consent route; highest value. Mention Obby in the same message. |
| DesignMyNight | **Yes** | Grey; commercial aggregator; PLAN says ask anyway. Contact not located. |
| Eventbrite | **Yes, or use its API** | Prohibited with no consent route in the terms; do not crawl. |
| Obby | Covered by the ClassBento email | Prohibited; now part of ClassBento. |

For all four, the `packages/sources/*.yaml` entry should be created with `tos_status` as above, `permission_asked_at: null` and `enabled: false` until an answer is recorded.

## Findings that bear on Task B (primary-source discovery)

- DesignMyNight is the only one of the four that exposes the host's own domain in plain structured data on every event.
- ClassBento and Obby name the host but the host's own domain is not reliably in the public HTML.
- Eventbrite names the host and links to an Eventbrite profile that usually shows social links, sometimes a website.
- Using any of these pages as a seed list is still scraping those pages; for ClassBento, Obby and Eventbrite that is covered by the same consent question.

## Unverified

- London totals for ClassBento (shards 2 to 6 not read), Eventbrite (listing caps at 49 pages) and Obby, and the live inventory of DesignMyNight.
- Whether the Eventbrite API terms permit public discovery use.
- Any external website link on ClassBento teacher profiles beyond the one profile checked, and on Eventbrite organiser pages beyond the one checked.
- A DesignMyNight contact address for the permission email.
- The 2018 date on the Obby terms is the page's own header; whether they have been revised since is unknown.
