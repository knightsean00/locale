# classify

- `topic_rules.yaml`: rules for the closed topic-tag vocabulary. Each rule has `title_any`, `text_any` and `unless` regex lists, and may apply only to events the source left uncategorised. Read by `locale_pipeline.classify.topics` during `make project`.

Favour precision: a missed tag is better than a wrong one.
