"""Tests for `HttpClient`: the dev cache, TTL replay and conditional GETs.

The network is replaced by patching `urllib.request.urlopen`, so what is under
test is the client's own decisions: when it asks the server, what it sends, and
how it labels what comes back.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import urllib.error

import pytest

from locale_pipeline.adapters import http as http_module
from locale_pipeline.adapters.http import HttpClient, HttpResponse, Validators

_URL = "https://example.gov.uk/events"


class _Headers(dict):
    def get(self, key, default=None):
        return super().get(key, default)


class _Reply:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None, status: int = 200):
        self._body, self.status = body, status
        self.headers = _Headers(headers or {})

    def read(self):
        return self._body

    def geturl(self):
        return _URL

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Server:
    """Stands in for `urlopen`: serves `replies` in order and records the
    requests it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        reply = self.replies.pop(0)
        if isinstance(reply, urllib.error.HTTPError):
            raise reply
        return reply


def _not_modified(headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(_URL, 304, "Not Modified", _Headers(headers or {}), io.BytesIO(b""))


@pytest.fixture
def server(monkeypatch):
    def install(*replies):
        fake = _Server(*replies)
        monkeypatch.setattr(http_module.urllib.request, "urlopen", fake)
        monkeypatch.setattr(http_module.time, "sleep", lambda s: None)
        return fake
    return install


def _seed_cache(tmp_path, body: bytes, meta: dict | None = None, *, dev_cache: bool = True):
    client = HttpClient(cache_dir=tmp_path, dev_cache=dev_cache)
    stem = hashlib.sha256(_URL.encode()).hexdigest()
    (tmp_path / f"{stem}.bin").write_bytes(body)
    if meta is not None:
        (tmp_path / f"{stem}.meta.json").write_text(json.dumps(meta))
    return client


def _age(tmp_path, seconds: float) -> None:
    stem = hashlib.sha256(_URL.encode()).hexdigest()
    path = tmp_path / f"{stem}.bin"
    old = path.stat().st_mtime - seconds
    os.utime(path, (old, old))


# --- dev cache ---------------------------------------------------------------

def test_dev_cache_replay_restores_metadata_and_says_it_was_not_fetched(tmp_path, server):
    network = server()
    client = _seed_cache(tmp_path, b"%PDF-1.4", {
        "status": 200, "final_url": "https://example.gov.uk/events/",
        "content_type": "application/pdf", "etag": '"v1"',
    })
    resp = client.get(_URL)
    assert resp.body == b"%PDF-1.4"
    assert resp.content_type == "application/pdf"
    assert resp.was_redirected
    assert resp.from_cache and not resp.server_confirmed
    assert network.requests == []


def test_dev_cache_entry_written_before_the_sidecar_existed_is_still_a_hit(tmp_path, server):
    server()
    resp = _seed_cache(tmp_path, b"<html></html>").get(_URL)
    assert (resp.body, resp.status, resp.content_type) == (b"<html></html>", 200, None)
    assert not resp.was_redirected


def test_without_the_dev_cache_a_stored_copy_is_never_replayed(tmp_path, server):
    network = server(_Reply(b"fresh"))
    client = _seed_cache(tmp_path, b"stale", dev_cache=False)
    resp = client.get(_URL)
    assert resp.body == b"fresh" and not resp.from_cache
    assert len(network.requests) == 1


def test_a_normal_get_writes_nothing_to_disk(tmp_path, server):
    server(_Reply(b"fresh"))
    HttpClient(cache_dir=tmp_path, dev_cache=False).get(_URL)
    assert list(tmp_path.iterdir()) == []


def test_the_environment_switches_the_dev_cache_on(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALE_HTTP_DEV_CACHE", "1")
    assert HttpClient(cache_dir=tmp_path).dev_cache
    monkeypatch.delenv("LOCALE_HTTP_DEV_CACHE")
    assert not HttpClient(cache_dir=tmp_path).dev_cache
    assert HttpClient(cache_dir=tmp_path, dev_cache=True).dev_cache


# --- conditional GET ---------------------------------------------------------

def test_validators_are_sent_and_a_304_is_reported_as_not_modified(tmp_path, server):
    network = server(_not_modified({"ETag": '"v2"'}))
    client = HttpClient(cache_dir=tmp_path, dev_cache=False)
    resp = client.get(_URL, validators=Validators('"v1"', "Mon, 01 Jan 2026 00:00:00 GMT"))

    sent = network.requests[0]
    assert sent.get_header("If-none-match") == '"v1"'
    assert sent.get_header("If-modified-since") == "Mon, 01 Jan 2026 00:00:00 GMT"
    assert (resp.status, resp.body, resp.not_modified, resp.from_cache) == (304, b"", True, False)
    assert resp.server_confirmed
    assert resp.etag == '"v2"'


def test_a_200_carries_the_validators_to_store(tmp_path, server):
    server(_Reply(b"body", {"ETag": '"v1"', "Last-Modified": "Mon, 01 Jan 2026 00:00:00 GMT"}))
    resp = HttpClient(cache_dir=tmp_path, dev_cache=False).get(_URL)
    assert resp.validators == Validators('"v1"', "Mon, 01 Jan 2026 00:00:00 GMT")
    assert not resp.not_modified


def test_no_validators_means_an_unconditional_request(tmp_path, server):
    network = server(_Reply(b"body"))
    HttpClient(cache_dir=tmp_path, dev_cache=False).get(_URL)
    assert network.requests[0].get_header("If-none-match") is None
    assert network.requests[0].get_header("If-modified-since") is None


def test_a_304_nobody_asked_for_is_an_error(tmp_path, server):
    server(_not_modified())
    with pytest.raises(urllib.error.HTTPError):
        HttpClient(cache_dir=tmp_path, dev_cache=False).get(_URL)


def test_a_404_still_raises(tmp_path, server):
    server(urllib.error.HTTPError(_URL, 404, "Not Found", _Headers(), io.BytesIO(b"")))
    with pytest.raises(urllib.error.HTTPError) as caught:
        HttpClient(cache_dir=tmp_path, dev_cache=False).get(_URL, validators=Validators('"v1"'))
    assert caught.value.code == 404


# --- TTL ---------------------------------------------------------------------

def test_inside_the_ttl_a_resource_is_replayed_without_a_request(tmp_path, server):
    network = server()
    client = _seed_cache(tmp_path, b"Disallow: /x", {"status": 200}, dev_cache=False)
    resp = client.get(_URL, ttl_s=86400)
    assert resp.body == b"Disallow: /x" and resp.from_cache
    assert network.requests == []


def test_past_the_ttl_it_is_revalidated_with_the_stored_validators(tmp_path, server):
    network = server(_not_modified())
    client = _seed_cache(tmp_path, b"Disallow: /x", {"status": 200, "etag": '"r1"'}, dev_cache=False)
    _age(tmp_path, 2 * 86400)

    resp = client.get(_URL, ttl_s=86400)

    assert network.requests[0].get_header("If-none-match") == '"r1"'
    assert resp.body == b"Disallow: /x" and resp.status == 200
    assert resp.not_modified and not resp.from_cache
    # The 304 refreshed the entry, so the next call is inside the TTL again.
    assert client.get(_URL, ttl_s=86400).from_cache
    assert len(network.requests) == 1


def test_past_the_ttl_a_changed_resource_replaces_the_stored_copy(tmp_path, server):
    server(_Reply(b"Disallow: /y", {"ETag": '"r2"'}))
    client = _seed_cache(tmp_path, b"Disallow: /x", {"status": 200, "etag": '"r1"'}, dev_cache=False)
    _age(tmp_path, 2 * 86400)

    resp = client.get(_URL, ttl_s=86400)

    assert resp.body == b"Disallow: /y"
    assert client.get(_URL, ttl_s=86400).body == b"Disallow: /y"


def test_invalidate_forgets_a_stored_response(tmp_path, server):
    network = server(_Reply(b"fresh"))
    client = _seed_cache(tmp_path, b"stale", {"status": 200}, dev_cache=True)
    client.invalidate(_URL)
    client.dev_cache = False
    assert client.get(_URL).body == b"fresh"
    assert len(network.requests) == 1


def test_a_response_that_did_not_redirect_is_not_reported_as_one():
    assert not HttpResponse(url=_URL, status=200, body=b"", final_url=_URL).was_redirected
    assert not HttpResponse(url=_URL, status=200, body=b"").was_redirected
