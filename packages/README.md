# packages

Data and shared definitions consumed by the pipeline, API and web app. Configuration lives here, not in code.

- [sources/](sources/README.md): one YAML per data source.
- [classify/](classify/README.md): topic tagging rules.
- [discovery/](discovery/README.md): discovery crawler config and reviewer approvals.
- [schema/](schema/README.md): generated JSON Schema for the event shape.
- `dedup.yaml`: dedup scoring and blocking tunables, loaded by `locale_pipeline.dedup.policy`.
