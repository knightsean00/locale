"""Savoy Systems sites (Rio, Phoenix, Lexi): the home page embeds the whole
programme as `var Events = {...}`, server-rendered, so one GET covers every
film and showing. Only whitelisted fields are kept; cast, crew and synopsis
credits are never copied."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from datetime import time as dtime
from typing import Any

from locale_pipeline.adapters.cinemas.models import Cinema, CinemaRead, Fetch, FilmListing, Showing
from locale_pipeline.adapters.cinemas.readers.common import clean_text, read_single_page

_MARKER = "var Events = "
# Programme the cinema files under a type that is not a film.
_NON_FILM_TYPE = re.compile(r"opera|theatre|ballet|dance|art live|music|comedy|talk|concert", re.I)


def _events_json(html_text: str) -> list[dict[str, Any]]:
    start = html_text.find(_MARKER)
    if start < 0:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(html_text[start + len(_MARKER):].lstrip())
    except ValueError:
        return []
    events = data.get("Events") if isinstance(data, dict) else None
    return [e for e in events if isinstance(e, dict)] if isinstance(events, list) else []


def _showing(perf: dict[str, Any]) -> Showing | None:
    try:
        day = date.fromisoformat(str(perf["StartDate"]))
        raw = str(perf["StartTime"]).zfill(4)
        clock = dtime(int(raw[:2]), int(raw[2:]))
    except (KeyError, ValueError):
        return None
    room = clean_text(perf.get("AuditoriumName")) or None
    return Showing(datetime.combine(day, clock), sold_out=perf.get("IsSoldOut") == "Y", room=room)


def parse_savoy(html_text: str) -> list[FilmListing]:
    films: list[FilmListing] = []
    for event in _events_json(html_text):
        title = clean_text(event.get("Title"))
        url = event.get("URL")
        showings = [s for p in event.get("Performances") or [] if (s := _showing(p))]
        if not (event.get("ID") and url and showings and 3 <= len(title) <= 200):
            continue
        kind = clean_text(event.get("TypeDescription"))
        films.append(FilmListing(
            film_id=str(event["ID"]), title=title, page_url=str(url), showings=showings,
            description=clean_text(event.get("Synopsis")) or None,
            image_url=event.get("ImageURL") or None,
            is_film=not _NON_FILM_TYPE.search(kind),
            node={"ID": event["ID"], "Title": title, "TypeDescription": kind, "URL": url},
        ))
    return films


def read_savoy(fetch: Fetch, cinema: Cinema, today: date) -> CinemaRead:
    return read_single_page(fetch, cinema, parse_savoy)
