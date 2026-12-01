"""Pure-logic tests for OpenActive discovery: no network, no DB.

Fixtures mirror the shapes of
data-catalog-collection.jsonld, openactive.io/data-catalogs/singular.jsonld
and better-admin.org.uk/api/openactive/better (see catalogue.py docstring).
"""

from __future__ import annotations

import json

from locale_pipeline.adapters.openactive.catalogue import (
    extract_dataset_jsonld,
    parse_catalog_collection,
    parse_dataset_feeds,
    parse_sub_catalogue,
)


def test_parse_catalog_collection_reads_has_part():
    payload = {
        "hasPart": [
            "https://opendata.leisurecloud.live/api/datacatalog",
            "https://openactive.io/data-catalogs/singular.jsonld",
        ],
    }
    assert parse_catalog_collection(payload) == [
        "https://opendata.leisurecloud.live/api/datacatalog",
        "https://openactive.io/data-catalogs/singular.jsonld",
    ]


def test_parse_catalog_collection_ignores_non_string_parts():
    assert parse_catalog_collection({"hasPart": [{"weird": "shape"}, "https://x"]}) == ["https://x"]


def test_parse_sub_catalogue_reads_dataset_urls():
    payload = {"dataset": ["https://better-admin.org.uk/api/openactive/better", "https://data.bookwhen.com/"]}
    assert parse_sub_catalogue(payload) == [
        "https://better-admin.org.uk/api/openactive/better",
        "https://data.bookwhen.com/",
    ]


def test_parse_sub_catalogue_missing_dataset_key_returns_empty():
    assert parse_sub_catalogue({}) == []


def _dataset_site_html(dataset_jsonld: dict) -> str:
    return f"""
    <html><head>
    <script type="application/ld+json">{json.dumps(dataset_jsonld)}</script>
    </head><body>Some publisher landing page copy.</body></html>
    """


_BETTER_DATASET = {
    "@type": "Dataset",
    "@context": "https://schema.org/",
    "name": "Better",
    "distribution": [
        {"@type": "DataDownload", "additionalType": "https://openactive.io/SessionSeries",
         "contentUrl": "https://better-admin.org.uk/api/openactive/better/session-series"},
        {"@type": "DataDownload", "additionalType": "https://openactive.io/ScheduledSession",
         "contentUrl": "https://better-admin.org.uk/api/openactive/better/scheduled-sessions"},
        {"@type": "DataDownload", "additionalType": "https://openactive.io/FacilityUse",
         "contentUrl": "https://better-admin.org.uk/api/openactive/better/facility-uses"},
        {"@type": "DataDownload", "additionalType": "https://openactive.io/Slot",
         "contentUrl": "https://better-admin.org.uk/api/openactive/better/slots"},
    ],
}


def test_extract_dataset_jsonld_finds_the_dataset_script():
    dataset = extract_dataset_jsonld(_dataset_site_html(_BETTER_DATASET))
    assert dataset is not None
    assert dataset["name"] == "Better"


def test_extract_dataset_jsonld_returns_none_when_absent():
    assert extract_dataset_jsonld("<html><body>no markup here</body></html>") is None


def test_extract_dataset_jsonld_skips_non_dataset_scripts():
    html = """
    <script type="application/ld+json">{"@type": "Organization", "name": "Not a dataset"}</script>
    <script type="application/ld+json">{"@type": "Dataset", "name": "Real one"}</script>
    """
    dataset = extract_dataset_jsonld(html)
    assert dataset is not None
    assert dataset["name"] == "Real one"


def test_parse_dataset_feeds_reads_four_feeds():
    feeds = parse_dataset_feeds(_BETTER_DATASET)

    assert [f.feed_type.rsplit("/", 1)[-1] for f in feeds] == [
        "SessionSeries", "ScheduledSession", "FacilityUse", "Slot",
    ]
    assert feeds[0].content_url == "https://better-admin.org.uk/api/openactive/better/session-series"


def test_parse_dataset_feeds_skips_entries_missing_a_content_url():
    dataset = {"distribution": [{"additionalType": "https://openactive.io/SessionSeries"}]}
    assert parse_dataset_feeds(dataset) == []
