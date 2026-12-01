# sources

Declarative per-source config, one `<slug>.yaml` per source (a few cover a family, such as `ical-venues.yaml` and `community-timetables.yaml`). Loaded by `locale_pipeline.adapters.config` and upserted into the `source` table before a harvest. Fields mirror the `source` table (slug, name, tier, method, ToS status, attribution); anything adapter-specific goes under extra keys.

Two keys are not `source` columns and are read by the loader: `cities` (the city slugs the source serves; required on every enabled source) and `harvest_target` (the Makefile target `harvest-all` runs for it). A source with a per-city token map (`crawl.city_url_tokens`, `graphql.city_slug_tokens`) or per-document `city_slug`s must list exactly those cities, so the two cannot drift; the loader refuses a mismatch. Adding a city to a source is adding it to `cities:` once its tokens or documents cover it, that is the per-city rollout gate.

Optional `delist_after_runs` (default 3) and `delist_after_days` (default 7) tune the age rule (`adapters/aging.py`): at the end of a harvest, a live row not confirmed by that many finished, non-empty runs for its city, and last confirmed longer ago than that many days, is delisted. It is skipped when the latest run confirmed under half the recent median.

`discovered/` holds one file per approved small-business site, written by `make discover-export` with `cities: [<slug>]` of the city it was exported for. `make harvest-discovered CITY=x` runs only the files tagged for `x`.

Adding a source: add its YAML here, then its adapter (see `src/locale_pipeline/adapters/README.md`). `harvest_target` + `harvest_module` make `make harvest-<name>` work (one `harvest-%` rule serves them all), `harvest_options` lists the make variables its CLI takes, `linker` says which projection linker reads its rows (`project.run` refuses an enabled source without one), and `readme_kind` / `readme_terms` give its row in the README table (`make readme-sources`). A discovered-site file under `discovered/` is a crawl source with no extra keys.
