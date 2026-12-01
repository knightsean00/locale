"""Discovery crawler: finds small businesses that publish events or classes only
on their own website (PLAN.md 5.3.1). Steps 1 and 2 of the pipeline live here.

    seed.py      collects candidate sites into `candidate_site` (organiser links, OSM)
    overpass.py  the OpenStreetMap seed: per-category Overpass queries and parsing
    probe.py     cheap signals per site, at most 5 requests each
    signals.py   pure page analysis and scoring behind the probe
    report.py    review report plus the approvals YAML a human edits
    config.py    domain normalisation, exclusions and the YAML config loaders

Configuration is data under `packages/discovery/`, never city-specific.
"""
