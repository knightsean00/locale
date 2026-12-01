"""Rule-based topic tags over an event's title and description.

The rules live in `packages/classify/topic_rules.yaml`, not in code: they are
vocabulary, and tuning them should not need a release. Each rule names one tag
of the closed vocabulary and three pattern lists:

  - `title_any`: fires on a match in the title alone
  - `text_any`: fires on a match in the title or the description
  - `unless`: vetoes the rule when it matches the title or the description

Patterns are case-insensitive regular expressions, wrapped so they only match
on word boundaries ("networking" does not fire inside another word). A rule
with `only_if_untagged: true` is a fallback: it applies only when the source
supplied no category tag of its own.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from locale_pipeline.schema import Tag

DEFAULT_RULES_PATH = Path("packages/classify/topic_rules.yaml")


# Tags that are not categories (format, audience, accessibility kinds in the
# `tag` table); a source supplying only these has not categorised the event.
NON_CATEGORY_TAGS = frozenset({
    Tag.FREE, Tag.OUTDOOR, Tag.DROP_IN, Tag.TICKETED, Tag.WHEELCHAIR, Tag.OVER_18, Tag.ALL_AGES,
})


def has_category(slugs: Iterable[str]) -> bool:
    return any(slug not in NON_CATEGORY_TAGS for slug in slugs)


@dataclass(frozen=True)
class TopicRule:
    tag: Tag
    title_any: tuple[re.Pattern[str], ...]
    text_any: tuple[re.Pattern[str], ...]
    unless: tuple[re.Pattern[str], ...]
    only_if_untagged: bool = False

    def matches(self, title: str, description: str) -> bool:
        text = f"{title}\n{description}"
        if any(p.search(text) for p in self.unless):
            return False
        return any(p.search(title) for p in self.title_any) or any(p.search(text) for p in self.text_any)


def _compile(patterns: list[str] | None) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(rf"\b(?:{p})\b", re.IGNORECASE) for p in patterns or [])


def parse_rules(doc: dict) -> list[TopicRule]:
    rules = []
    for entry in doc.get("rules") or []:
        rules.append(TopicRule(
            tag=Tag(entry["tag"]),
            title_any=_compile(entry.get("title_any")),
            text_any=_compile(entry.get("text_any")),
            unless=_compile(entry.get("unless")),
            only_if_untagged=bool(entry.get("only_if_untagged", False)),
        ))
    return rules


@lru_cache(maxsize=None)
def load_rules(path: Path = DEFAULT_RULES_PATH) -> tuple[TopicRule, ...]:
    return tuple(parse_rules(yaml.safe_load(path.read_text())))


def classify_topics(
    title: str | None, description: str | None, *, has_source_category: bool,
    rules: tuple[TopicRule, ...] | None = None,
) -> list[Tag]:
    """Tags whose rules match, in rule order, without repeats."""
    rules = load_rules() if rules is None else rules
    title, description = title or "", description or ""
    tags: list[Tag] = []
    for rule in rules:
        if rule.tag in tags or (rule.only_if_untagged and has_source_category):
            continue
        if rule.matches(title, description):
            tags.append(rule.tag)
    return tags
