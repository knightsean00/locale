"""Regression test for a real crash found running `eval.bench.golden_bootstrap`
against a live venue sample: some hosts 200 an empty body, which made `lxml` raise
`ParserError("Document is empty")` instead of `extract` reporting no markup."""

from __future__ import annotations

from locale_pipeline.extract.jsonld import extract
from locale_pipeline.schema import EventCandidate


def test_extract_empty_html_returns_no_results_instead_of_raising():
    assert extract("") == []
    assert extract("   \n  ") == []


def test_extract_malformed_jsonld_returns_no_results_instead_of_raising():
    # Seen when running the bootstrap against live venue sites: extruct
    # propagates a bare json.JSONDecodeError on invalid JSON inside the
    # <script> block rather than skipping it.
    html = (
        '<html><head><script type="application/ld+json">'
        "{not: valid json,,,"
        "</script></head><body>x</body></html>"
    )
    assert extract(html, url="https://example.com") == []


def test_extract_finds_a_validated_event_from_jsonld():
    html = (
        '<html><head><script type="application/ld+json">'
        '{"@type":"MusicEvent","name":"Test Gig","startDate":"2026-10-24T19:45:00",'
        '"location":{"@type":"Place","name":"Test Venue"}}'
        "</script></head><body>Test Gig</body></html>"
    )
    results = extract(html, url="https://example.com/event")
    assert len(results) == 1
    assert results[0].title == "Test Gig"


def test_a_long_description_is_truncated_rather_than_losing_the_event():
    """A very long blurb must not cost the event: pydantic's `max_length`
    would otherwise reject the entire candidate (title, date, venue,
    coordinate and all)."""
    from locale_pipeline.extract.jsonld import DESCRIPTION_MAX_CHARS

    html = (
        '<html><head><script type="application/ld+json">'
        '{"@type":"MusicEvent","name":"Long Blurb Gig","startDate":"2026-10-24T19:45:00",'
        '"description":"' + "x" * 9000 + '"}'
        "</script></head><body>x</body></html>"
    )
    results = extract(html, url="https://example.com/event")
    assert len(results) == 1
    assert len(results[0].description) == DESCRIPTION_MAX_CHARS


def test_the_truncation_limit_matches_the_schema_it_is_protecting():
    # If EventCandidate.description's max_length moves, this constant must too,
    # or events start being dropped again for the same reason.
    from annotated_types import MaxLen

    from locale_pipeline.extract.jsonld import DESCRIPTION_MAX_CHARS
    from locale_pipeline.schema import EventCandidate

    limits = [
        m.max_length for m in EventCandidate.model_fields["description"].metadata
        if isinstance(m, MaxLen)
    ]
    assert limits == [DESCRIPTION_MAX_CHARS]


def _currency_of(offers: str, top: str = "") -> str | None:
    html = (
        '<html><head><script type="application/ld+json">'
        '{"@type":"MusicEvent","name":"Test Gig","startDate":"2026-10-24T19:45:00",'
        f'{top}"location":{{"@type":"Place","name":"Test Venue"}},"offers":{offers}}}'
        "</script></head><body>Test Gig</body></html>"
    )
    (result,) = extract(html, url="https://example.com/event")
    return result.currency


def test_currency_is_read_from_the_offers_when_not_at_the_top_level():
    assert _currency_of('{"@type":"AggregateOffer","lowPrice":"20","priceCurrency":"EUR"}') == "EUR"
    assert _currency_of('[{"price":"5"},{"price":"7","priceCurrency":"USD"}]') == "USD"


def test_top_level_currency_wins_and_no_currency_stays_unstated():
    assert _currency_of('{"price":"5","priceCurrency":"EUR"}', top='"priceCurrency":"USD",') == "USD"
    assert _currency_of('{"price":"5"}') is None


def test_a_published_lowercase_currency_is_uppercased():
    assert _currency_of('{"price":"5","priceCurrency":"usd"}') == "USD"


def _mode_of(location: str, mode: str = "") -> str:
    html = (
        '<html><head><script type="application/ld+json">'
        '{"@type":"Event","name":"Test Gig","startDate":"2026-10-24T19:45:00",'
        f'"url":"https://example.com/e",{mode}"location":{location}}}'
        "</script></head><body>Test Gig</body></html>"
    )
    (result,) = extract(html, url="https://example.com/event")
    assert isinstance(result, EventCandidate)
    return result.attendance_mode.value


def test_online_mode_is_read_with_or_without_a_virtual_location_url():
    online = '"eventAttendanceMode":"https://schema.org/OnlineEventAttendanceMode",'
    assert _mode_of('{"@type":"VirtualLocation","url":"https://zoom.example/1"}', online) == "online"
    assert _mode_of('{"@type":"VirtualLocation"}', online) == "online"


def test_a_virtual_only_location_is_online_even_without_a_stated_mode():
    assert _mode_of('{"@type":"VirtualLocation","url":"https://zoom.example/1"}') == "online"


def test_a_hybrid_with_a_physical_place_is_not_online():
    both = '[{"@type":"Place","name":"Hall"},{"@type":"VirtualLocation","url":"https://zoom.example/1"}]'
    assert _mode_of(both) == "mixed"
    assert _mode_of('{"@type":"Place","name":"Hall"}') == "offline"


def test_html_entities_in_the_title_are_decoded():
    # The Events Calendar (WordPress) emits `&#8211;` inside JSON-LD strings.
    html = (
        '<html><head><script type="application/ld+json">'
        '{"@type":"Event","name":"Dollis Brook &#8211; River Restoration","startDate":"2026-10-24T10:00:00"}'
        "</script></head><body>x</body></html>"
    )
    (result,) = extract(html, url="https://example.com/event")
    assert isinstance(result, EventCandidate)
    assert result.title == "Dollis Brook – River Restoration"
