"""Pure per-page transforms shared by the benchmark and the golden-set
bootstrap: strip boilerplate, detect free tier-0 ground truth, crop to a
token budget, and decide and prepare the listing path. I/O (fetching, the LLM call) is injected by callers so this stays
testable with no network and no model.
"""

from __future__ import annotations

import re

import trafilatura

from locale_pipeline.extract.jsonld import extract as jsonld_extract
from locale_pipeline.extract.listing import (
    ListingItem, extract_listing_items, is_listing_page, render_listing_items_for_prompt,
)
from locale_pipeline.extract.llm import crop_to_window
from locale_pipeline.schema import EventCandidate

_JSONLD_SCRIPT_RE = re.compile(
    r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>.*?</script>",
    re.IGNORECASE | re.DOTALL,
)


def strip_jsonld(html: str) -> str:
    """Remove `<script type="application/ld+json">` blocks so a page's own
    structured data can't leak into what the LLM is shown; required for the
    golden-set bootstrap, where the stripped JSON-LD becomes the label, not
    part of the model's input."""
    return _JSONLD_SCRIPT_RE.sub("", html)


def boilerplate_stripped_text(html: str) -> str:
    return trafilatura.extract(html) or ""


def jsonld_events(html: str, url: str = "") -> list[EventCandidate]:
    """Tier-0 candidates the page already carries and validates, these
    need no model call at all (structured-data-first).
    Reuses `extract.jsonld.extract` rather than re-detecting `Event` markup
    with separate logic, so "has usable JSON-LD" means the same thing here
    as it does in the real pipeline."""
    text = boilerplate_stripped_text(html)
    return [r for r in jsonld_extract(html, url=url, page_text=text) if isinstance(r, EventCandidate)]


def prepare_llm_input(html: str, *, max_chars: int = 4800) -> str:
    """fetch -> strip boilerplate -> crop, the tier-1 detail-page half of
    the pipeline (minus the LLM call itself). Wrong shape
    for a listing page: boilerplate stripping throws titles away and
    keeps whatever surrounding prose survives, use `prepare_listing_input`
    instead once `choose_extraction_path` says `"listing"`."""
    return crop_to_window(boilerplate_stripped_text(html), max_chars=max_chars)


def choose_extraction_path(html: str) -> str:
    """`"listing"` or `"detail"`, decided from page shape (how many
    structural title/date rows the DOM carries), never from the URL."""
    return "listing" if is_listing_page(html) else "detail"


def prepare_listing_input(html: str, url: str = "") -> list[ListingItem]:
    """DOM-structural candidate rows for the tier-1 listing path, the
    listing analogue of `prepare_llm_input`, working from the HTML directly
    rather than `trafilatura`'s flattened prose."""
    return extract_listing_items(html, base_url=url)


def render_listing_prompt_text(items: list[ListingItem]) -> str:
    """Re-exported for callers that only import from `eval.bench.pipeline`
    (the benchmark and the bootstrap already do); avoids a second import
    of `extract.listing` for what is otherwise a one-line wrapper."""
    return render_listing_items_for_prompt(items)
