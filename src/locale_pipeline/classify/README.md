# classify

Source-agnostic classification applied during projection. Rules are data, so tuning does not need a code change.

- `topics.py`: rule-based topic tags over title and description, using `packages/classify/topic_rules.yaml`.
- `cadence.py`: separates facilities that sell many interchangeable slots per day (collapsed to one card, ranked below one-off events) from distinct performances.

Called by `project/recompute.py` and the adapters that need cadence grouping. No make target; it runs as part of `make project`.
