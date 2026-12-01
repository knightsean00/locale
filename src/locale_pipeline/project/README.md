# project

Stage 1: the projection from `source_event` observations to `event` and `event_occurrence`. It links observations that are provably the same event (exact source ids), then rebuilds each touched event from its linked observations and any `event_override`. It does no network I/O and is safe to re-run. Fed by the adapters; consumed by `dedup/` and the read API.

- `run.py`: CLI entry point (`--dry-run` rolls back).
- `link.py`: per-source linking into `event_source_link`; `crawl_link.py` is the shared linker for crawl sources.
- `recompute.py`: rebuilds one event (field precedence, corroboration, occurrences).
- `venue_match.py`: venue resolution from coordinates; `coordinate_correction.py` applies results of `seed/coordinate_audit.py`.

Every step is scoped to the run's city (source rows by `source_event.city_id`, iCal by venue city, withdrawal by any observation of the event having that city_id); orphan deletion is the one global step, and it only removes events nothing links to.

Run with `make project` (`DRY_RUN=1` to roll back) after harvests.
