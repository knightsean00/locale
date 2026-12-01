"""Generic RPDE (Realtime Paged Data Exchange) pager and cursor store.

Reusable by any RPDE publisher, not OpenActive-specific; RPDE is the paging
convention the whole OpenActive ecosystem (and others) publish on top of.

Page shape: `{next, items: [{state, kind, id, modified, data}], license}`.
Ordering is by `modified`, not any date embedded in `data`; page one of a
national leisure operator's feed genuinely mixes 2023- and 2026-dated items
(seen on Better/GLL). Treat one page as one
entry in a change log, never as "the current data": correctness requires
draining the whole feed once and then polling forever from the stored
cursor, which is why `get_feed_cursor`/`save_feed_cursor` exist here rather
than being reconstructed from `fetched_page` after the fact.

`state: "deleted"` items arrive with no `data` at all, that absence IS the
withdrawal signal, not a malformed row, so `RpdeItem.data` is left `None`
rather than defaulted to `{}`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Iterator

import psycopg


@dataclass
class RpdeItem:
    state: str            # "updated" | "deleted"
    kind: str | None
    id: str | None
    modified: object
    data: dict | None     # None when state == "deleted"


@dataclass
class RpdePage:
    url: str
    next_url: str
    license: str | None
    items: list[RpdeItem]


def parse_rpde_page(url: str, payload: dict) -> RpdePage:
    """Pure: `payload` is an already-decoded RPDE JSON body."""
    items = [
        RpdeItem(
            state=raw.get("state", "updated"),
            kind=raw.get("kind"),
            id=raw.get("id"),
            modified=raw.get("modified"),
            data=raw.get("data"),
        )
        for raw in payload.get("items", [])
    ]
    return RpdePage(
        url=url,
        next_url=payload.get("next", url),
        license=payload.get("license"),
        items=items,
    )


def is_caught_up(page: RpdePage) -> bool:
    """RPDE's own "you are caught up" signal: `next` echoes the page just
    fetched, or there's simply nothing in it."""
    return not page.items or page.next_url == page.url


def paginate(
    fetch: Callable[[str], bytes], start_url: str, *, max_pages: int | None = None,
) -> Iterator[tuple[RpdePage, bytes]]:
    """Drive a feed forward from `start_url`, yielding `(page, raw_body)`.

    `fetch` is injected so this stays pure/testable; no network, no DB.
    Stops when caught up, or after `max_pages`; a development-only bound;
    full correctness needs a complete drain (see the adapter CLI's
    --max-pages help text).
    """
    url = start_url
    pages_yielded = 0
    while True:
        raw = fetch(url)
        page = parse_rpde_page(url, json.loads(raw))
        yield page, raw
        pages_yielded += 1
        if is_caught_up(page):
            return
        if max_pages is not None and pages_yielded >= max_pages:
            return
        url = page.next_url


# --- durable cursor (db/migrations/00013_feed_cursor.sql) ------------------

def get_feed_cursor(conn: psycopg.Connection, *, source_id: int, feed_url: str) -> str | None:
    """`feed_url` is the feed's stable base URL, not a paged one, see the
    migration's comment on why the cursor is keyed that way."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT next_url FROM feed_cursor WHERE source_id = %s AND feed_url = %s",
            (source_id, feed_url),
        )
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def save_feed_cursor(
    conn: psycopg.Connection, *, source_id: int, feed_url: str, next_url: str, caught_up: bool,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO feed_cursor (source_id, feed_url, next_url, is_caught_up, last_polled_at)
            VALUES (%s, %s, %s, %s, now())
            ON CONFLICT (source_id, feed_url) DO UPDATE SET
                next_url = EXCLUDED.next_url, is_caught_up = EXCLUDED.is_caught_up,
                last_polled_at = now(), updated_at = now()
            """,
            (source_id, feed_url, next_url, caught_up),
        )
    conn.commit()
