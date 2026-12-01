"""Topic rules, exercised through the shipped YAML so a rule edit that breaks a
known case fails here."""

from __future__ import annotations

import pytest

from locale_pipeline.classify.topics import classify_topics, has_category, parse_rules
from locale_pipeline.schema import Tag


def _tags(title, description="", *, categorised=False):
    return classify_topics(title, description, has_source_category=categorised)


@pytest.mark.parametrize("title", [
    "Startup Networking London | Founders & Investors Meetup",
    "Business Networking for Actors",
    "FREE LIVE WEBINAR: grow your income",
    "Open House London: a free user conference",
])
def test_business_titles_are_networking(title):
    assert Tag.NETWORKING in _tags(title)


@pytest.mark.parametrize("title, description", [
    ("Computer Networking Basics", "Prepare for the CCNA, subnetting and routing."),
    ("Speed Dating London", "Networking and meeting new people."),
    ("Singles Social", "A great way of networking and making friends."),
    ("Networks: The Decisions Behind the Design", ""),
    ("Oneman b2b Plastician", "All night long"),
    ("Pitchfork Festival", ""),
    ("Friday socials", "No speakers or organised networking sessions, just good conversation."),
    ("After work drinks", "Unwind without the awkwardness of a formal networking event."),
    ("Is Time an Illusion?", "In this webinar, we explore clock time."),
    ("Sunday Football", "Pitch is 5-a-side, bring a bib."),
])
def test_lookalikes_are_not_networking(title, description):
    assert Tag.NETWORKING not in _tags(title, description)


def test_description_alone_can_tag_only_with_a_specific_phrase():
    assert Tag.NETWORKING in _tags("Thursday drinks", "A business networking evening in the City.")
    assert Tag.NETWORKING not in _tags("Thursday drinks", "Come and network, meet people.")


def test_words_match_on_boundaries_only():
    assert _tags("Marketing meetup") == []
    assert Tag.WORKSHOP not in _tags("Classic car show")


def test_fallback_tags_apply_only_when_the_source_gave_no_category():
    assert _tags("Salsa Workshop") == [Tag.WORKSHOP]
    assert _tags("Salsa Workshop", categorised=True) == []
    assert Tag.NETWORKING in _tags("Founders Networking", categorised=True)


def test_fallback_rules_are_conservative_about_their_lookalikes():
    assert _tags("WALK and TALK") == []
    assert _tags("First class lounge night") == []
    assert _tags("Stand-up Comedy Night") == [Tag.COMEDY]


def test_only_non_category_tags_count_as_unclassified():
    assert not has_category(["free", "ticketed"])
    assert has_category(["free", "music"])


def test_rules_are_data():
    rules = parse_rules({"rules": [{"tag": "film", "title_any": ["cinema"], "unless": ["drive-in"]}]})
    assert classify_topics("Cinema night", None, has_source_category=False, rules=tuple(rules)) == [Tag.FILM]
    assert classify_topics("Drive-in cinema", None, has_source_category=False, rules=tuple(rules)) == []


@pytest.mark.parametrize("title, tag", [
    ("Seattle Sounders vs. Portland Timbers | MLS soccer", Tag.SPORT),
    ("NYC Pickup Soccer at Chelsea Piers", Tag.SPORT),
    ("Sunday Pickup Basketball - Meetup", Tag.SPORT),
    ("Brooklyn Color Run 5K", Tag.SPORT),
    ("Comedy Cellar Late Show | Comedy Club", Tag.COMEDY),
    ("Wednesday Open Mic Night", Tag.MUSIC),
    ("Seattle Symphony: Beethoven 9", Tag.MUSIC),
    ("Tuesday Trivia Night at The Dead Rabbit", Tag.NIGHTLIFE),
    ("Pub Quiz at the Anchor", Tag.NIGHTLIFE),
    ("Halloween Bar Crawl Chicago", Tag.NIGHTLIFE),
    ("Happy Hour on the Roof", Tag.FOOD_DRINK),
    ("Weekend Brunch and Bottomless Mimosas", Tag.FOOD_DRINK),
    ("Hamilton the Musical", Tag.THEATRE),
    ("Off-Broadway: The Play That Goes Wrong", Tag.THEATRE),
    ("Christmas Panto: Cinderella", Tag.THEATRE),
    ("Brooklyn Flea Market", Tag.MARKET),
    ("Union Square Farmer's Market", Tag.MARKET),
    ("Garage Sale Saturday", Tag.MARKET),
    ("Summer Art Show", Tag.EXHIBITION),
    ("Movie Night in the Park", Tag.FILM),
    ("Toddler Storytime at the Library", Tag.FAMILY),
    ("Beach Clean-up Day", Tag.VOLUNTEERING),
    ("Neighbourhood Association Meeting", Tag.COMMUNITY),
    ("Paint & Sip Night", Tag.WORKSHOP),
    ("Pottery Class for Beginners", Tag.WORKSHOP),
    ("Author Reading and Book Signing", Tag.LITERATURE),
    ("Town Hall with the Mayor", Tag.TALK),
    ("Tech Seminar: Cloud Costs", Tag.WORKSHOP),
])
def test_us_listings_get_their_category(title, tag):
    assert tag in _tags(title)


@pytest.mark.parametrize("title", [
    "Stock Market Basics for Beginners",
    "Fantasy Football Draft Party",
    "Table Football Tournament",
    "Home Theater Setup Tips",
    "Marketing meetup",
])
def test_us_vocabulary_lookalikes_are_not_tagged(title):
    tags = _tags(title)
    assert not ({Tag.MARKET, Tag.THEATRE, Tag.SPORT} & set(tags))


def test_football_and_soccer_both_mean_sport():
    assert _tags("Sunday Football") == [Tag.SPORT]
    assert _tags("Sunday Soccer") == [Tag.SPORT]
    assert _tags("Sunday Soccer", categorised=True) == []


@pytest.mark.parametrize("title", [
    "Volunteering Day at Walthamstow Wetlands",
    "Thames Beach Litter Pick",
    "Conservation Work Party - Hampstead Heath",
    "Tree Planting Day",
    "Food Bank Volunteers Needed",
    "Volunteer Session: Community Garden",
    "River Action Day: Wandle",
    "Park clean-up",
])
def test_volunteering_titles(title):
    assert Tag.VOLUNTEERING in _tags(title)
    assert Tag.VOLUNTEERING in _tags(title, categorised=True)


@pytest.mark.parametrize("title", [
    "Volunteer Park Concert",
    "Clean Bandit live",
    "Volunteer-led heritage tour",
    "Data cleanup workshop",
    "Workday product demo",
    "The Volunteers (band)",
    "Back to the '80s FRIDAY After-work Party!",
])
def test_volunteering_lookalikes_are_not_tagged(title):
    assert Tag.VOLUNTEERING not in _tags(title)
