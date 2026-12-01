"""The adapter interface, kept deliberately small so it fits an RPDE change
log, a REST search API, and an iCal file without contortion.

Also carries the persistence helpers every adapter reuses: `fetched_page`,
`source_event` and `harvest_run` are the shared tables
(`db/migrations/00004_fetch.sql`, `00018_observation_identity.sql`), no source
gets its own tables. Stopping at `source_event` is deliberate: the
`event`/`event_occurrence` projection is dedup's job, not the adapter's.

Identity, freshness and retraction (DECISIONS.md D29):

  - A `source_event` is identified by `(source_id, observation_key)`, a stable
    id the adapter takes from the source. The page it was seen on is only
    `last_seen_page_id`. The row is overwritten in place on every sighting.
  - `last_seen_at` moves only when the server confirmed the item: a 200 that
    carried it, or a 304 for the page it was last seen on. A local cache replay
    stores content but confirms nothing.
  - A row leaves the map by being delisted: absent from a re-fetched page, its
    page gone (404/410), a feed tombstone, or unseen by a run that covered its
    whole scope. A run that did not cover it (cap, error, replay) never delists.
  - A run only ever delists rows it could have confirmed for its own city.
    `upsert_source_event(city_id=...)` records the city of the run that first observed the row,
    and `retract_unseen`, `delist_missing` and `retire_page` all require
    `source_event.city_id` to match, so a complete run for one city never
    delists another city's rows. The one unscoped delisting is a feed tombstone
    (`mark_source_event_delisted`), which is the source stating a withdrawal,
    not an inference from absence.
"""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterator, Protocol

import psycopg
from psycopg.types.json import Jsonb

from locale_pipeline.adapters.aging import delist_by_age
from locale_pipeline.adapters.config import AgePolicy, SourceConfig, age_policy, enforce_tos, load_all
from locale_pipeline.adapters.http import HttpResponse, Validators
from locale_pipeline.adapters.pagestore import page_store_from_env
from locale_pipeline.schema import Abstain, AttendanceMode, EventCandidate
from locale_pipeline.seed.city import CityRow


class HttpGetter(Protocol):
    def get(self, url: str) -> Any: ...  # returns something with a `.body: bytes`


@dataclass
class HarvestBatch:
    """One unit of harvested content: an RPDE page, a REST search results
    page, or a whole iCal file. `items` are format-native; an adapter maps
    them to `source_event` rows itself; the framework only stores the raw
    envelope."""
    feed_url: str
    raw: bytes
    items: list[Any]
    next_cursor: str | None
    # The server answered 304: the stored page is confirmed, there is nothing to
    # re-parse and `raw`/`items` are empty.
    not_modified: bool = False
    # The server answered 404/410 for a URL we may have fetched before.
    gone: bool = False
    # False when the content was replayed from the dev cache: it is stored, but
    # it confirms nothing.
    confirmed: bool = True
    validators: Validators | None = None


@dataclass
class AdapterContext:
    city: CityRow
    conn: psycopg.Connection
    http: HttpGetter
    source: SourceConfig
    source_id: int
    # Development-only page cap; see each adapter's --max-pages help text.
    max_pages: int | None = None

    def __post_init__(self) -> None:
        # Hard guard, not a per-adapter courtesy: refusing here means it is
        # structurally impossible to construct a context, and therefore to
        # call harvest(), for a refused source.
        enforce_tos(self.source)


class SourceAdapter(ABC):
    slug: str
    method: str

    @abstractmethod
    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        """Yield batches in fetch order. Implementations should persist their
        own resumption state (e.g. an RPDE cursor) as each batch is consumed
        by the caller, see `openactive.rpde` for the pattern."""
        ...


