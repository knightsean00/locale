# discovery

Finds small businesses that publish events or classes only on their own website, as candidates for new sources. A human reviews the borderline results; only approved sites are crawled. Configuration is data in `packages/discovery/`.

Steps:
- seed: collect candidate sites into `candidate_site` from organiser links in `source_event` and from OpenStreetMap (`seed.py`, `overpass.py`).
- probe: cheap signals per site (JSON-LD, calendar feeds, booking widgets, event-ish links), robots.txt first and a small request budget (`probe.py`, `signals.py`).
- report: markdown report by score band and an approvals YAML to edit (`report.py`).
- approval: reviewer decisions in the approvals YAML are applied back to `candidate_site` on the next report run, as manual decisions that always win.
- trial: read the chosen events page (an .ics link first, at most 3 pages) and extract future events by iCal, JSON-LD, else the local model, with year-less dates resolved to their next occurrence and marked (`trial.py`, `trial_extract.py`). Needs the local model only for sites without structured data; without it those are recorded `llm_unavailable`. Trial events are stored in `candidate_trial_event`, never as `source_event`.
- primary-source test: each trial event is scored against held events with the dedup scorer; one that matches nothing is primary-only (`primary.py`).
- auto-approval: approve when robots.txt allows, there are future events and at least one is primary-only; park sites with no events; leave borderline sites (all events matched, few or low-confidence model events) for a human; flag a seeded sample of approvals for spot-check (`approve.py`).
- export: write a `packages/sources/discovered/<slug>.yaml` per approved site, in the `crawl.mode` its trial read it by (`jsonld`, `ics` or `llm_listing`), with `tos_status: grey` (`export.py`). Each file carries `cities: [<slug>]`, and `make harvest-discovered` runs only the files tagged for its `CITY`. Existing files are never overwritten, so a reviewer's edits survive (only the city tag is edited in place: a file approved for another city gains this one); a site that is no longer approved has its file set to `enabled: false`, and the next harvest delists its rows, unless the file also serves another city, when it is left enabled and reported. `scripts/tag_discovered_cities.py` tags files exported before the tag existed.
- harvest: `adapters/crawl/generic.py` reads each generated entry in its mode and stores `source_event` rows that `project` links like any crawl source. `ics` uses the iCal adapter's occurrence builder and row identity; `llm_listing` reuses the trial's `read_listing` (listing guards, year inference and its cutoff, a printed time when there is one, else date-only), skips a page whose bytes are unchanged, and with the model unreachable leaves the page unread and delists nothing. Events with no venue of their own take the site's name and point.

Names and report text never keep email addresses or phone numbers (`contact.py`); `seed.py` also cleans rows already stored.

`config.py` holds domain normalisation and the YAML loaders. Run with `make discover-seed`, `make discover-probe`, `make discover-trial`, `make discover-approve`, `make discover-export`, `make harvest-discovered`, `make discover-report` (`CITY`, `LIMIT`, `DOMAIN`, `MIN_SCORE` options).
