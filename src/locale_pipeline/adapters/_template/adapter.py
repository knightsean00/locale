"""The <name> adapter: a sitemap crawl of one city's event pages.

TODO: say what the source publishes (robots.txt, sitemap shape, where the city is
in the URL, what the page markup carries) and what it does not.
"""

from __future__ import annotations

import re

from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
# from locale_pipeline.adapters.registry import register  # TODO: enable with the decorator below

SOURCE_CONFIG = "packages/sources/_template.yaml.example"  # TODO: packages/sources/<slug>.yaml

# TODO: the source's own event id as it appears in the event URL.
_EVENT_ID_RE = re.compile(r"/event/(\d+)")


# TODO: enable `@register` when this becomes a real adapter.
# @register
class TemplateAdapter(CrawlAdapter):
    slug = "template"  # TODO: the slug in the source YAML
    # listing_pages = True  # TODO: set when a fetched page lists many events

    def canonical_event_id(self, event_url: str) -> str:
        match = _EVENT_ID_RE.search(event_url)
        return match.group(1) if match else event_url

    # TODO: override adapt_event / adapt_page / canonical_page_url only for a real gap
    # in the page's markup (strip personal data, repair times).


if __name__ == "__main__":
    raise SystemExit(main(TemplateAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