def sha256_bytes(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


# --- city scope ----------------------------------------------------------

# `source_event.city_id`: the harvest area whose run first observed the row.
# Set on insert, never changed by a later run; it does not decide which map an
# event appears on (projection does, from the point).
# The predicate every delisting statement carries; `%(scope_city_id)s` is bound by each.
_CITY_SCOPE_SQL = "city_id = %(scope_city_id)s"


# --- source ------------------------------------------------------------

_SOURCE_UPSERT_SQL = """
INSERT INTO source (
    slug, name, base_url, tier, method, tos_status, tos_note,
    permission_asked_at, permission_contact, attribution_required,
    rate_limit_per_sec, requires_browser, reliability_prior, jsonld_trust, enabled, display_name
) VALUES (
    %(slug)s, %(name)s, %(base_url)s, %(tier)s, %(method)s, %(tos_status)s, %(tos_note)s,
    %(permission_asked_at)s, %(permission_contact)s, %(attribution_required)s,
    %(rate_limit_per_sec)s, %(requires_browser)s, %(reliability_prior)s, %(jsonld_trust)s, %(enabled)s, %(display_name)s
)
ON CONFLICT (slug) DO UPDATE SET
    name = EXCLUDED.name, base_url = EXCLUDED.base_url, tier = EXCLUDED.tier,
    method = EXCLUDED.method, tos_status = EXCLUDED.tos_status, tos_note = EXCLUDED.tos_note,
    permission_asked_at = EXCLUDED.permission_asked_at,
    permission_contact = EXCLUDED.permission_contact,
    attribution_required = EXCLUDED.attribution_required,
    rate_limit_per_sec = EXCLUDED.rate_limit_per_sec,
    requires_browser = EXCLUDED.requires_browser,
    reliability_prior = EXCLUDED.reliability_prior,
    jsonld_trust = EXCLUDED.jsonld_trust,
    enabled = EXCLUDED.enabled,
    display_name = EXCLUDED.display_name,
    updated_at = now()
RETURNING id
"""


def upsert_source(conn: psycopg.Connection, cfg: SourceConfig) -> int:
    """The YAML config is the source of truth; this
    just keeps the `source` row in sync with it before every harvest run."""
    with conn.cursor() as cur:
        cur.execute(_SOURCE_UPSERT_SQL, {
            "slug": cfg.slug, "name": cfg.name, "base_url": cfg.base_url,
            "tier": cfg.tier, "method": cfg.method, "tos_status": cfg.tos_status,
            "tos_note": cfg.tos_note, "permission_asked_at": cfg.permission_asked_at,
            "permission_contact": cfg.permission_contact,
            "attribution_required": cfg.attribution_required,
            "rate_limit_per_sec": cfg.rate_limit_per_sec,
            "requires_browser": cfg.requires_browser,
            "reliability_prior": cfg.reliability_prior,
            "jsonld_trust": cfg.jsonld_trust, "enabled": cfg.enabled,
            "display_name": cfg.display_name,
        })
        (source_id,) = cur.fetchone()
    conn.commit()
    return source_id


# --- fetched_page --------------------------------------------------------

_FETCHED_PAGE_UPSERT_SQL = """
INSERT INTO fetched_page (
    source_id, url_canonical, url_hash, raw_hash, raw_ref, http_status, etag, last_modified, fetched_at
) VALUES (
    %(source_id)s, %(url)s, %(url_hash)s, %(raw_hash)s, %(raw_ref)s, %(http_status)s,
    %(etag)s, %(last_modified)s, clock_timestamp()
)
ON CONFLICT (source_id, url_hash) DO UPDATE SET
    raw_hash = EXCLUDED.raw_hash, raw_ref = EXCLUDED.raw_ref, http_status = EXCLUDED.http_status,
    etag = EXCLUDED.etag, last_modified = EXCLUDED.last_modified,
    fetched_at = CASE WHEN %(confirmed)s THEN clock_timestamp() ELSE fetched_page.fetched_at END
RETURNING id
"""


def fetched_page_raw_hash(conn: psycopg.Connection, *, source_id: int, url: str) -> bytes | None:
    """The `raw_hash` we stored for this URL LAST time, or None if we've
    never fetched it. Read before `upsert_fetched_page` overwrites it,
    `raw_hash` is documented as the "fast nothing changed at all gate"
    (00004_fetch.sql) and that gate is only usable if someone looks at the
    old value first. `None` for a never-seen page is deliberately
    indistinguishable from "changed": both mean re-extract."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT raw_hash FROM fetched_page WHERE source_id = %s AND url_hash = %s",
            (source_id, sha256_bytes(url.encode())),
        )
        row = cur.fetchone()
    return row[0] if row else None


def fetched_page_validators(conn: psycopg.Connection, *, source_id: int, url: str) -> Validators | None:
    """The ETag / Last-Modified the server gave us for the stored copy, for a
    conditional GET. Only a page we stored successfully has any."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT etag, last_modified FROM fetched_page "
            "WHERE source_id = %s AND url_hash = %s AND http_status = 200",
            (source_id, sha256_bytes(url.encode())),
        )
        row = cur.fetchone()
    validators = Validators(*row) if row else None
    return validators or None


