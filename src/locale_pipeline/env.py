"""Settings from the process environment, falling back to the repo-root `.env`."""

from __future__ import annotations

import os
from pathlib import Path

DOTENV_PATH = Path(__file__).resolve().parents[2] / ".env"


def parse_dotenv(text: str) -> dict[str, str]:
    """KEY=VALUE lines; blank lines and `#` comments skipped, matching quotes stripped, no expansion."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep:
            continue
        name = name.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[name] = value
    return values


def get_setting(key: str, path: Path | None = None) -> str | None:
    """The environment wins over the file; empty values count as unset."""
    value = os.environ.get(key)
    if value:
        return value
    dotenv = path or DOTENV_PATH
    if not dotenv.is_file():
        return None
    return parse_dotenv(dotenv.read_text()).get(key) or None
