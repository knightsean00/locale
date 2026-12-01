"""The Castle Cinema: the listing page carries a schema.org `ScreeningEvent`
per showing (naive local `startDate`). Showings are grouped by the film
(`workPresented.url`, which holds the programme id) so each film is one event."""

from __future__ import annotations

import json
import re
from datetime import date, datetime

from locale_pipeline.adapters.cinemas.models import Cinema, CinemaRead, Fetch, FilmListing, Showing
from locale_pipeline.adapters.cinemas.readers.common import clean_text, parse_html, read_single_page, xp_values

_PROGRAMME_RE = re.compile(r"/programme/(\d+)/")


def _screening_nodes(html_text: str) -> list[dict]:
    nodes: list[dict] = []
    doc = parse_html(html_text)
    for script in xp_values(doc, '//script[@type="application/ld+json"]/text()') if doc is not None else []:
        try:
            data = json.loads(script)
        except ValueError:
            continue
        for node in data if isinstance(data, list) else [data]:
            if isinstance(node, dict) and node.get("@type") == "ScreeningEvent":
                nodes.append(node)
    return nodes


def parse_castle(html_text: str) -> list[FilmListing]:
    by_film: dict[str, FilmListing] = {}
    for node in _screening_nodes(html_text):
        presented = node.get("workPresented")
        work: dict = presented if isinstance(presented, dict) else {}
        url = str(work.get("url") or "")
        match = _PROGRAMME_RE.search(url)
        title = clean_text(work.get("name") or node.get("name"))
        try:
            start = datetime.fromisoformat(str(node.get("startDate")))
        except ValueError:
            continue
        if not match or not 3 <= len(title) <= 200 or start.tzinfo is not None:
            continue
        film_id = match[1]
        known = by_film.get(film_id)
        by_film[film_id] = FilmListing(
            film_id=film_id, title=title, page_url=url,
            showings=(known.showings if known else []) + [Showing(start)],
            node={"film_id": film_id, "title": title, "url": url},
        )
    return list(by_film.values())


def read_castle(fetch: Fetch, cinema: Cinema, today: date) -> CinemaRead:
    return read_single_page(fetch, cinema, parse_castle)