def conditional_get(
    http: HttpGetter, conn: psycopg.Connection, *, source_id: int, url: str,
) -> HttpResponse:
    """GET `url`, sending the validators stored for it, if any."""
    validators = fetched_page_validators(conn, source_id=source_id, url=url)
    return http.get(url, validators=validators) if validators else http.get(url)


def upsert_fetched_page(
    conn: psycopg.Connection, *, source_id: int, url: str, raw: bytes, http_status: int = 200,
    validators: Validators | None = None, confirmed: bool = True,
) -> int:
    """One row per fetched page (e.g. one RPDE page), keyed per-source so two
    sources may legitimately fetch/canonicalise to the same URL. `confirmed`
    False (a cache replay) leaves `fetched_at` alone.

    The body is kept in the page store (`pagestore`), and the body this page
    held before is deleted unless another page still references it."""
    url_hash = sha256_bytes(url.encode())
    raw_hash = sha256_bytes(raw)
    store = page_store_from_env()
    raw_ref = store.put(raw_hash, raw) if store and raw else None
    with conn.cursor() as cur:
        cur.execute(
            "SELECT raw_ref FROM fetched_page WHERE source_id = %s AND url_hash = %s", (source_id, url_hash),
        )
        row = cur.fetchone()
        previous_ref = row[0] if row else None
        cur.execute(_FETCHED_PAGE_UPSERT_SQL, {
            "source_id": source_id,
            "url": url,
            "url_hash": url_hash,
            "raw_hash": raw_hash,
            "raw_ref": raw_ref,
            "http_status": http_status,
            "etag": validators.etag if validators else None,
            "last_modified": validators.last_modified if validators else None,
            "confirmed": confirmed,
        })
        (page_id,) = cur.fetchone()
        if store and previous_ref and previous_ref != raw_ref:
            cur.execute("SELECT 1 FROM fetched_page WHERE raw_ref = %s LIMIT 1", (previous_ref,))
            if cur.fetchone() is None:
                # Deleted before the caller commits: on a rollback the page just has no body until its next fetch.
                store.delete(previous_ref)
    return page_id


def touch_fetched_page(conn: psycopg.Connection, *, source_id: int, url: str) -> int | None:
    """A 304: the server confirmed the stored copy. Returns its id, or None if
    we hold no row for the URL."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE fetched_page SET fetched_at = clock_timestamp(), http_status = 200 "
            "WHERE source_id = %s AND url_hash = %s RETURNING id",
            (source_id, sha256_bytes(url.encode())),
        )
        row = cur.fetchone()
    return row[0] if row else None


def touch_page_rows(conn: psycopg.Connection, *, source_id: int, page_id: int) -> int:
    """Confirm the live rows last seen on a page the server just said is
    unchanged. Without it a 304 would leave them looking unseen."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE source_event SET last_seen_at = clock_timestamp() "
            "WHERE source_id = %s AND last_seen_page_id = %s AND status <> 'delisted'",
            (source_id, page_id),
        )
        return cur.rowcount


