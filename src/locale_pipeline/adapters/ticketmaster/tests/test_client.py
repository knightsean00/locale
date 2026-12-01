"""Tests for the fetch/narrow/paginate orchestration and apikey redaction.

No real network: `_FakeHttp` below stands in for `HttpGetter`, keyed on the
exact URLs `build_url` produces, so these tests exercise the SAME url-
building code the real adapter uses without ever making a request.
"""

from __future__ import annotations

import io
import json
import urllib.error
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from locale_pipeline.adapters.ticketmaster.client import (
    HarvestOutcome, RequestBudget,
    build_url, fetch_horizon, fetch_window, is_paging_cap_error, redact_url,
)
from locale_pipeline.adapters.ticketmaster.slicing import DateWindow

_T0 = datetime(2026, 9, 10, tzinfo=timezone.utc)
_APIKEY = "sk_live_super_secret_value_12345"


@dataclass
class _Resp:
    body: bytes


class _FakeHttp:
    """Keyed on exact URL; ties tests to the real `build_url` output
    without reimplementing query-string parsing here."""

    def __init__(self, responses: dict[str, bytes], cap_errors: set[str] | None = None):
        self.responses = responses
        self.cap_errors = cap_errors or set()
        self.requested: list[str] = []

    def get(self, url: str) -> _Resp:
        self.requested.append(url)
        if url in self.cap_errors:
            body = b'{"errors":[{"detail":"Results limit exceeded. Please refine your search criteria."}]}'
            raise urllib.error.HTTPError(url, 400, "Bad Request", None, io.BytesIO(body))
        return _Resp(body=self.responses[url])


def _page_body(events: list[dict], *, total_elements: int) -> bytes:
    return json.dumps({
        "page": {"size": 200, "totalElements": total_elements, "number": 0},
        "_embedded": {"events": events},
    }).encode()


def _url(window: DateWindow, page: int) -> str:
    return build_url(apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, window=window, page=page)


# --- redaction -----------------------------------------------------------

def test_redact_url_hides_the_apikey_but_keeps_other_params():
    url = _url(DateWindow(_T0, _T0 + timedelta(days=1)), page=2)
    redacted = redact_url(url)
    assert _APIKEY not in redacted
    assert "apikey=REDACTED" in redacted
    assert "page=2" in redacted
    assert "latlong=51.5" in redacted


def test_is_paging_cap_error_matches_status_and_message():
    body = b'{"errors":[{"detail":"Results limit exceeded. Please refine your search criteria."}]}'
    assert is_paging_cap_error(400, body) is True
    assert is_paging_cap_error(404, body) is False
    assert is_paging_cap_error(400, b'{"errors":"something else"}') is False


# --- fetch_window: no narrowing needed -------------------------------------

def test_fetch_window_single_page_under_cap():
    window = DateWindow(_T0, _T0 + timedelta(days=3))
    events = [{"id": "e1"}, {"id": "e2"}]
    http = _FakeHttp({_url(window, 0): _page_body(events, total_elements=2)})
    budget = RequestBudget(max_requests=10)
    outcome = HarvestOutcome()

    pages = list(fetch_window(http, budget, outcome, apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, window=window))

    assert len(pages) == 1
    assert pages[0].events == events
    assert _APIKEY not in pages[0].url
    assert outcome.requests_made == 1
    assert outcome.windows_narrowed == 0


def test_fetch_window_fetches_all_pages_needed_under_the_cap():
    window = DateWindow(_T0, _T0 + timedelta(days=3))
    http = _FakeHttp({
        _url(window, 0): _page_body([{"id": "e0"}], total_elements=450),
        _url(window, 1): _page_body([{"id": "e1"}], total_elements=450),
        _url(window, 2): _page_body([{"id": "e2"}], total_elements=450),
    })
    budget = RequestBudget(max_requests=10)
    outcome = HarvestOutcome()

    pages = list(fetch_window(http, budget, outcome, apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, window=window))

    assert [p.events[0]["id"] for p in pages] == ["e0", "e1", "e2"]
    assert outcome.requests_made == 3


# --- narrowing --------------------------------------------------------

def test_fetch_window_narrows_when_over_cap_and_splittable():
    window = DateWindow(_T0, _T0 + timedelta(days=2))
    left, right = DateWindow(_T0, _T0 + timedelta(days=1)), DateWindow(_T0 + timedelta(days=1), _T0 + timedelta(days=2))
    http = _FakeHttp({
        _url(window, 0): _page_body([{"id": "wide-probe"}], total_elements=1500),  # over cap -> discarded
        _url(left, 0): _page_body([{"id": "left-e1"}], total_elements=1),
        _url(right, 0): _page_body([{"id": "right-e1"}], total_elements=1),
    })
    budget = RequestBudget(max_requests=10)
    outcome = HarvestOutcome()

    pages = list(fetch_window(http, budget, outcome, apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, window=window))

    ids = [e["id"] for p in pages for e in p.events]
    assert ids == ["left-e1", "right-e1"]  # the wide probe's own page is never yielded
    assert outcome.windows_narrowed == 1
    assert outcome.requests_made == 3  # wide probe + one probe per half


