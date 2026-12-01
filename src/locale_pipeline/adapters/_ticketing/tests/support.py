"""Test setup shared by the Eventbrite, Skiddle and WeGotTickets adapter tests."""

from __future__ import annotations

import io
import urllib.error
from email.message import Message

import psycopg

from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.seed.city import CityRow


class FakeHttp:
    """Serves the given URLs; anything else (robots.txt included) is a 404."""

    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages

    def get(self, url: str, *, validators: object = None, ttl_s: int | None = None) -> HttpResponse:
        body = self.pages.get(url)
        if body is None:
            raise urllib.error.HTTPError(url, 404, "x", Message(), io.BytesIO(b""))
        return HttpResponse(url=url, status=200, body=body)


def insert_city(conn: psycopg.Connection, slug: str, name: str, *, west: float = 0.0) -> CityRow:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "(%(slug)s, %(name)s, 'ZZ', 'GBP', 'Europe/London', "
            "ST_Multi(ST_GeomFromText(%(wkt)s, 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(%(lon)s, 0.5), 4326)::geography) RETURNING id",
            {
                "slug": slug, "name": name, "lon": west + 0.5,
                "wkt": f"POLYGON(({west} 0,{west} 1,{west + 1} 1,{west + 1} 0,{west} 0))",
            },
        )
        row = cur.fetchone()
    assert row is not None
    return CityRow(row[0], slug, name, "ZZ", "Europe/London")


def statuses(conn: psycopg.Connection, source_id: int, city_id: int) -> dict[str, str]:
    """title -> status of the source's rows stamped with the city."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT payload ->> 'title', status::text FROM source_event "
            "WHERE source_id = %s AND city_id = %s", (source_id, city_id),
        )
        return {title: status for title, status in cur.fetchall()}
