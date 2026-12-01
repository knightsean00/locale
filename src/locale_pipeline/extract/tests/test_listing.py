"""Pure tests for the listing-aware DOM preprocessor.
No network, no model.

Fixtures are real, saved venue pages from `var/cache/bench/pages/`: `jack-studio-theatre-whats-on.html` is the exact page that fed 15
titles as the literal string `"null"` to a boilerplate-stripped model,
because `trafilatura` kept the cookie banner and threw the titles away.
`mousetrap-detail-page.html` is a genuine single-event detail page from the
same corpus, used to check the page-shape decision doesn't fire on it.
"""

from __future__ import annotations

from pathlib import Path

from locale_pipeline.extract.listing import (
    extract_document_links, extract_listing_items, is_listing_page,
    render_listing_items_for_prompt, should_fetch_document,
)

FIXTURES = Path(__file__).parent / "fixtures"
JACK_STUDIO_HTML = (FIXTURES / "jack-studio-theatre-whats-on.html").read_text()
MOUSETRAP_HTML = (FIXTURES / "mousetrap-detail-page.html").read_text()
# Trimmed real Squarespace event list (3 upcoming rows, then 3 under the past list).
SQUARESPACE_HTML = (FIXTURES / "squarespace-eventlist.html").read_text()


def test_extracts_every_row_of_a_real_listing_page():
    items = extract_listing_items(JACK_STUDIO_HTML, base_url="https://brockleyjack.co.uk/whats-on/")
    assert len(items) == 8
    assert items[0].title == "Crime and Punishment"
    assert items[0].href == "https://brockleyjack.co.uk/jackstudio-entry/crime-and-punishment-1/"
    assert items[0].date_text == "15 - 26 September 2026"


def test_titles_are_never_the_literal_string_null():
    # The failure mode being guarded: `trafilatura` stripped these
    # titles to nothing. The DOM preprocessor must not repeat that.
    items = extract_listing_items(JACK_STUDIO_HTML)
    assert all(item.title.strip().casefold() != "null" for item in items)


def test_date_text_does_not_bleed_into_an_adjacent_title():
    # Regression: `.text_content()` concatenates the title "...1984" directly
    # onto the following date-div's text with no separator, corrupting "6 -
    # 10 October 2026" into "19846 - 10 October 2026".
    items = extract_listing_items(JACK_STUDIO_HTML)
    orwell = next(i for i in items if i.title.startswith("ORWELL"))
    assert orwell.date_text == "6 - 10 October 2026"


def test_every_item_pairs_title_with_its_own_date_in_document_order():
    items = extract_listing_items(JACK_STUDIO_HTML)
    expected = [
        ("Crime and Punishment", "15 - 26 September 2026"),
        ("Flock", "29 September - 3 October"),
        ("ORWELL – The Road to 1984", "6 - 10 October 2026"),
        ("Complicité", "20 -31 October 2026"),
        ("Round Lights", "17 - 28 November 2026"),
        ("Jarman", "13 - 16 January 2027"),
        ("Ghost Light", "19 - 23 January 2027"),
        ("Third Class: A Titanic Story", "26 - 30 January 2027"),
    ]
    assert [(i.title, i.date_text) for i in items] == expected


def test_is_listing_page_true_on_a_real_whats_on_page():
    assert is_listing_page(JACK_STUDIO_HTML)


def test_is_listing_page_false_on_a_real_single_event_detail_page():
    assert not is_listing_page(MOUSETRAP_HTML)
    assert extract_listing_items(MOUSETRAP_HTML) == []


def test_extract_listing_items_handles_empty_html():
    assert extract_listing_items("") == []
    assert extract_listing_items("   ") == []


def test_extract_listing_items_ignores_nav_and_bare_links():
    html = """
    <html><body>
      <nav><a href="/">Home</a> <a href="/tickets">Tickets</a></nav>
      <article>
        <a href="/e/gig-1">Winter Gig</a>
        <span>24 October 2026</span>
      </article>
    </body></html>
    """
    items = extract_listing_items(html)
    assert [i.title for i in items] == ["Winter Gig"]


def test_render_listing_items_for_prompt_keeps_fields_labelled_and_separate():
    items = extract_listing_items(JACK_STUDIO_HTML)[:2]
    rendered = render_listing_items_for_prompt(items)
    assert "1. title: Crime and Punishment" in rendered
    assert "date: 15 - 26 September 2026" in rendered
    assert "url: https://brockleyjack.co.uk/jackstudio-entry/crime-and-punishment-1/" in rendered
    assert "2. title: Flock" in rendered


# --- extract_document_links / should_fetch_document ----------------------

