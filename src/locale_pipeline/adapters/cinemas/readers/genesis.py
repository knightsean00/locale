"""Genesis Cinema (Admit One): a server-rendered What's On page with a panel per
day (`panel_YYYYMMDD`), a block per film and a button per showing. The film
page is `event/<id>` relative to the listing URL."""

from __future__ import annotations

import re
from datetime import date
from urllib.parse import urljoin

from locale_pipeline.adapters.cinemas.models import Cinema, CinemaRead, Fetch, FilmListing, Showing
from locale_pipeline.adapters.cinemas.readers.common import (
    clean_text, combine, parse_clock, parse_html, read_single_page, xp, xp_text, xp_values,
)

_PANEL_RE = re.compile(r"panel_(\d{4})(\d{2})(\d{2})$")
_EVENT_RE = re.compile(r"event/(\d+)")


def parse_genesis(html_text: str, base_url: str) -> list[FilmListing]:
    doc = parse_html(html_text)
    if doc is None:
        return []
    by_film: dict[str, FilmListing] = {}
    for panel in xp(doc, '//div[starts-with(@id,"panel_")]'):
        match = _PANEL_RE.match(panel.get("id") or "")
        if not match:
            continue
        day = date(int(match[1]), int(match[2]), int(match[3]))
        for card in xp(panel, './/div[contains(@class,"grid-container-border")]'):
            link = xp(card, './/h2/a[@href]')
            if not link:
                continue
            found = _EVENT_RE.search(link[0].get("href") or "")
            title = clean_text(link[0].text_content())
            if not found or not 3 <= len(title) <= 200:
                continue
            showings = []
            for button in xp(card, './/a[contains(@class,"perfButton")]'):
                clock = parse_clock(clean_text(xp_text(button, "string(.//span[last()])")))
                if clock:
                    showings.append(Showing(combine(day, clock)))
            if not showings:
                continue
            film_id = found[1]
            known = by_film.get(film_id)
            url = urljoin(base_url, f"event/{film_id}")
            image = xp_values(card, './/img[contains(@src,"customFilmImages")]/@src')
            by_film[film_id] = FilmListing(
                film_id=film_id, title=title, page_url=url,
                showings=(known.showings if known else []) + showings,
                description=clean_text(xp_text(card, 'string(.//p[contains(@class,"py-3")])')).removesuffix("More Info").strip() or None,
                image_url=urljoin(base_url, image[0]) if image else None,
                node={"film_id": film_id, "title": title, "url": url},
            )
    return list(by_film.values())


def read_genesis(fetch: Fetch, cinema: Cinema, today: date) -> CinemaRead:
    return read_single_page(fetch, cinema, lambda text: parse_genesis(text, cinema.url))
