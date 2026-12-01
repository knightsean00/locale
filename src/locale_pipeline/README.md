# locale_pipeline

The Python pipeline behind Locale: it turns what sources publish into `event` and `event_occurrence` rows that the read API and map serve. Everything is per city and driven by data (config under `packages/`, rows in Postgres), with no city hardcoded in code.

Stage order: harvest (adapters) -> extract -> parse / expand -> classify -> project -> dedup. Adapters persist raw observations as `source_event`; `project` links and rebuilds `event`; `dedup` records duplicate candidates for review.

- [adapters/](adapters/README.md): one module per source; fetch and write `source_event`.
- [extract/](extract/README.md): turn pages, PDFs and images into event candidates.
- [parse/](parse/README.md): deterministic date and weekday/time parsing.
- [expand/](expand/README.md): bounded recurrence-rule expansion into occurrences.
- [classify/](classify/README.md): topic tags and cadence (facility vs. one-off).
- [project/](project/README.md): `source_event` -> `event` + `event_occurrence`.
- [dedup/](dedup/README.md): shadow-mode duplicate detection.
- [seed/](seed/README.md): city and venue seeding, coordinate audit.
- [discovery/](discovery/README.md): find small businesses that publish events on their own site.
- [schema/](schema/README.md): the extracted-event model and its JSON Schema export.

`make refresh` runs `project` then `dedup`. Per-source harvest targets are in the root `Makefile`; `make harvest-all CITY=<slug>` runs the ones whose source serves that city (`cities:` in `packages/sources`, see `adapters/cities.py`) in parallel with per-target logs, then the venue steps and `refresh`. Run one city at a time (`make harvest-cities`, `var/harvest.lock`).

Tests live beside the code (`uv run pytest`). `make typecheck` runs ty against `ty-baseline.txt`; new code must not add diagnostics.
