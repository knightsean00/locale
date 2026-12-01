"""Keep personal contact details out of what discovery stores and prints.

Organiser name fields on event pages are free text and sometimes hold a person's
email address; none of that belongs in `candidate_site`, the review report or
the approvals file.
"""

from __future__ import annotations

import re

EMAIL_RE = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
# A leading + or 0, then digits with spaces, dots, dashes or brackets between;
# `_is_phone` also needs 10 or more digits so dates and prices are left alone.
_PHONE_RE = re.compile(r"(?<![\w./:-])(?:\+\d|0\d)[\d ().-]{7,}\d")
_MIN_PHONE_DIGITS = 10
_AT_RE = re.compile(r"\s*@\s*")
REMOVED = "[removed]"


def _is_phone(match: re.Match[str]) -> bool:
    return sum(c.isdigit() for c in match.group()) >= _MIN_PHONE_DIGITS


def scrub_text(text: str) -> str:
    """`text` with every email address and phone number replaced by a marker. A
    remaining "@" ("Jam @ Soho") is written "at", so output holds none."""
    text = EMAIL_RE.sub(REMOVED, text)
    text = _AT_RE.sub(" at ", text)
    return _PHONE_RE.sub(lambda m: REMOVED if _is_phone(m) else m.group(), text)


def clean_name(name: str | None) -> str | None:
    """A business name with any email or phone number cut out, or None when
    nothing readable is left."""
    if not name:
        return None
    text = EMAIL_RE.sub(" ", name)
    text = _PHONE_RE.sub(lambda m: " " if _is_phone(m) else m.group(), text)
    text = " ".join(text.split()).strip(" ,;:|-/")
    return text if sum(c.isalnum() for c in text) >= 1 else None
