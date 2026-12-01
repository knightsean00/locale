"""Shared machinery for HTML-crawl sources: the first family of adapters that
fetches a website rather than consuming something structured.

Other sources arrive pre-structured: an API response, an
RPDE change log, an `.ics` file, a curated PDF. A crawl source arrives as a
set of URLs, and the two halves of that are genuinely separate problems:

  - Discovery: which URLs are worth fetching, and are they in the
    target city? Sitemaps and browse pages answer this, and both are
    published for us (both sources name theirs in `robots.txt`). No
    traversal, no frontier: a sitemap hands you the URL set outright.
  - Extraction: tier 0 only (`extract.jsonld`). Both launch sources
    publish full schema.org `Event` markup, so there is no model call and no
    cost on this path at all. A page whose markup is missing or unparseable
    is COUNTED (`HarvestStats.pages_without_events`), never escalated to a
    model here: "how often is tier 0 enough" is a per-source measurement,
    and escalating would destroy it.

`adapter.CrawlAdapter` is the shape the next three or four crawl sources
copy: subclass it, implement `page_urls()`, and everything else (robots,
rate limiting, caching, the `fetched_page`/`source_event` write path, the
run report) is inherited, so a source stays small.

Politeness is inherited, not re-implemented. `robots.txt` goes through
`ical.discover.robots_for_host`/`robots_allows` (whose docstring says exactly
why there must not be a second one), rate limiting and disk caching through
the shared `adapters.http.HttpClient` at the source YAML's own
`rate_limit_per_sec`. Every run is bounded by `--max-pages`, because a first
run that fetches a publisher's whole catalogue to prove an adapter works has
already been rude.
"""
