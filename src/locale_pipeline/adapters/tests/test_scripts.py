"""The one-off data scripts under `scripts/`, run against the database (rolled back)."""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path
from types import ModuleType

import pytest

from locale_pipeline.adapters.base import upsert_source_event
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.schema import AttendanceMode, EventCandidate, Occurrence

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn(db_conn_no_commit):
    return db_conn_no_commit


def _source(conn) -> int:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-script', 't', 'crawl') RETURNING id")
        return cur.fetchone()[0]


def _store(conn, source_id: int, key: str, city_id: int, **fields) -> int:
    candidate = EventCandidate(
        title="Language exchange", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))], **fields,
    )
    row_id, _ = upsert_source_event(
        conn, source_id=source_id, page_id=None, observation_key=key, source_native_id=key,
        candidate=candidate, raw_payload={}, city_id=city_id,
    )
    return row_id


def _payload_currency(conn, source_id: int) -> dict[str, str | None]:
    with conn.cursor() as cur:
        cur.execute("SELECT observation_key, payload ->> 'currency' FROM source_event WHERE source_id = %s", (source_id,))
        return dict(cur.fetchall())


def test_currency_backfill_counts_then_uppercases_and_nulls_bad_codes(conn):
    script = _load("normalise_currency")
    city = insert_city(conn, "test-script-city")
    source_id = _source(conn)
    for key in ("lower", "upper", "none", "junk"):
        _store(conn, source_id, key, city.id, currency="GBP" if key == "upper" else None)
    with conn.cursor() as cur:
        for key, value in (("lower", "usd"), ("junk", "pounds")):
            cur.execute(
                "UPDATE source_event SET payload = jsonb_set(payload, '{currency}', to_jsonb(%s::text)) "
                "WHERE source_id = %s AND observation_key = %s", (value, source_id, key),
            )

    dry = script.normalise(conn, apply=False)
    assert dry["source_event.payload"] >= 2
    assert _payload_currency(conn, source_id) == {"lower": "usd", "upper": "GBP", "none": None, "junk": "pounds"}

    script.normalise(conn, apply=True)
    assert _payload_currency(conn, source_id) == {"lower": "USD", "upper": "GBP", "none": None, "junk": None}
    assert script.normalise(conn, apply=False) == {"source_event.payload": 0, "event": 0}


def test_online_delist_is_scoped_to_the_city_and_leaves_hybrid_rows(conn):
    script = _load("delist_online_only")
    city, other = insert_city(conn, "test-script-a"), insert_city(conn, "test-script-b")
    source_id = _source(conn)
    online = {"attendance_mode": AttendanceMode.OFFLINE}
    for key, city_id in (("off", city.id), ("mixed", city.id), ("on", city.id), ("on-other", other.id)):
        _store(conn, source_id, key, city_id, **online)
    with conn.cursor() as cur:
        for key, mode in (("mixed", "mixed"), ("on", "online"), ("on-other", "online")):
            cur.execute(
                "UPDATE source_event SET payload = jsonb_set(payload, '{attendance_mode}', to_jsonb(%s::text)) "
                "WHERE source_id = %s AND observation_key = %s", (mode, source_id, key),
            )

    assert script.delist_online_only(conn, city.id, apply=False) == {"test-script": 1}
    assert script.delist_online_only(conn, city.id, apply=True) == {"test-script": 1}

    with conn.cursor() as cur:
        cur.execute("SELECT observation_key, status::text FROM source_event WHERE source_id = %s", (source_id,))
        assert dict(cur.fetchall()) == {
            "off": "active", "mixed": "active", "on": "delisted", "on-other": "active",
        }
