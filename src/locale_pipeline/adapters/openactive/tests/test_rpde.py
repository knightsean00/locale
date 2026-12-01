"""Pure-logic tests for the generic RPDE pager: no network, no DB.

Covers the behaviours the adapter's correctness depends on (see the module
docstring in rpde.py for why each exists):
  - `next == url` and an empty `items` are both "caught up" signals
  - pagination follows `next` and stops at either signal, or at --max-pages
  - `state: deleted` items arrive with no `data`, and that's read as-is,
    never defaulted to `{}`
"""

from __future__ import annotations

import json

from locale_pipeline.adapters.openactive.rpde import (
    is_caught_up,
    paginate,
    parse_rpde_page,
)


def _page(url: str, next_url: str, items: list[dict]) -> dict:
    return {"next": next_url, "items": items, "license": "https://creativecommons.org/licenses/by/4.0/"}


def _item(id_: str, *, state: str = "updated", kind: str = "SessionSeries", data: dict | None = None) -> dict:
    item = {"state": state, "kind": kind, "id": id_, "modified": 1}
    if state != "deleted":
        item["data"] = data if data is not None else {"@id": id_}
    return item


# --- parsing -----------------------------------------------------------

def test_parse_rpde_page_reads_items_and_next():
    page = parse_rpde_page("https://x/feed", _page("https://x/feed", "https://x/feed?after=1", [_item("a")]))

    assert page.url == "https://x/feed"
    assert page.next_url == "https://x/feed?after=1"
    assert len(page.items) == 1
    assert page.items[0].id == "a"
    assert page.items[0].data == {"@id": "a"}


def test_parse_rpde_page_deleted_item_has_no_data():
    page = parse_rpde_page("https://x/feed", _page("https://x/feed", "https://x/feed", [_item("a", state="deleted")]))

    item = page.items[0]
    assert item.state == "deleted"
    assert item.data is None  # the absence itself IS the withdrawal signal


def test_parse_rpde_page_defaults_next_to_url_when_absent():
    payload = {"items": [], "license": "..."}
    page = parse_rpde_page("https://x/feed", payload)
    assert page.next_url == "https://x/feed"


# --- caught-up signal ----------------------------------------------------

def test_is_caught_up_when_next_echoes_url():
    page = parse_rpde_page("https://x/feed", _page("https://x/feed", "https://x/feed", [_item("a")]))
    assert is_caught_up(page)


def test_is_caught_up_when_items_empty():
    page = parse_rpde_page("https://x/feed", _page("https://x/feed", "https://x/feed?after=2", []))
    assert is_caught_up(page)


def test_not_caught_up_with_items_and_advancing_next():
    page = parse_rpde_page("https://x/feed", _page("https://x/feed", "https://x/feed?after=2", [_item("a")]))
    assert not is_caught_up(page)


# --- pagination ------------------------------------------------------------

def test_paginate_follows_next_until_caught_up():
    pages = {
        "https://x/feed": _page("https://x/feed", "https://x/feed?after=1", [_item("a")]),
        "https://x/feed?after=1": _page("https://x/feed?after=1", "https://x/feed?after=2", [_item("b")]),
        "https://x/feed?after=2": _page("https://x/feed?after=2", "https://x/feed?after=2", [_item("c")]),
    }

    def fetch(url: str) -> bytes:
        return json.dumps(pages[url]).encode()

    results = list(paginate(fetch, "https://x/feed"))

    assert [p.url for p, _ in results] == list(pages.keys())
    assert is_caught_up(results[-1][0])


def test_paginate_stops_at_max_pages_even_when_more_available():
    pages = {
        "https://x/feed": _page("https://x/feed", "https://x/feed?after=1", [_item("a")]),
        "https://x/feed?after=1": _page("https://x/feed?after=1", "https://x/feed?after=2", [_item("b")]),
    }

    def fetch(url: str) -> bytes:
        return json.dumps(pages[url]).encode()

    results = list(paginate(fetch, "https://x/feed", max_pages=1))

    assert len(results) == 1
    assert results[0][0].url == "https://x/feed"


def test_paginate_stops_on_empty_items_page():
    pages = {"https://x/feed": _page("https://x/feed", "https://x/feed?after=1", [])}

    def fetch(url: str) -> bytes:
        return json.dumps(pages[url]).encode()

    results = list(paginate(fetch, "https://x/feed"))

    assert len(results) == 1  # never fetches "after=1"; the empty page already means caught up
