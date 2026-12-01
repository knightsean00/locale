"""Tag every discovered-site file that has no `cities:` with one city.

For files exported before they carried the tag: they all belong to the one city
that was exported then. Files that already have a `cities:` are left alone.

    uv run python scripts/tag_discovered_cities.py --city-slug london
"""

from __future__ import annotations

import argparse
from pathlib import Path

from locale_pipeline.discovery.export import OUT_DIR, cities_of, tag_city


def tag_untagged(directory: Path, city_slug: str) -> list[Path]:
    tagged = []
    for path in sorted(directory.glob("*.yaml")):
        text = path.read_text()
        if not cities_of(text):
            path.write_text(tag_city(text, city_slug))
            tagged.append(path)
    return tagged


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--dir", type=Path, default=OUT_DIR)
    args = parser.parse_args(argv)
    tagged = tag_untagged(args.dir, args.city_slug)
    print(f"tagged {len(tagged)} file(s) for {args.city_slug}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
