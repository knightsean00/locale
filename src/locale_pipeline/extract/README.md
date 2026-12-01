# extract

Turns fetched content into event candidates (the shapes in `schema/`). Used by adapters that read pages or documents rather than a structured API. Tier 0 is free and deterministic; tier 1 uses a local LLM through an OpenAI-compatible endpoint (`LOCALE_LLM_BASE_URL`, `LOCALE_LLM_MODEL`). Output goes back to the calling adapter, which persists it.

- `jsonld.py`: tier 0, schema.org Event from JSON-LD or microdata.
- `listing.py`: listing-page preprocessing that keeps the title/link/date rows.
- `llm.py`: tier 1 extraction client; `prompts.py` holds versioned prompts.
- `pdf.py`, `vision.py`: PDF text and tables, and the image path for scanned pages.
- `doctype.py`: content-type dispatch from magic bytes.
- `guards.py`: deterministic checks on model and markup output.

Scored offline by `make eval` (see `eval/`). No make target runs it directly.