def retire_page(
    conn: psycopg.Connection, *, source_id: int, city_id: int, url: str, http_status: int,
    delist_rows: bool = True,
) -> int:
    """A 404/410 on a URL: delist the rows last seen on it. A page we never
    fetched has no rows and costs nothing. Delisted, not cancelled: a gone page
    is usually a moved one, and a later sighting relists the row.
    `delist_rows=False` only records the status, for a listing page whose
    events may still be live elsewhere. Only rows stamped for `city_id` are delisted."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE fetched_page SET http_status = %s, fetched_at = clock_timestamp() "
            "WHERE source_id = %s AND url_hash = %s RETURNING id",
            (http_status, source_id, sha256_bytes(url.encode())),
        )
        row = cur.fetchone()
        if row is None or not delist_rows:
            return 0
        cur.execute(
            "UPDATE source_event SET status = 'delisted', disappeared_at = clock_timestamp() "
            "WHERE source_id = %(source_id)s AND last_seen_page_id = %(page_id)s "
            f"AND status <> 'delisted' AND {_CITY_SCOPE_SQL}",
            {"source_id": source_id, "page_id": row[0], "scope_city_id": city_id},
        )
        return cur.rowcount


# --- source_event --------------------------------------------------------

_SOURCE_EVENT_UPSERT_SQL = """
INSERT INTO source_event
    (source_id, last_seen_page_id, observation_key, source_native_id, payload, raw_payload,
     extraction_method, model_id, prompt_version, parse_cost_usd, extraction_confidence,
     last_seen_at, city_id)
VALUES
    (%(source_id)s, %(page_id)s, %(observation_key)s, %(source_native_id)s, %(payload)s,
     %(raw_payload)s, %(extraction_method)s, %(model_id)s, %(prompt_version)s,
     %(parse_cost_usd)s, %(extraction_confidence)s, clock_timestamp(), %(city_id)s)
ON CONFLICT (source_id, observation_key) DO UPDATE SET
    city_id = COALESCE(source_event.city_id, EXCLUDED.city_id),
    last_seen_page_id = EXCLUDED.last_seen_page_id,
    source_native_id = EXCLUDED.source_native_id,
    payload = EXCLUDED.payload, raw_payload = EXCLUDED.raw_payload,
    extraction_method = EXCLUDED.extraction_method,
    model_id = EXCLUDED.model_id, prompt_version = EXCLUDED.prompt_version,
    parse_cost_usd = EXCLUDED.parse_cost_usd,
    extraction_confidence = EXCLUDED.extraction_confidence,
    status = CASE WHEN %(confirmed)s THEN 'active'::observation_status ELSE source_event.status END,
    last_seen_at = CASE WHEN %(confirmed)s THEN clock_timestamp() ELSE source_event.last_seen_at END,
    disappeared_at = CASE WHEN %(confirmed)s THEN NULL ELSE source_event.disappeared_at END
