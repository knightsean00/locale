# eval

Offline measurement for the extractor and source surveys. Not part of the production pipeline; it reuses `locale_pipeline` and its polite HTTP client.

- `harness/`: scores the extractor against the golden set (`make eval`). Only hand labels can fail the run.
- `golden/`: labelled pages and `labels.jsonl` (see its README).
- `bench/`: throughput benchmark for the local LLM (`make bench`), document-path benchmark, and golden-label bootstrap from JSON-LD (`make golden-bootstrap`). Reports go to `bench/reports/`.
- `survey/`: one polite pass over a city's community sources and aggregated format counts. City inputs are YAML in `survey/cities/`, results in `survey/reports/`. Run `uv run python -m eval.survey.probe --city <slug>`.
