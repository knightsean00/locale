"""Which business accounts to read: the booking widgets the discovery probe
stored for a city's candidate sites.

A site qualifies when it was probed with robots.txt allowing it, and has not
been parked or sent to a human (`probed` or `approved`). It does not need to be
approved: a business that embeds its own booking widget is saying it sells
places, and the dedup at project time still tells a primary-only listing from
one a larger source already carries. The platform's own pages are fetched
under the platform's robots.txt.
"""

from __future__ import annotations

from typing import Any, Mapping

import psycopg

from locale_pipeline.adapters.booking.platforms.base import Platform, Site

_SITES_SQL = """
SELECT id, domain, COALESCE(name, domain), signals -> 'widget_urls',
       ST_Y(geog::geometry), ST_X(geog::geometry)
FROM candidate_site
WHERE city_id = %s AND status IN ('probed', 'approved') AND robots_allowed
  AND jsonb_typeof(signals -> 'widget_urls') = 'object'
ORDER BY id
"""


def accounts_in(widget_urls: Mapping[str, Any], platforms: Mapping[str, Platform]) -> dict[str, set[str]]:
    """platform key -> account ids named by the site's widget URLs."""
    found: dict[str, set[str]] = {}
    for key, platform in platforms.items():
        urls = widget_urls.get(key)
        if not isinstance(urls, list):
            continue
        for url in urls:
            account = platform.account_id(url) if isinstance(url, str) else None
            if account:
                found.setdefault(key, set()).add(account)
    return found


def load_accounts(
    conn: psycopg.Connection, city_id: int, platforms: Mapping[str, Platform],
) -> dict[tuple[str, str], Site]:
    """(platform key, account id) -> the first site that embeds it."""
    with conn.cursor() as cur:
        cur.execute(_SITES_SQL, (city_id,))
        rows = cur.fetchall()
    accounts: dict[tuple[str, str], Site] = {}
    for site_id, domain, name, widget_urls, lat, lon in rows:
        site = Site(site_id, domain, name, (lat, lon) if lat is not None and lon is not None else None)
        for key, ids in accounts_in(widget_urls, platforms).items():
            for account in sorted(ids):
                accounts.setdefault((key, account), site)
    return accounts
