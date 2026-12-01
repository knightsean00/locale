"""Shared HTTP GET helper for source adapters.

These are free community services (RPDE feeds, dataset-site HTML, SKOS
vocabularies), not our infrastructure, so requests are rate-limited and carry
a real, identifying User-Agent.

Freshness. A normal run never replays a stored response as if it were current:

  - A caller holding validators (`fetched_page.etag` / `last_modified`) passes
    them and gets a conditional GET; a 304 comes back as `not_modified` with no
    body, and means the server confirmed the stored copy.
  - A resource that is cheap to keep and slow to change (sitemaps, robots.txt)
    passes `ttl_s`: it is replayed locally inside the TTL, then revalidated
    against the validators saved beside it.
  - Everything else is fetched live.

The permanent disk cache that replays any URL forever is a development mode,
off unless `dev_cache` is set or `LOCALE_HTTP_DEV_CACHE` is truthy. A response
it replays has `from_cache=True`, and callers must not treat it as a fresh
observation.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Protocol

USER_AGENT = "locale-poc/0.1 (+non-commercial event aggregator)"

DEV_CACHE_ENV = "LOCALE_HTTP_DEV_CACHE"
DAY_S = 24 * 60 * 60


@dataclass(frozen=True)
class Validators:
    etag: str | None = None
    last_modified: str | None = None

    def __bool__(self) -> bool:
        return bool(self.etag or self.last_modified)

    def headers(self) -> dict[str, str]:
        headers = {}
        if self.etag:
            headers["If-None-Match"] = self.etag
        if self.last_modified:
            headers["If-Modified-Since"] = self.last_modified
        return headers


@dataclass
class HttpResponse:
    url: str
    status: int
    body: bytes
    # Post-redirect URL and response content type. Defaulted, so every
    # existing caller is unaffected, but without them a caller cannot tell a
    # redirect from a direct hit and cannot dispatch on content type,
    # which `extract.doctype` documents as a fetch-time decision.
    final_url: str | None = None
    content_type: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    # Replayed from the local cache without asking the server.
    from_cache: bool = False
    # The server answered 304 to our validators. With caller-supplied
    # validators the body is empty and status is 304; on a TTL revalidation the
    # body is the stored copy and status is 200.
    not_modified: bool = False

    @property
    def was_redirected(self) -> bool:
        return self.final_url is not None and self.final_url != self.url

    @property
    def validators(self) -> Validators:
        return Validators(self.etag, self.last_modified)

    @property
    def server_confirmed(self) -> bool:
        return not self.from_cache


DEV_CACHE_HELP = (
    f"development only: replay any URL from the disk cache forever (also {DEV_CACHE_ENV}=1). "
    "Replayed pages confirm nothing and block delisting."
)


def dev_cache_enabled(flag: bool | None = None) -> bool:
    """An explicit flag wins; otherwise the environment decides."""
    if flag is not None:
        return flag
    return os.environ.get(DEV_CACHE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


class HttpFetcher(Protocol):
    """What callers that only fetch need from an `HttpClient`, so a wrapper that
    counts or limits requests can stand in for one."""
    user_agent: str

    def get(
        self, url: str, *, validators: Validators | None = None, ttl_s: float | None = None,
    ) -> HttpResponse: ...


class HttpClient:
    """GET, plus `post_json` for the one API that mints a read-only token that way."""

    def __init__(
        self,
        *,
        cache_dir: Path,
        rate_limit_per_sec: float = 1.0,
        user_agent: str = USER_AGENT,
        timeout_s: float = 60.0,
        dev_cache: bool | None = None,
    ):
        self.cache_dir = cache_dir
        self.min_interval_s = 1.0 / rate_limit_per_sec if rate_limit_per_sec > 0 else 0.0
        self.user_agent = user_agent
        self.timeout_s = timeout_s
        self.dev_cache = dev_cache_enabled(dev_cache)
        self._last_request_at = 0.0
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, url: str) -> Path:
        return self.cache_dir / f"{hashlib.sha256(url.encode()).hexdigest()}.bin"

    def _meta_path(self, url: str) -> Path:
        return self._cache_path(url).with_suffix(".meta.json")

    def _read_meta(self, url: str) -> dict:
        meta_path = self._meta_path(url)
        return json.loads(meta_path.read_text()) if meta_path.exists() else {}

    def _replay(self, url: str, *, not_modified: bool = False) -> HttpResponse:
        meta = self._read_meta(url)
        return HttpResponse(
            url=url, status=meta.get("status", 200), body=self._cache_path(url).read_bytes(),
            final_url=meta.get("final_url"), content_type=meta.get("content_type"),
            etag=meta.get("etag"), last_modified=meta.get("last_modified"),
            from_cache=not not_modified, not_modified=not_modified,
        )

    def _store(self, url: str, response: HttpResponse) -> None:
        self._cache_path(url).write_bytes(response.body)
        self._meta_path(url).write_text(json.dumps({
            "status": response.status, "final_url": response.final_url,
            "content_type": response.content_type,
            "etag": response.etag, "last_modified": response.last_modified,
        }))

    def invalidate(self, url: str) -> None:
        self._cache_path(url).unlink(missing_ok=True)
        self._meta_path(url).unlink(missing_ok=True)

    def get(
        self, url: str, *, validators: Validators | None = None, ttl_s: float | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        cache_path = self._cache_path(url)
        cached = cache_path.exists()

        if cached and self.dev_cache:
            return self._replay(url)

        ttl_cached = ttl_s is not None and cached
        if ttl_cached and time.time() - cache_path.stat().st_mtime < ttl_s:
            return self._replay(url)

        sent = validators
        if not sent and ttl_cached:
            meta = self._read_meta(url)
            sent = Validators(meta.get("etag"), meta.get("last_modified"))

        wait = self.min_interval_s - (time.monotonic() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)

        req = urllib.request.Request(url, headers={
            "User-Agent": self.user_agent, **(headers or {}), **(sent.headers() if sent else {}),
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                body = resp.read()
                response = HttpResponse(
                    url=url, status=resp.status, body=body, final_url=resp.geturl(),
                    content_type=resp.headers.get("Content-Type"),
                    etag=resp.headers.get("ETag"), last_modified=resp.headers.get("Last-Modified"),
                )
        except urllib.error.HTTPError as e:
            self._last_request_at = time.monotonic()
            if e.code != 304 or not sent:
                raise
            if ttl_cached and not validators:
                os.utime(cache_path)
                return self._replay(url, not_modified=True)
            return HttpResponse(
                url=url, status=304, body=b"", final_url=url, not_modified=True,
                etag=e.headers.get("ETag") if e.headers else None,
                last_modified=e.headers.get("Last-Modified") if e.headers else None,
            )
        self._last_request_at = time.monotonic()

        if self.dev_cache or ttl_s is not None:
            self._store(url, response)
        return response

    def post_json(self, url: str, payload: Mapping[str, object], *, headers: Mapping[str, str] | None = None) -> HttpResponse:
        """Never cached or replayed: the response is a credential."""
        wait = self.min_interval_s - (time.monotonic() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(), method="POST",
            headers={"User-Agent": self.user_agent, "Content-Type": "application/json", **(headers or {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return HttpResponse(
                    url=url, status=resp.status, body=resp.read(), final_url=resp.geturl(),
                    content_type=resp.headers.get("Content-Type"),
                )
        finally:
            self._last_request_at = time.monotonic()
