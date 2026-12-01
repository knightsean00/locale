# schema

The single definition of the extracted-event shape (pydantic models in `candidate.py`: `EventCandidate`, `Occurrence`, `Abstain`, and the listing and timetable variants). It drives LLM constrained decoding and, through the JSON Schema export, Go and TypeScript codegen. Used by `extract/` and the adapters.

- `candidate.py`: the models and enums.
- `export.py`: writes `packages/schema/event.schema.json`.

Run with `make schema` after changing a model.