def test_fetch_window_reports_hit_cap_when_it_cannot_narrow_further():
    tiny = DateWindow(_T0, _T0 + timedelta(hours=1))  # narrower than MIN_WINDOW
    # Still over the cap even at minimum width; fetches exactly the 5
    # pages (1,000 results) the cap allows, no more, and never raises.
    http = _FakeHttp({_url(tiny, n): _page_body([{"id": f"e{n}"}], total_elements=5000) for n in range(5)})
    budget = RequestBudget(max_requests=10)
    outcome = HarvestOutcome()

    pages = list(fetch_window(http, budget, outcome, apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, window=tiny))

    assert outcome.windows_hit_cap == [tiny]
    assert len(pages) == 5  # still yields what the cap allows, doesn't drop the window


def test_fetch_window_treats_an_unexpected_400_mid_slice_as_hit_cap_not_a_crash():
    window = DateWindow(_T0, _T0 + timedelta(days=1))
    page0_url, page1_url = _url(window, 0), _url(window, 1)
    http = _FakeHttp(
        {page0_url: _page_body([{"id": "e0"}], total_elements=450)},
        cap_errors={page1_url},
    )
    budget = RequestBudget(max_requests=10)
    outcome = HarvestOutcome()

    pages = list(fetch_window(http, budget, outcome, apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, window=window))

    assert len(pages) == 1  # page 0 kept; page 1's cap error stopped the slice, didn't raise
    assert outcome.windows_hit_cap == [window]


# --- budget ---------------------------------------------------------------

def test_request_budget_stops_spending_once_exhausted():
    budget = RequestBudget(max_requests=2)
    assert budget.spend() is True
    assert budget.spend() is True
    assert budget.spend() is False
    assert budget.remaining() == 0


def test_fetch_horizon_stops_cleanly_when_budget_runs_out_mid_run():
    w1, w2 = DateWindow(_T0, _T0 + timedelta(days=1)), DateWindow(_T0 + timedelta(days=1), _T0 + timedelta(days=2))
    http = _FakeHttp({
        _url(w1, 0): _page_body([{"id": "w1e"}], total_elements=1),
        _url(w2, 0): _page_body([{"id": "w2e"}], total_elements=1),
    })
    budget = RequestBudget(max_requests=1)  # only enough for the first window's probe
    outcome = HarvestOutcome()

    pages = list(fetch_horizon(http, budget, outcome, apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, windows=[w1, w2]))

    assert [e["id"] for p in pages for e in p.events] == ["w1e"]
    assert outcome.windows_skipped_budget == 1


# --- which windows a run may treat as fully covered ----------------------------

def _drain(http, window, *, budget: int = 10) -> HarvestOutcome:
    outcome = HarvestOutcome()
    list(fetch_window(http, RequestBudget(budget), outcome, apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, window=window))
    return outcome


def test_a_window_fetched_to_its_last_page_is_complete():
    window = DateWindow(_T0, _T0 + timedelta(days=3))
    http = _FakeHttp({
        _url(window, 0): _page_body([{"id": "a"}], total_elements=250),
        _url(window, 1): _page_body([{"id": "b"}], total_elements=250),
    })
    assert _drain(http, window).windows_complete == [window]


def test_an_empty_window_is_complete():
    window = DateWindow(_T0, _T0 + timedelta(days=3))
    assert _drain(_FakeHttp({_url(window, 0): _page_body([], total_elements=0)}), window).windows_complete == [window]


def test_a_narrowed_window_is_covered_by_its_halves_not_by_itself():
    window = DateWindow(_T0, _T0 + timedelta(days=2))
    left, right = DateWindow(_T0, _T0 + timedelta(days=1)), DateWindow(_T0 + timedelta(days=1), _T0 + timedelta(days=2))
    http = _FakeHttp({
        _url(window, 0): _page_body([], total_elements=1500),
        _url(left, 0): _page_body([{"id": "l"}], total_elements=1),
        _url(right, 0): _page_body([{"id": "r"}], total_elements=1),
    })
    assert _drain(http, window).windows_complete == [left, right]


def test_a_window_that_hit_the_paging_cap_is_not_complete():
    tiny = DateWindow(_T0, _T0 + timedelta(hours=1))
    http = _FakeHttp({_url(tiny, n): _page_body([{"id": f"e{n}"}], total_elements=5000) for n in range(5)})
    assert _drain(http, tiny).windows_complete == []


def test_a_window_cut_short_by_the_budget_is_not_complete():
    window = DateWindow(_T0, _T0 + timedelta(days=1))
    http = _FakeHttp({_url(window, n): _page_body([{"id": f"e{n}"}], total_elements=450) for n in range(3)})
    outcome = _drain(http, window, budget=2)
    assert outcome.windows_complete == [] and outcome.windows_skipped_budget == 1


def test_a_window_replayed_from_the_dev_cache_is_not_complete():
    window = DateWindow(_T0, _T0 + timedelta(days=1))

    class _Replay(_FakeHttp):
        def get(self, url):
            resp = super().get(url)
            resp.from_cache = True
            return resp

    outcome = HarvestOutcome()
    pages = list(fetch_window(
        _Replay({_url(window, 0): _page_body([{"id": "a"}], total_elements=1)}), RequestBudget(5), outcome,
        apikey=_APIKEY, lat=51.5, lon=-0.12, radius_km=32.0, window=window,
    ))
    assert outcome.windows_complete == [] and pages[0].from_cache
