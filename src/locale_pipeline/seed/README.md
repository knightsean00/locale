# seed

One-off and periodic steps that put reference data in Postgres before or between harvests. Geocoding happens here, never in projection. All Nominatim traffic goes through one rate-limited, cached client. A place that cannot be pinned down is refused, not guessed.

- `city.py`: seed `city` from OpenStreetMap (`make seed-city CITY=<slug>`; facts in `packages/cities/<slug>.yaml`, or CLI args).
- `cim.py`: seed `venue` from the GLA Cultural Infrastructure Map (`make seed-venues`).
- `osm_venues.py`: seed `venue` for a city from OpenStreetMap, one Overpass query per category in the city's boundary (`make seed-venues-osm CITY=<slug>`). Keyed by OSM element id, so a re-run refreshes rather than duplicates; a feature that matches an existing venue nearby is skipped. `harvest-all` runs it only when the city's OSM venues are older than `OSM_MAX_AGE_DAYS` (30).
- `source_venues.py`: venues from sources that state a venue name and a precise point (`make seed-venues-from-sources CITY=<slug>`). A source opts in with `venue_coordinates_trusted: true` in its yaml (default false); only rows stamped with the city are read, and a venue is created only where `match_venue` finds none (`geocode_source = 'source:<slug>'`). Run it after the OSM and curated seeds so they win, and before `project`, which never creates venues.
- `venue_duplicates.py`: prints near-identical venue names within 150 m in a city; merges nothing. Runs at the end of `seed-venues-from-sources`.
- `venues.py`: venues named by curated timetable documents (`make seed-document-venues`).
- `crawl_venues.py`: venues for crawled events with no coordinate (`make seed-crawl-venues`).
- `coordinate_audit.py`: records wrong source-stated venue coordinates (`make audit-venue-coordinates`).
- `nominatim.py`: the shared Nominatim client.

Run `seed-city` first; `project/` consumes the venues. Every step here is scoped to one city and never edits another city's rows. `venue_ident_uix` is per city: one row per city, normalised name and postcode, so a second same-named venue with no postcode in the same city is skipped and reported as a name collision.
