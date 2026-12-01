"""Pure statistics for the throughput report. p50/p95 are required, not just
a mean, because a mean hides the tail that a real crawl actually waits on.
"""

from __future__ import annotations

import math


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile. No numpy dependency for one function."""
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[k]


def pages_per_hour(per_page_seconds: list[float]) -> float:
    """Extrapolated from measured single-stream wall-clock time per page.

    This reports the single-stream number the benchmark actually measured,
    not a theoretical batched one (batching arithmetic is optimistic).
    """
    if not per_page_seconds:
        return 0.0
    mean_s = sum(per_page_seconds) / len(per_page_seconds)
    if mean_s <= 0:
        return 0.0
    return 3600.0 / mean_s
