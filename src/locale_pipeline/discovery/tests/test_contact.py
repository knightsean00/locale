"""Names and report text lose emails and phone numbers. No network, no DB."""

from __future__ import annotations

import pytest

from locale_pipeline.discovery.config import HostMatcher
from locale_pipeline.discovery.contact import REMOVED, clean_name, scrub_text
from locale_pipeline.discovery.report import Row, render_approvals, render_report
from locale_pipeline.discovery.seed import SeedStats, make_seed, merge_seed, organiser_urls


@pytest.mark.parametrize("name, cleaned", [
    ("first.last@example.org riverside@example.org", None),
    ("info@example.org", None),
    ("Riverside Studio info@example.org", "Riverside Studio"),
    ("Riverside Studio, 020 7946 0000", "Riverside Studio"),
    ("Clay & Co", "Clay & Co"),
    ("B", "B"),
    ("", None),
    (None, None),
])
def test_clean_name(name, cleaned):
    assert clean_name(name) == cleaned


def test_scrub_text_removes_emails_and_phone_numbers_but_not_dates_or_scores():
    text = "mail a.b@example.org or +44 20 7946 0000 or 07700 900123; 2026-10-06 19:30, score 6.5, 03-04-2026"
    assert scrub_text(text) == f"mail {REMOVED} or {REMOVED} or {REMOVED}; 2026-10-06 19:30, score 6.5, 03-04-2026"


def test_scrub_text_leaves_no_at_sign():
    assert scrub_text("Jam @ Soho, New Unity @Upper Street") == "Jam at Soho, New Unity at Upper Street"


def test_an_organiser_name_that_is_only_emails_falls_back_to_the_enclosing_name():
    organizer = {"name": "Venue Ltd", "parentOrganization": {
        "name": "first.last@example.org other@example.org", "url": "http://a.example"}}
    assert organiser_urls(organizer) == [("http://a.example", "Venue Ltd")]
    assert organiser_urls({"name": "first.last@example.org", "url": "http://a.example"}) == [("http://a.example", None)]


def test_a_seeded_site_never_takes_an_email_as_its_name_or_label():
    sites: dict = {}
    merge_seed(
        sites, SeedStats(), HostMatcher([]), origin="organiser_link", name="x@example.org y@example.org",
        seed=make_seed("organiser_link", "dmn:1", "x@example.org", "https://a.example/"),
    )
    site = sites["a.example"]
    assert site.name is None
    assert site.seeds[0]["label"] is None


def _row(name: str) -> Row:
    return Row(
        domain="a.example", name=name, status="probed", score=4.0, widgets=[],
        events_page_url="https://a.example/events/", signals={}, seeds=[], error="call 020 7946 0000",
        robots_allowed=True,
    )


def test_report_and_approvals_never_carry_contact_details():
    rows = [_row("Studio first.last@example.org")]
    for text in (render_report("london", rows, {"probed": 1}), render_approvals("london", rows, {})):
        assert "@" not in text and "7946" not in text
        assert "a.example" in text
