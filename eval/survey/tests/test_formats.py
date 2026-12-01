"""Pure-logic tests for format detection.

Each case here is a shape actually met during the London survey, not an
invented one, the bot-block interstitial, the byelaws PDF and the
listing-with-two-anchors-per-event all cost a wrong number before they were
handled.
"""

from __future__ import annotations

from eval.survey.formats import (
    SourceFormat, best_format, classify_html, looks_bot_blocked,
    timetable_pdf_hrefs, visible_text_length,
)

_LISTING = """
<html><body><ul>
  <li><a href="/event/1">Coffee Morning</a> <span>23 September 2026</span></li>
  <li><a href="/event/2">Library Story Time</a> <span>24 September 2026</span></li>
  <li><a href="/event/3">Repair Cafe</a> <span>25 September 2026</span></li>
</ul></body></html>
"""

_JSONLD = """
<html><head><script type="application/ld+json">
{"@type": "Event", "name": "Borough Brass Band",
 "startDate": "2026-10-04T19:30:00",
 "location": {"@type": "Place", "name": "Town Hall"}}
</script></head>
<body><h1>Borough Brass Band</h1><p>At the Town Hall on 4 October 2026.</p></body></html>
"""


def test_listing_page_is_listing_html():
    finding = classify_html(_LISTING, "https://example.gov.uk/events")
    assert finding.format is SourceFormat.LISTING_HTML
    assert finding.listing_rows == 3
    assert finding.listing_links == 3


def test_listing_links_deduplicates_two_anchors_pointing_at_one_event():
    # Sutton's real shape: a title anchor and an age-range anchor per event.
    html = """
    <html><body>
      <a href="/event?id=1">Bumps &amp; Babies</a><span>25 September 2026</span>
      <a href="/event?id=1">Ages 0-1</a><span>25 September 2026</span>
      <a href="/event?id=2">Teen Tech Club</a><span>26 September 2026</span>
    </body></html>
    """
    finding = classify_html(html, "https://example.gov.uk/events")
    assert finding.listing_rows == 3
    assert finding.listing_links == 2


def test_jsonld_event_outranks_listing_shape():
    """Both signals present: the cheaper one must win, since a page that
    marks its events up needs no model call to read them."""
    script = _JSONLD[_JSONLD.index("<script"): _JSONLD.index("</script>") + len("</script>")]
    finding = classify_html(_LISTING.replace("<body>", f"<body>{script}"), "https://e.gov.uk/whatson")
    assert finding.jsonld_events == 1
    assert finding.listing_rows >= 2
    assert finding.format is SourceFormat.JSONLD_EVENT


def test_markup_on_a_listing_url_is_still_counted_as_markup():
    """The reason this survey does not measure with `extract.jsonld.extract`:
    its `listing_guard` abstains on any URL matching a listing pattern, and
    `/events` is precisely where a council publishes. Measuring through the
    extractor would report "no JSON-LD" for a site full of it."""
    finding = classify_html(_JSONLD, "https://example.gov.uk/events")
    assert finding.jsonld_events == 1
    assert finding.format is SourceFormat.JSONLD_EVENT
    # ...and the gap to what tier 0 would actually return is recorded, because
    # that gap is our bug rather than the publisher's.
    assert finding.jsonld_usable == 0


def test_ical_href_is_reported_as_a_candidate_not_as_a_verdict():
    html = '<html><body><a href="/events/?ical=1">Subscribe</a><p>x</p></body></html>'
    finding = classify_html(html, "https://example.gov.uk/")
    assert finding.ical_candidates == ("https://example.gov.uk/events/?ical=1",)
    # Only bytes that parse as a calendar earn ICAL; this function does no I/O.
    assert finding.format is not SourceFormat.ICAL


def test_schedule_titled_pdf_counts_but_a_policy_pdf_does_not():
    html = """
    <html><body>
      <a href="/docs/timetable-autumn.pdf">Autumn timetable</a>
      <a href="/docs/byelaws.pdf">Library byelaws</a>
    </body></html>
    """
    assert timetable_pdf_hrefs(html, "https://example.gov.uk/") == [
        "https://example.gov.uk/docs/timetable-autumn.pdf"
    ]


def test_page_whose_only_pdf_is_a_policy_is_not_a_pdf_source():
    # A real false positive: a byelaws PDF made a borough
    # count towards the PDF-timetable total.
    html = (
        "<html><body><a href='/docs/byelaws.pdf'>Library byelaws</a>"
        + "<p>Opening hours and contact details.</p>" * 40
        + "</body></html>"
    )
    assert classify_html(html, "https://example.gov.uk/").format is SourceFormat.NONE


def test_waf_interstitial_is_bot_blocked_not_js_only():
    html = "<html><head><noscript><title>Pardon Our Interruption</title></noscript></head><body></body></html>"
    assert looks_bot_blocked(html)
    assert classify_html(html, "https://example.gov.uk/").format is SourceFormat.BOT_BLOCKED


def test_thin_body_with_no_block_marker_is_js_only():
    html = "<html><body><div id='root'></div><script>app()</script></body></html>"
    assert classify_html(html, "https://example.gov.uk/").format is SourceFormat.JS_ONLY


def test_prose_page_with_no_events_is_none():
    html = "<html><body>" + "<p>Council tax bands and how to pay.</p>" * 40 + "</body></html>"
    assert classify_html(html, "https://example.gov.uk/").format is SourceFormat.NONE


def test_visible_text_length_ignores_script_payload():
    html = "<html><body><script>" + "x" * 5000 + "</script><p>hello</p></body></html>"
    assert visible_text_length(html) == len("hello")


def test_best_format_picks_the_cheapest_available():
    assert best_format([
        SourceFormat.NONE, SourceFormat.LISTING_HTML, SourceFormat.ICAL,
    ]) is SourceFormat.ICAL


def test_best_format_of_nothing_is_unreachable():
    assert best_format([]) is SourceFormat.UNREACHABLE