_LEISURE_CENTRE_HTML = """
<html><body>
  <nav><a href="/">Home</a> <a href="/contact">Contact</a></nav>
  <main>
    <a href="/downloads/timetable-autumn.pdf">Download our Timetable</a>
    <a href="/whats-on">What's On</a>
    <a href="/downloads/menu.pdf">Cafe Menu</a>
    <a href="/download?id=42">Group Exercise Schedule</a>
    <a href="/about">About Us</a>
  </main>
</body></html>
"""


def test_extract_document_links_surfaces_pdf_hrefs():
    links = extract_document_links(_LEISURE_CENTRE_HTML, base_url="https://fcc.example/")
    hrefs = {l.href for l in links}
    assert "https://fcc.example/downloads/timetable-autumn.pdf" in hrefs
    assert "https://fcc.example/downloads/menu.pdf" in hrefs


def test_extract_document_links_surfaces_schedule_text_with_no_pdf_extension():
    links = extract_document_links(_LEISURE_CENTRE_HTML, base_url="https://fcc.example/")
    texts = {l.text for l in links}
    assert "Group Exercise Schedule" in texts


def test_extract_document_links_ignores_unrelated_links():
    links = extract_document_links(_LEISURE_CENTRE_HTML, base_url="https://fcc.example/")
    texts = {l.text for l in links}
    assert "About Us" not in texts
    assert "Contact" not in texts
    assert "Home" not in texts


def test_extract_document_links_surfaces_whats_on_by_text_even_with_no_pdf_extension():
    # "what's on" is explicitly in the schedule vocabulary,
    # surfaced as a candidate even though this particular link has no `.pdf`
    # extension; gating (not surfacing) is what keeps it from being fetched
    # unconditionally.
    links = extract_document_links(_LEISURE_CENTRE_HTML, base_url="https://fcc.example/")
    texts = {l.text for l in links}
    assert "What's On" in texts


def test_should_fetch_document_true_for_a_schedule_shaped_link_even_with_events_already_found():
    link = next(l for l in extract_document_links(_LEISURE_CENTRE_HTML) if "menu" not in l.href)
    assert should_fetch_document(link, html_yielded_events=True)


def test_should_fetch_document_false_for_a_generic_pdf_when_html_already_has_events():
    menu_link = next(l for l in extract_document_links(_LEISURE_CENTRE_HTML) if "menu" in l.href)
    assert not should_fetch_document(menu_link, html_yielded_events=True)


def test_should_fetch_document_true_for_a_generic_pdf_when_html_found_nothing():
    # Nothing to lose by trying, per the stated gating rule.
    menu_link = next(l for l in extract_document_links(_LEISURE_CENTRE_HTML) if "menu" in l.href)
    assert should_fetch_document(menu_link, html_yielded_events=False)


def test_squarespace_past_rows_are_dropped_and_upcoming_rows_keep_titles():
    items = extract_listing_items(SQUARESPACE_HTML, base_url="https://www.theroxy.co.uk/events")
    titles = [i.title for i in items]
    assert titles == [
        "DAFT PHUNK - A DISCO AND HOUSE AFTERNOON PARTY FOR OVER 30S",
        "DON\u2019T YOU WANT ME BABY?", "RNB Chess Club",
    ]
    assert not {"THE KEY CLUB", "ECHO X RADIO CLUB"} & set(titles)
    assert not any("NEON NIGHTS" in t for t in titles)
    # export links and category filters are not rows
    assert not {"(map)", "Google Calendar", "ICS", "View Event \u2192"} & set(titles)
    assert all("?category=" not in (i.href or "") for i in items)


def test_squarespace_upcoming_rows_reach_the_prompt_with_their_date():
    prompt = render_listing_items_for_prompt(
        extract_listing_items(SQUARESPACE_HTML, base_url="https://www.theroxy.co.uk/events")
    )
    assert "title: RNB Chess Club\n   date: 24 November 2026" in prompt
    assert "THE KEY CLUB" not in prompt


def test_past_marker_must_be_explicit():
    html = (
        '<div><div class="tribe-events-past"><a href="/a">Old Show</a> 1 May 2020</div>'
        '<div class="event"><a href="/b">Gig Night</a> 2 May 2030</div>'
        '<div class="event past-tense"><a href="/c">Third Show</a> 3 May 2030</div></div>'
    )
    assert [i.title for i in extract_listing_items(html)] == ["Gig Night", "Third Show"]


def test_squarespace_row_date_comes_from_the_datetime_attribute():
    html = (
        '<article class="eventlist-event eventlist-event--upcoming"><h1><a href="/e">Sunday Gathering</a></h1>'
        '<time class="event-date" datetime="2026-11-22">Sunday, November 22, 2026</time>'
        + "<p>text </p>" * 100 + "</article>"
    )
    assert [(i.title, i.date_text) for i in extract_listing_items(html)] == [("Sunday Gathering", "22 November 2026")]
