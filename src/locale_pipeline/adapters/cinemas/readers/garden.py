"""The Garden Cinema: a server-rendered programme with one block per film per
day, each holding that day's showing times. Blocks are merged by film page."""

from __future__ import annotations

import re
from datetime import date

from locale_pipeline.adapters.cinemas.models import Cinema, CinemaRead, Fetch, FilmListing, Showing
from locale_pipeline.adapters.cinemas.readers.common import (
    clean_text, combine, next_occurrence, parse_clock, parse_html, read_single_page, xp, xp_text, xp_values,
)
from locale_pipeline.adapters.cinemas.readers.princecharles import _MONTHS

_FILM_URL_RE = re.compile(r"/film/([^/?#]+)/?$")
_DAY_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3})")
_SHORT_MONTHS = {name[:3]: number for name, number in _MONTHS.items()}


def parse_garden(html_text: str, today: date) -> list[FilmListing]:
    doc = parse_html(html_text)
    if doc is None:
        return []
    by_film: dict[str, FilmListing] = {}
    for block in xp(doc, '//div[contains(@class,"films-list__by-date__film") and @data-screening]'):
        link = xp(block, ".//h1/a[@href]")
        if not link:
            continue
        url = link[0].get("href") or ""
        match = _FILM_URL_RE.search(url)
        title = clean_text(xp_text(link[0], "string(text()[1])"))
        if not match or not 3 <= len(title) <= 200:
            continue
        showings: list[Showing] = []
        for panel in xp(block, './/div[contains(@class,"screening-panel__day")]'):
            found = _DAY_RE.search(xp_text(panel, 'string(.//div[@class="screening-panel__date-title"])'))
            month = _SHORT_MONTHS.get(found[2].lower()) if found else None
            day = next_occurrence(month, int(found[1]), today) if found and month else None
            if day is None:
                continue
            for text in xp_values(panel, './/span[@class="screening-time"]/a/text()'):
                clock = parse_clock(text)
                if clock:
                    showings.append(Showing(combine(day, clock)))
        if not showings:
            continue
        film_id = match[1]
        known = by_film.get(film_id)
        image = xp_values(block, './/img[contains(@class,"thumb")]/@src')
        by_film[film_id] = FilmListing(
            film_id=film_id, title=title, page_url=url,
            showings=(known.showings if known else []) + showings,
            description=clean_text(xp_text(block, 'string(.//div[contains(@class,"synopsis")])')) or None,
            image_url=image[0] if image else None,
            node={"film_id": film_id, "title": title, "url": url},
        )
    return list(by_film.values())


def read_garden(fetch: Fetch, cinema: Cinema, today: date) -> CinemaRead:
    return read_single_page(fetch, cinema, lambda text: parse_garden(text, today))
