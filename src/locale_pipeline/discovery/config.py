"""Domain normalisation, the exclusion list and the YAML config loaders.

A candidate is identified by its domain: lowercase host, no `www.`, no port.
Exclusions are domains that are platforms rather than businesses (ticketing,
social, link-in-bio, shorteners, and the booking platforms themselves).
"""

from __future__ import annotations

import ipaddress
import re
import urllib.parse
from pathlib import Path
from typing import Iterable

import yaml

from locale_pipeline.adapters.ical.discover import normalize_website

CONFIG_DIR = Path("packages/discovery")


def _site_url(url: str | None) -> str | None:
    try:
        return normalize_website(url)
    except ValueError:  # urllib rejects some junk, e.g. a stray "[", outright
        return None


def normalise_domain(url: str | None) -> str | None:
    """None for anything that is not a fetchable http(s) site on a real
    hostname (IP literals and `localhost` included)."""
    clean = _site_url(url)
    if clean is None:
        return None
    host = urllib.parse.urlsplit(clean).hostname
    if not host:
        return None
    host = host.lower().rstrip(".").removeprefix("www.")
    if "." not in host or host.endswith(".local"):
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return None


def homepage_of(url: str) -> str | None:
    """The site root for any URL on the site, or None if it is not a site."""
    clean = _site_url(url)
    if clean is None or normalise_domain(clean) is None:
        return None
    parts = urllib.parse.urlsplit(clean)
    return f"{parts.scheme}://{parts.netloc}/"


def _host_regex(pattern: str) -> re.Pattern[str]:
    """`name` matches the name and its subdomains; a trailing `.*` matches any suffix."""
    if pattern.endswith(".*"):
        return re.compile(rf"(^|\.){re.escape(pattern[:-2])}\.[a-z.]+$")
    return re.compile(rf"(^|\.){re.escape(pattern)}$")


class HostMatcher:
    def __init__(self, patterns: Iterable[str]):
        self._regexes = [_host_regex(p) for p in patterns]

    def matches(self, host: str) -> bool:
        return any(r.search(host) for r in self._regexes)


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def load_widgets(config_dir: Path = CONFIG_DIR) -> dict[str, HostMatcher]:
    raw = _load(config_dir / "booking_widgets.yaml")["widgets"]
    return {name: HostMatcher(hosts) for name, hosts in raw.items()}


def load_exclusions(config_dir: Path = CONFIG_DIR) -> HostMatcher:
    """The exclusion file plus every booking platform's hosts."""
    patterns = list(_load(config_dir / "exclude_domains.yaml")["domains"])
    for hosts in _load(config_dir / "booking_widgets.yaml")["widgets"].values():
        patterns.extend(hosts)
    return HostMatcher(patterns)


def load_osm_categories(config_dir: Path = CONFIG_DIR) -> list[str]:
    return list(_load(config_dir / "osm_categories.yaml")["categories"])

