"""Small, dependency-free statistics used by the insight reports.

Why not numpy here: the inputs are a few hundred values per check, the functions must accept None/NaN gracefully, and
the exact percentile definition matters for reproducible reports (linear interpolation between closest ranks, the same
definition the original station used, so its p05/p95 figures and ours are comparable).
"""
from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Sequence
from typing import Any


def finite(value: Any) -> float | None:
    """A measurement only if it is a real, finite int/float (bools, NaN and text are not measurements)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def percentile(values: Sequence[float], fraction: float) -> float:
    """Linear interpolation between closest ranks; fraction in [0, 1]. values must be non-empty."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = min(max(fraction, 0.0), 1.0) * (len(ordered) - 1)
    low = int(position)
    high = min(len(ordered) - 1, low + 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _round(value: float, digits: int = 4) -> float:
    """Round for display without destroying small values (a delta E of 0.00031 stays visible)."""
    if value == 0 or not math.isfinite(value):
        return value
    magnitude = math.floor(math.log10(abs(value)))
    return round(value, max(digits - 1 - magnitude, 0))


def summary(values: Iterable[float | None]) -> dict[str, Any] | None:
    """count / min / p05 / median / p95 / max, or None when there is no value."""
    numbers = [v for v in (finite(x) for x in values) if v is not None]
    if not numbers:
        return None
    return {
        "count": len(numbers),
        "min": _round(min(numbers)),
        "p05": _round(percentile(numbers, 0.05)),
        "median": _round(statistics.median(numbers)),
        "p95": _round(percentile(numbers, 0.95)),
        "max": _round(max(numbers)),
    }


def histogram(groups: dict[str, Sequence[float]], bins: int = 12,
              extra: Iterable[float | None] = ()) -> dict[str, Any] | None:
    """Counts per group on shared bin edges. extra values (limits) widen the range so they fall inside the chart."""
    every = [v for vals in groups.values() for v in vals]
    if not every:
        return None
    marks = [v for v in (finite(x) for x in extra) if v is not None]
    lo, hi = min(every + marks), max(every + marks)
    if hi <= lo:
        pad = abs(lo) * 0.05 or 1.0
        lo, hi = lo - pad, hi + pad
    width = (hi - lo) / bins
    edges = [_round(lo + i * width, 6) for i in range(bins + 1)]
    counts: dict[str, list[int]] = {}
    for name, vals in groups.items():
        row = [0] * bins
        for v in vals:
            row[min(bins - 1, max(0, int((v - lo) / width)))] += 1
        counts[name] = row
    return {"edges": edges, "counts": counts}


def norm_margin(value: float, lo: float | None, hi: float | None) -> float | None:
    """Normalised distance of value to its limits (the studio's definition, web/routes/studio.margin): two-sided =
    distance to the nearer limit over the half band; one-sided = distance over |limit| (1 when the limit is 0).
    Negative outside the limits; None without limits."""
    if lo is not None and hi is not None:
        m = min(value - lo, hi - value)
        half = (hi - lo) / 2.0
        return m / half if half > 0 else (0.0 if m >= 0 else -1.0)
    if lo is not None:
        return (value - lo) / (abs(lo) or 1.0)
    if hi is not None:
        return (hi - value) / (abs(hi) or 1.0)
    return None


def fmt(value: float | None, unit: str = "") -> str:
    """Operator-friendly number: 4 significant digits, unit appended."""
    if value is None:
        return "-"
    text = f"{value:.4g}"
    return f"{text} {unit}".strip() if unit else text