RETURNING id, (xmax = 0) AS inserted
"""


def content_observation_key(page_url: str, content_key: bytes) -> str:
    """Fallback identity for a source with no id of its own (a timetable cell):
    the document plus a hash of what the row says."""
    return sha256_bytes(f"{page_url}|{content_key.hex()}".encode()).hex()


class OnlineOnlyEvent(Exception):
    """Raised by `upsert_source_event` for an online-only candidate; the caller counts it."""


def is_online_only(candidate: EventCandidate | Abstain) -> bool:
    """Mixed (hybrid) events have a physical venue and are kept."""
    return isinstance(candidate, EventCandidate) and candidate.attendance_mode is AttendanceMode.ONLINE


def upsert_source_event(
    conn: psycopg.Connection, *, source_id: int, page_id: int | None, observation_key: str,
    source_native_id: str | None, candidate: EventCandidate | Abstain, raw_payload: dict,
    extraction_method: str = "api",
    model_id: str | None = None, prompt_version: str | None = None,
    parse_cost_usd: float = 0.0, extraction_confidence: float | None = None,
    confirmed: bool = True, city_id: int | None = None,
) -> tuple[int, bool]:
    """The one place `source_event.payload` gets written, so the contract
    (payload = the normalised candidate, never a source-shaped dict) is a type
    signature, not a convention every adapter has to remember. `candidate` is
    always `model_dump(mode="json")`-ed here; `raw_payload` is stored verbatim
    alongside it so a re-parse is never irreversible.

    An online-only candidate is never written: it raises `OnlineOnlyEvent` and
    the caller counts it ("online-only events skipped"). A row stored earlier
    under the same key is left for the run's own delisting to retire.

    The row is identified by `(source_id, observation_key)` and overwritten in
    place; `page_id` is only where it was last seen. `confirmed=False` (a
    cache replay) refreshes the content but leaves `last_seen_at`, `status` and
    `disappeared_at` alone, so a stale replay can neither confirm nor relist.

    `city_id` is the city of the run writing the row. It is stored on insert
    only: a later run for another city leaves it alone. A row without one is
    never delisted by a run (see the module docstring).

    The four provenance arguments (`model_id`, `prompt_version`,
    `parse_cost_usd`, `extraction_confidence`) are the contract for
    a row an LLM produced; a feed adapter leaves them unset, since "which
    prompt version parsed this" is not a question an RPDE page has.
    """
    if is_online_only(candidate):
        raise OnlineOnlyEvent(observation_key)
    with conn.cursor() as cur:
        cur.execute(_SOURCE_EVENT_UPSERT_SQL, {
            "source_id": source_id, "page_id": page_id, "observation_key": observation_key,
            "source_native_id": source_native_id,
            "payload": Jsonb(candidate.model_dump(mode="json")),
            "raw_payload": Jsonb(raw_payload),
            "city_id": city_id,
            "extraction_method": extraction_method,
            "model_id": model_id, "prompt_version": prompt_version,
            "parse_cost_usd": parse_cost_usd,
            "extraction_confidence": extraction_confidence,
            "confirmed": confirmed,
        })
        row_id, inserted = cur.fetchone()
    return row_id, inserted


_DELIST_MISSING_SQL = f"""
UPDATE source_event SET status = 'delisted', disappeared_at = clock_timestamp()
WHERE source_id = %(source_id)s AND last_seen_page_id = %(page_id)s AND status <> 'delisted'
  AND NOT (observation_key = ANY(%(seen_keys)s))
  AND {_CITY_SCOPE_SQL}
"""


def delist_missing(
    conn: psycopg.Connection, *, source_id: int, city_id: int, page_id: int, seen_keys: set[str],
) -> int:
    """Whole-page replace semantics: a row last seen on THIS page and absent
    from this fetch of it is delisted, not cancelled, its disappearance
    could as easily be a re-worded title as a withdrawn session. A row that
    has since been seen on another page is not this page's to retire. An empty
    `seen_keys` (the page went to zero rows) correctly delists everything. Only
    rows stamped for `city_id` are delisted.

    Shared rather than per-adapter because it is the same operation for any
    source whose unit is a whole document that REPLACES what we had: an iCal
    file and a timetable PDF both work that way, unlike an RPDE change log.
    """
    with conn.cursor() as cur:
        cur.execute(_DELIST_MISSING_SQL, {
            "source_id": source_id, "page_id": page_id, "seen_keys": list(seen_keys),
            "scope_city_id": city_id,
        })
        return cur.rowcount


def delist_city_rows(conn: psycopg.Connection, *, source_id: int, city_id: int) -> int:
    """Delist every live row of a source that is stamped for `city_id`: a source
    switched off in its YAML leaves the map, city by city."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE source_event SET status = 'delisted', disappeared_at = clock_timestamp() "
            f"WHERE source_id = %(source_id)s AND status <> 'delisted' AND {_CITY_SCOPE_SQL}",
            {"source_id": source_id, "scope_city_id": city_id},
        )
        return cur.rowcount


def mark_source_event_delisted(
    conn: psycopg.Connection, *, source_id: int,
    observation_key: str | None = None, source_native_id: str | None = None,
) -> int:
    """An RPDE `state: deleted` item arrives with no `data`, nothing to
    upsert, so withdrawal is a status flip on whatever we'd already stored,
    not an insert. Always scoped to the source: ids are only unique within one.
    Not scoped to a city: a tombstone is the publisher withdrawing the item, true
    for every city the source serves, and the feed cursor will not offer it again.
    A key we've never seen is a no-op, not an error: it can legitimately be
    deleted before this harvester ever reached its page."""
    if (observation_key is None) == (source_native_id is None):
        raise ValueError("give exactly one of observation_key or source_native_id")
    column = "observation_key" if observation_key is not None else "source_native_id"
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE source_event SET status = 'delisted', disappeared_at = clock_timestamp() "
            f"WHERE source_id = %s AND {column} = %s AND status <> 'delisted'",
            (source_id, observation_key if observation_key is not None else source_native_id),
        )
        return cur.rowcount


