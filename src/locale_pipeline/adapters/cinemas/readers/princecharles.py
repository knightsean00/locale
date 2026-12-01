"""Prince Charles Cinema: one server-rendered What's On page, a block per film
with its showings grouped under year-less date headings. The booking links
(`/booknow/`) are disallowed by robots.txt, so only the film page is used."""

from __future__ import annotations

import re
from datetime import date

from locale_pipeline.adapters.cinemas.models import Cinema, CinemaRead, Fetch, FilmListing, Showing
from locale_pipeline.adapters.cinemas.readers.common import (
    clean_text, combine, next_occurrence, parse_clock, parse_html, read_single_page, xp, xp_text, xp_values,
)

_FILM_URL_RE = re.compile(r"/film/(\d+)/")
_HEADING_RE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)")
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}


def _heading_date(text: str, today: date) -> date | None:
    match = _HEADING_RE.search(text)
    month = _MONTHS.get(match[2].lower()) if match else None
    return next_occurrence(month, int(match[1]), today) if match and month else None


def parse_prince_charles(html_text: str, today: date) -> list[FilmListing]:
    doc = parse_html(html_text)
    if doc is None:
        return []
    by_film: dict[str, FilmListing] = {}
    for block in xp(doc, '//div[contains(@class,"jacro-event")]'):
        link = xp(block, './/a[contains(@class,"liveeventtitle")]')
        if not link:
            continue
        url = link[0].get("href") or ""
        match = _FILM_URL_RE.search(url)
        title = clean_text(link[0].text_content())
        if not match or not 3 <= len(title) <= 200:
            continue
        showings: list[Showing] = []
        day: date | None = None
        for node in xp(block, './/ul[contains(@class,"performance-list-items")]/*'):
            if node.tag == "div":
                day = _heading_date(node.text_content(), today)
            elif node.tag == "li" and day is not None:
                clock = parse_clock(clean_text("".join(xp_values(node, './/span[@class="time"]/text()'))))
                if clock:
                    showings.append(Showing(combine(day, clock)))
        if not showings:
            continue
        film_id = match[1]
        known = by_film.get(film_id)
        if known:
            showings = known.showings + showings
        description = clean_text(xp_text(block, 'string(.//div[contains(@class,"jacro-formatted-text")])')) or None
        image = xp_values(block, './/div[@class="film_img"]//img/@src')
        by_film[film_id] = FilmListing(
            film_id=film_id, title=title, page_url=url, showings=showings,
            description=description, image_url=image[0] if image else None,
            node={"film_id": film_id, "title": title, "url": url},
        )
    return list(by_film.values())


def read_prince_charles(fetch: Fetch, cinema: Cinema, today: date) -> CinemaRead:
    return read_single_page(fetch, cinema, lambda text: parse_prince_charles(text, today))
