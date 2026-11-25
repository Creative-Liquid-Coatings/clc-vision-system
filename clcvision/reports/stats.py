"""Statistics for reports: capability (Cp / Cpk), percentiles and histograms. Pure functions, no I/O.

Capability follows the usual short definitions with the sample standard deviation s (n - 1):
  Cp  = (USL - LSL) / (6 s)                      only with both limits
  Cpu = (USL - mean) / (3 s), Cpl = (mean - LSL) / (3 s)
  Cpk = min(Cpu, Cpl), or the one side that has a limit ("one-sided")
Below MIN_N values the numbers are not shown ("not enough data"): a Cpk from a handful of parts misleads.
Colour bands: Cpk < 1.00 red, 1.00 to < 1.33 yellow, >= 1.33 green, not enough data grey.
"""
from __future__ import annotations

import math
from typing import Any

MIN_N = 25
RED, YELLOW = 1.00, 1.33


def moments(n: int, s1: float, s2: float, ref: float) -> tuple[float | None, float | None]:
    """mean and sample sigma from sums shifted by a reference value ref (s1 = sum(x - ref), s2 = sum((x - ref)^2)).

    Shifting by a value near the data keeps the sums small, so the variance does not lose its digits even for values
    like 1000.001 +- 0.0005 (the classic sum-of-squares cancellation)."""
    if n <= 0:
        return None, None
    mean = ref + s1 / n
    if n < 2:
        return mean, None
    var = (s2 - s1 * s1 / n) / (n - 1)
    return mean, math.sqrt(var) if var > 0 else 0.0


def capability(n: int, mean: float | None, sigma: float | None, lo: float | None, hi: float | None,
               min_n: int = MIN_N) -> dict[str, Any]:
    out: dict[str, Any] = {"cp": None, "cpk": None, "cpl": None, "cpu": None, "sided": "none", "band": "none",
                           "note": ""}
    if lo is None and hi is None:
        out["note"] = "no limits"
        return out
    out["sided"] = "two" if lo is not None and hi is not None else ("lower" if lo is not None else "upper")
    if n < min_n:
        out.update(band="grey", note=f"not enough data ({n} of {min_n})")
        return out
    if mean is None or sigma is None:
        out.update(band="grey", note="not enough data")
        return out
    if sigma <= 0:
        out.update(band="grey", note="no variation (all values equal)")
        return out
    if hi is not None:
        out["cpu"] = (hi - mean) / (3 * sigma)
    if lo is not None:
        out["cpl"] = (mean - lo) / (3 * sigma)
    if lo is not None and hi is not None:
        out["cp"] = (hi - lo) / (6 * sigma)
    out["cpk"] = min(x for x in (out["cpu"], out["cpl"]) if x is not None)
    out["band"] = band(out["cpk"])
    out["note"] = "one-sided" if out["sided"] != "two" else ""
    return out


def band(cpk: float | None) -> str:
    if cpk is None:
        return "grey"
    return "red" if cpk < RED else ("yellow" if cpk < YELLOW else "green")


def percentile(sorted_values: list[float], q: float) -> float | None:
    """Nearest-rank percentile (the value at rank ceil(q * n)) of an ascending list."""
    if not sorted_values:
        return None
    k = max(0, min(len(sorted_values) - 1, math.ceil(q * len(sorted_values)) - 1))
    return sorted_values[k]


def histogram(values: list[float], lo: float | None, hi: float | None, bins: int = 30) -> dict[str, Any]:
    """Counts over a range that shows the data and both limits (a little margin each side)."""
    pts = [v for v in values if v is not None and math.isfinite(v)]
    if not pts:
        return {"edges": [], "counts": [], "below": 0, "above": 0}
    a, b = min(pts), max(pts)
    for lim in (lo, hi):
        if lim is not None:
            a, b = min(a, lim), max(b, lim)
    span = b - a
    if span <= 0:
        span = abs(a) * 0.01 or 1.0
    a, b = a - span * 0.05, b + span * 0.05
    width = (b - a) / bins
    counts = [0] * bins
    for v in pts:
        i = int((v - a) / width)
        counts[min(bins - 1, max(0, i))] += 1
    return {"edges": [a + i * width for i in range(bins + 1)], "counts": counts,
            "below": sum(1 for v in pts if lo is not None and v < lo),
            "above": sum(1 for v in pts if hi is not None and v > hi)}


def downsample(points: list[list[Any]], max_points: int = 400) -> tuple[list[list[Any]], bool]:
    """[[id, ts, value, status], ...] -> at most max_points buckets [first id, first ts, mean, min, max, n, ng]."""
    if len(points) <= max_points:
        return [[p[0], p[1], p[2], p[2], p[2], 1, 1 if p[3] == 2 else 0] for p in points], False
    size = math.ceil(len(points) / max_points)
    out = []
    for i in range(0, len(points), size):
        chunk = points[i:i + size]
        vals = [p[2] for p in chunk]
        out.append([chunk[0][0], chunk[0][1], sum(vals) / len(vals), min(vals), max(vals), len(vals),
                    sum(1 for p in chunk if p[3] == 2)])
    return out, True