# --- harvest_run ---------------------------------------------------------

@dataclass(frozen=True)
class HarvestRun:
    id: int
    source_id: int
    city_id: int | None
    scope: str
    started_at: datetime


def start_run(
    conn: psycopg.Connection, *, source_id: int, city_id: int | None, scope: str,
) -> HarvestRun:
    """`started_at` is the database clock, the same one `last_seen_at` uses, so
    "not seen since the run began" compares like with like. Committed straight
    away so a crashed run still leaves an unfinished row behind."""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO harvest_run (source_id, city_id, scope, started_at) "
            "VALUES (%s, %s, %s, clock_timestamp()) RETURNING id, started_at",
            (source_id, city_id, scope),
        )
        run_id, started_at = cur.fetchone()
    conn.commit()
    return HarvestRun(run_id, source_id, city_id, scope, started_at)


def _age_policy_for(conn: psycopg.Connection, source_id: int) -> AgePolicy:
    with conn.cursor() as cur:
        cur.execute("SELECT slug FROM source WHERE id = %s", (source_id,))
        row = cur.fetchone()
    cfg = load_all().get(row[0]) if row else None
    return age_policy(cfg) if cfg else AgePolicy()


def finish_run(conn: psycopg.Connection, run: HarvestRun, *, complete: bool, counters: dict) -> None:
    """Record the outcome, then apply the age rule (`adapters.aging`) for the
    run's source and city. `rows_confirmed` (rows this run saw) is what the rule
    uses to tell a usable run from an empty one; `delisted_by_age` is what it removed."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM source_event WHERE source_id = %s AND last_seen_at >= %s "
            "AND city_id IS NOT DISTINCT FROM %s",
            (run.source_id, run.started_at, run.city_id),
        )
        row = cur.fetchone()
        confirmed = row[0] if row else 0
        cur.execute(
            "UPDATE harvest_run SET finished_at = clock_timestamp(), complete = %s, counters = %s "
            "WHERE id = %s",
            (complete, Jsonb({**counters, "rows_confirmed": confirmed}), run.id),
        )
    conn.commit()
    if run.city_id is None:
        return
    aged = delist_by_age(
        conn, source_id=run.source_id, city_id=run.city_id, policy=_age_policy_for(conn, run.source_id),
    )
    if aged:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE harvest_run SET counters = counters || %s WHERE id = %s",
                (Jsonb({"delisted_by_age": aged}), run.id),
            )
    conn.commit()


def retract_unseen(
    conn: psycopg.Connection, run: HarvestRun, *, complete: bool,
    scope_sql: str = "TRUE", params: dict[str, Any] | None = None,
) -> int:
    """Delist this source's live rows in scope that the run did not confirm.

    `complete` is the caller's claim that the run covered all of `scope_sql`:
    a date window fetched to its last page, a sitemap walked and every URL
    fetched, a feed drained from its start. Anything short of that (a page cap,
    an error, a cache replay) passes False and delists nothing, because an
    unseen row is only evidence of withdrawal when we looked everywhere it
    could be. Always scoped to the run's own source and, by the city stamp, to
    the run's own city; `scope_sql` narrows it further."""
    if run.city_id is None:
        raise ValueError("retract_unseen needs a run with a city_id")
    if not complete:
        return 0
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE source_event SET status = 'delisted', disappeared_at = clock_timestamp() "
            "WHERE source_id = %(source_id)s AND status <> 'delisted' "
            f"AND last_seen_at < %(started_at)s AND {_CITY_SCOPE_SQL} AND ({scope_sql})",
            {
                **(params or {}), "source_id": run.source_id, "started_at": run.started_at,
                "scope_city_id": run.city_id,
            },
        )
        return cur.rowcount
