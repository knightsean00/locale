"""Write the JSON Schema consumed by Go/TS codegen.

    uv run python -m locale_pipeline.schema.export
"""

from __future__ import annotations

import json
from pathlib import Path

from locale_pipeline.schema.candidate import llm_json_schema

OUT = Path(__file__).resolve().parents[3] / "packages" / "schema" / "event.schema.json"


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(llm_json_schema(), indent=2, sort_keys=True) + "\n")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
