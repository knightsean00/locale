# discovery

Config for the discovery crawler (`src/locale_pipeline/discovery/`).

- `exclude_domains.yaml`: platforms that are not businesses; dropped at seed time.
- `booking_widgets.yaml`: booking platforms the probe recognises (also excluded as candidates).
- `osm_categories.yaml`: OpenStreetMap categories queried for candidate sites.
- `approvals.<city>.yaml`: reviewer decisions per domain (`approve`, `reject`, `ask`). Written and merged by `make discover-report`; re-runs keep existing decisions.
  A domain with a decision here is never changed by the automatic approval rules.
  Email addresses and phone numbers are removed from it and from the report.
