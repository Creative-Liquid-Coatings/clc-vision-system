"""Limits from several good parts (lane TUNE, 2026-11-25).

One documented rule set turns the values measured on GOOD parts (several pictures of the same good part, or stored
results the user marks as good) into limits, per kind of value. It is used by the program builder's multi-round
"Capture and teach" and by "Set limits from good results" (any program, Studio / Run screen Statistics).

Why: the builder taught "Mounting hole 1 open: area_pct >= 26.91" from ONE picture; on the same good part the open area
swung 11.7-58 % between triggers (the hole sits at the part's edge against a dark cabinet), so 5 of 20 good triggers
were NG. A limit must come from the spread of good values, must not raise false NG on a good part, and must still catch
the fault the check is there for (a hole blocked by flash reads about 0 %).

The rules, per side of a value (the side comes from the limit the check already has: "at least" = lo, "at most" = hi)
-------------------------------------------------------------------------------------------------------------------
  at least (lo):  ext = min(good);  margin = max(k_sigma x sigma, rel x |ext|, abs_margin);  raw = ext - margin
                  floor = fault + guard  (the limit stays this far above the value the known fault reads)
                          or ext - fault_delta when the fault is a step beyond the good values
                  lo = max(raw, floor)       -> "at the floor" when the statistics alone would let the fault pass
                  lo >= ext (a good value at or below the floor): lo = (fault + ext) / 2 -> "too close to the fault"
  at most (hi):   the mirror: ext = max(good); raw = ext + margin; ceiling = fault - guard (or ext + fault_delta);
                  hi = min(raw, ceiling); hi <= ext: hi = (fault + ext) / 2
  sigma is the upper 95 % confidence bound of the good values' spread: the sample standard deviation x
  sqrt((n-1) / chi2_0.05(n-1)) (x2.37 for 5 pictures, x1.65 for 10, x1.37 for 20), so a few pictures do not pretend
  to know the spread as well as many; with one value it is 0 and the limit rests on the relative / absolute margin.
  The limit is clipped to the value's range (percent 0-100, scores 0-1) and rounded (counts to whole numbers on the
  safe side).

Kinds (KINDS below; kind_of() maps tool type + value name to a kind; other values keep their limits):
  open_area    presence.area area_pct      lo: k 3, rel 15 %, abs 3 points, fault 0 % (blocked hole / missing
                                           feature), guard 5 points (floor 5 %); CV above 15 % = unstable
  difference   compare.template            hi: k 3, rel 50 %, abs 4 % of the window (the builder's allowance),
               defect_area_px              fault 25 % of the window (missing / unseated clip), guard 10 % of the
                                           window (ceiling 15 % of the window)
  match_score  locate.* score / contrast   lo: k 3, rel 10 %, abs 0.03, fault 0.30 (wrong or missing picture),
                                           guard 0.15 (floor 0.45); CV above 5 % = unstable
  outline_pct  inspect.silhouette          hi: k 3, rel 15 %, abs 1 point, ceiling = 4 points beyond the worst good
               missing / extra / largest   value (short shot / flash); CV above 25 % = unstable
  count        any "count"                 lo: k 3, rel 25 %, abs 1, fault 0 (label / code / feature missing),
                                           guard 1 (floor 1), whole numbers; hi: k 3, rel 25 %, abs 1

A check is "unstable here" when: its good values spread too much (coefficient of variation above the kind's limit),
the statistics reach the fault (limit set at the floor / ceiling, small margin), a good value lies at or close to the
fault value (the check can hardly tell this good part from the fault), or it was NG on a good picture. The reason and a
suggestion (another site, another check type, better light, leave it out) come with it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from ..model.program import Limits, Program, ToolSpec
from ..model.status import ToolStatus, TotalStatus

RULES_VERSION = "tune-1"


@dataclass(frozen=True)
class SideRule:
    """How one side of a value's limit is set from the good values (see the module docstring)."""
    k_sigma: float = 3.0
    rel: float = 0.15                 # relative margin, a fraction of |extreme good value|
    abs_margin: float = 0.0           # minimum margin in the value's unit
    fault: float | None = None        # what the known fault reads (absolute)
    guard: float = 0.0                # the limit stays this far from the fault value
    fault_delta: float | None = None  # the smallest fault as a step beyond the worst good value
    min_sep: float = 0.0              # good values closer than this to the fault: "too close to the fault"


@dataclass(frozen=True)
class Kind:
    name: str
    words: str                        # what the value is, in plain words
    fault_words: str                  # the fault the check must still catch
    lo: SideRule | None
    hi: SideRule | None
    cv_max: float | None              # coefficient of variation above this: unstable here
    bounds: tuple[float | None, float | None] = (None, None)
    integer: bool = False
    digits: int = 2
    suggestion: str = ""
    rel_window: bool = False          # abs_margin / fault / guard / min_sep are fractions of the check's window (px)


KINDS: dict[str, Kind] = {
    "open_area": Kind(
        "open_area", "open area", "a blocked hole or a missing feature (about 0 %)",
        lo=SideRule(k_sigma=3.0, rel=0.15, abs_margin=3.0, fault=0.0, guard=5.0, min_sep=10.0),
        hi=SideRule(k_sigma=3.0, rel=0.15, abs_margin=3.0),
        cv_max=0.15, bounds=(0.0, 100.0), digits=2,
        suggestion="Try another site (a hole away from the part's edge and the dark background), light that makes the "
                   "opening read the same every time, a larger close-up of the hole - or leave this check out."),
    "difference": Kind(
        "difference", "difference from the good part", "a missing or unseated clip (a quarter of the window or more)",
        lo=None,
        hi=SideRule(k_sigma=3.0, rel=0.5, abs_margin=0.04, fault=0.25, guard=0.10),
        cv_max=None, bounds=(0.0, None), digits=1, rel_window=True,
        suggestion="Try a tighter window round the clip, steadier light, another check type (open area or pattern "
                   "score) - or leave this check out."),
    "match_score": Kind(
        "match_score", "match score", "a wrong or missing picture (score about 0.3)",
        lo=SideRule(k_sigma=3.0, rel=0.10, abs_margin=0.03, fault=0.30, guard=0.15),
        hi=None, cv_max=0.05, bounds=(0.0, 1.0), digits=3,
        suggestion="The picture does not land or focus the same way every time: check the camera's aim and focus, "
                   "pick an area with more detail - or leave this check out."),
    "outline_pct": Kind(
        "outline_pct", "outline difference", "a short shot or flash (4 points more than the worst good part)",
        lo=None, hi=SideRule(k_sigma=3.0, rel=0.15, abs_margin=1.0, fault_delta=4.0),
        cv_max=0.25, bounds=(0.0, 100.0), digits=2,
        suggestion="Give the part a background that contrasts with it, steadier light, a fixture that holds the part "
                   "the same way - or leave this check out."),
    "count": Kind(
        "count", "count", "the label / code / feature missing (count 0)",
        lo=SideRule(k_sigma=3.0, rel=0.25, abs_margin=1.0, fault=0.0, guard=1.0, min_sep=1.0),
        hi=SideRule(k_sigma=3.0, rel=0.25, abs_margin=1.0),
        cv_max=None, bounds=(0.0, None), integer=True, digits=0,
        suggestion="Check the window and the light so the same items are found every time - or leave this check out."),
}

OUTLINE_VALUES = ("missing_pct", "extra_pct", "largest_missing_pct", "largest_extra_pct", "out_of_view_pct")


def kind_of(tool_type: str, value: str) -> str | None:
    """The rule kind of a judged value, or None (the value keeps its limits)."""
    if tool_type == "presence.area" and value == "area_pct":
        return "open_area"
    if tool_type == "compare.template" and value == "defect_area_px":
        return "difference"
    if tool_type.startswith("locate.") and value in ("score", "contrast"):
        return "match_score"
    if tool_type == "inspect.silhouette" and value in OUTLINE_VALUES:
        return "outline_pct"
    if value == "count":
        return "count"
    return None


# 5 % quantiles of chi-square with 1..30 degrees of freedom (beyond: Wilson-Hilferty)
_CHI2_05 = (0.00393, 0.1026, 0.3518, 0.7107, 1.1455, 1.6354, 2.1673, 2.7326, 3.3251, 3.9403, 4.5748, 5.2260, 5.8919,
            6.5706, 7.2609, 7.9616, 8.6718, 9.3905, 10.1170, 10.8508, 11.5913, 12.3380, 13.0905, 13.8484, 14.6114,
            15.3792, 16.1514, 16.9279, 17.7084, 18.4927)


def sigma_factor(n: int) -> float:
    """Upper 95 % confidence bound of sigma / sample sigma for n values: sqrt((n-1) / chi2_0.05(n-1))."""
    k = n - 1
    if k < 1:
        return 1.0
    if k <= len(_CHI2_05):
        q = _CHI2_05[k - 1]
    else:
        h = 2.0 / (9.0 * k)
        q = k * (1.0 - h - 1.6449 * math.sqrt(h)) ** 3
    return math.sqrt(k / q)


def _num(x: Any) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def _round(x: float, kind: Kind, side: str) -> float:
    if kind.integer:                                  # counts: a whole number on the safe side of the raw limit
        return float(math.ceil(x - 1e-9) if side == "lo" else math.floor(x + 1e-9))
    return round(x, kind.digits + (2 if abs(x) < 1 and kind.digits < 3 else 0))


def _fmt(x: float | None, kind: Kind) -> str:
    if x is None:
        return "-"
    if kind.integer:
        return f"{x:.0f}"
    return f"{x:.{max(kind.digits, 2) if abs(x) < 10 else kind.digits}f}"


def _side(vals: list[float], rule: SideRule, kind: Kind, side: str, window: float | None) -> dict[str, Any]:
    n = len(vals)
    mean = sum(vals) / n
    sigma = math.sqrt(sum((v - mean) ** 2 for v in vals) / (n - 1)) if n > 1 else 0.0
    have_window = bool(window) and kind.rel_window
    scale = float(window) if have_window else 1.0
    abs_margin = rule.abs_margin * scale if (not kind.rel_window or have_window) else 0.0
    fault = None if rule.fault is None or (kind.rel_window and not have_window) else rule.fault * scale
    guard = rule.guard * scale if fault is not None else 0.0
    sgn = -1.0 if side == "lo" else 1.0
    ext = min(vals) if side == "lo" else max(vals)
    margin = max(rule.k_sigma * sigma * sigma_factor(n), rule.rel * abs(ext), abs_margin)
    raw = ext + sgn * margin
    if fault is not None:
        bound: float | None = fault + guard if side == "lo" else fault - guard
    elif rule.fault_delta is not None:
        bound = ext + sgn * rule.fault_delta
    else:
        bound = None
    flags: list[str] = []
    limit = raw
    if bound is not None and (raw < bound if side == "lo" else raw > bound):
        limit = bound
        if not kind.integer:      # a count at its floor (count >= 1) is the natural limit, not a sign of instability
            flags.append("at_floor" if side == "lo" else "at_ceiling")
    lo_b, hi_b = kind.bounds
    if lo_b is not None:
        limit = max(limit, lo_b)
    if hi_b is not None:
        limit = min(limit, hi_b)
    limit = _round(limit, kind, side)
    # a limit ON the good value still passes it (Limits.check), but leaves no margin: for measured values that is a
    # good value at the fault floor; for whole-number counts it is the natural limit (count >= 1 with one label found)
    if kind.integer:
        beyond = (side == "lo" and limit > ext) or (side == "hi" and limit < ext)
    else:
        beyond = (side == "lo" and limit >= ext) or (side == "hi" and limit <= ext)
    if fault is not None and beyond:
        # a good value at or beyond the floor: the check cannot separate this good part from the fault - the limit
        # goes half-way between the fault and the good value (the good part passes, the full fault is still caught)
        limit = _round((fault + ext) / 2.0, kind, side)
        if (side == "lo" and limit > ext) or (side == "hi" and limit < ext):
            limit = ext
        flags = [f for f in flags if f not in ("at_floor", "at_ceiling")] + ["too_close"]
    elif fault is not None and abs(ext - fault) < rule.min_sep * scale:
        flags.append("too_close")
    elif beyond:                                      # no fault value (e.g. clipped to the range): never fail good
        limit = ext
    return {"side": side, "limit": limit, "ext": ext, "raw": raw, "bound": bound, "fault": fault, "margin_used": margin,
            "mean": mean, "sigma": sigma, "flags": flags}


def propose_value(values: list[Any], kind_name: str, *, old: Limits | dict[str, Any] | None = None,
                  window_px: float | None = None, sides: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Proposed limits for one judged value from its good values.

    old: the current limits (their sides decide which sides are set; their unit is kept). window_px: the check's window
    area in px (the 'difference' kind is relative to it). Returns {kind, rule, n, min, mean, max, sigma, cv, lo, hi,
    old_lo, old_hi, unit, margin, fault, flags, unstable, reasons, suggestion, notes, changed}."""
    kind = KINDS[kind_name]
    vals = [v for v in (_num(x) for x in values) if v is not None]
    if isinstance(old, Limits):
        o_lo, o_hi, unit = old.lo, old.hi, old.unit
    else:
        o_lo, o_hi, unit = (old or {}).get("lo"), (old or {}).get("hi"), (old or {}).get("unit") or ""
    if sides is None:
        sides = tuple(s for s, v in (("lo", o_lo), ("hi", o_hi)) if v is not None) or \
            tuple(s for s in ("lo", "hi") if getattr(kind, s) is not None)[:1]
    out: dict[str, Any] = {"kind": kind_name, "words": kind.words, "fault_words": kind.fault_words,
                           "rules": RULES_VERSION, "n": len(vals), "unit": unit, "old_lo": o_lo, "old_hi": o_hi,
                           "lo": o_lo, "hi": o_hi, "flags": [], "reasons": [], "notes": [], "unstable": False,
                           "suggestion": None, "margin": None, "fault": None, "rule": "", "changed": False,
                           "min": None, "mean": None, "max": None, "sigma": None, "cv": None}
    if not vals:
        out["notes"].append("No good value was measured: the limits stay as they are.")
        out["flags"].append("no_values")
        return out
    n = len(vals)
    mean = sum(vals) / n
    sigma = math.sqrt(sum((v - mean) ** 2 for v in vals) / (n - 1)) if n > 1 else 0.0
    cv = sigma / abs(mean) if abs(mean) > 1e-9 else None
    out.update({"min": min(vals), "mean": mean, "max": max(vals), "sigma": sigma, "cv": cv})
    margins: list[float] = []
    rule_text: list[str] = []
    for s in sides:
        rule = getattr(kind, s)
        if rule is None:                                 # no rule for this side: keep the old limit on it
            out["notes"].append(f"No rule for the {'lower' if s == 'lo' else 'upper'} limit of this value: kept.")
            continue
        r = _side(vals, rule, kind, s, window_px)
        out[s] = r["limit"]
        if r["fault"] is not None:
            out["fault"] = r["fault"]
        margins.append(abs(r["ext"] - r["limit"]))
        for f in r["flags"]:
            if f not in out["flags"]:
                out["flags"].append(f)
        abs_txt = f"{rule.abs_margin * 100:g} % of the window" if kind.rel_window else f"{rule.abs_margin:g}"
        text = (f"{'>=' if s == 'lo' else '<='} {'min' if s == 'lo' else 'max'} {'-' if s == 'lo' else '+'} "
                f"max({rule.k_sigma:g} x {sigma_factor(n):.2f} sigma, {rule.rel * 100:g} %, {abs_txt})")
        if r["bound"] is not None:
            text += f", {'floor' if s == 'lo' else 'ceiling'} {_fmt(r['bound'], kind)}"
        rule_text.append(text)
        if "at_floor" in r["flags"] or "at_ceiling" in r["flags"]:
            where = "floor" if s == "lo" else "ceiling"
            out["reasons"].append(
                f"The good values spread so far ({_fmt(min(vals), kind)}-{_fmt(max(vals), kind)}) that the statistics "
                f"would reach {kind.fault_words}; the limit sits at the {where} {_fmt(r['limit'], kind)} that still "
                f"catches it, {_fmt(abs(r['ext'] - r['limit']), kind)} from the nearest good value.")
        if "too_close" in r["flags"]:
            out["reasons"].append(
                f"A good value ({_fmt(r['ext'], kind)}) is close to what {kind.fault_words} reads: this check can "
                "hardly tell this good part from the fault here.")
    out["rule"] = "; ".join(rule_text)
    out["margin"] = min(margins) if margins else None
    # "spreads too much": the variation is above the kind's limit AND the spread is larger than the kind's minimum
    # margin - 0.00-0.05 % of outline difference has a huge CV but is no spread worth a flag
    side_rule = next((getattr(kind, s) for s in sides if getattr(kind, s) is not None), None)
    min_spread = 0.0
    if side_rule is not None:
        min_spread = side_rule.abs_margin * (float(window_px) if kind.rel_window and window_px else 1.0)
    if cv is not None and kind.cv_max is not None and cv > kind.cv_max and (max(vals) - min(vals)) > min_spread:
        out["flags"].append("spread")
        out["reasons"].insert(0, f"The {kind.words} spreads {_fmt(min(vals), kind)}-{_fmt(max(vals), kind)} on the good "
                                 f"part (variation {cv * 100:.0f} %, more than {kind.cv_max * 100:.0f} %).")
    if n < 3:
        out["notes"].append(f"Only {n} good value{'s' if n != 1 else ''}: the limit rests on the relative margin, not "
                            "on a measured spread - use 3 or more.")
        out["flags"].append("few")
    out["unstable"] = any(f in out["flags"] for f in ("spread", "at_floor", "at_ceiling", "too_close"))
    if out["unstable"]:
        out["suggestion"] = kind.suggestion
    out["changed"] = (out["lo"] != o_lo) or (out["hi"] != o_hi)
    return out


# ------------------------------------------------------------------------------------------------ programs
def window_px(program: Program, spec: ToolSpec) -> float | None:
    """The check's window area in px (ROI in role units times the role's px per unit)."""
    cam = next((c for c in program.cameras if c.role == (spec.camera_role or "main")), None)
    px = 1.0 / cam.nominal_mm_per_px if cam is not None and cam.nominal_mm_per_px else 1.0
    roi = spec.roi
    if roi.shape == "rect":
        a = float(roi.w) * float(roi.h)
    elif roi.shape == "circle":
        a = math.pi * float(roi.r) ** 2
    else:
        pts = [(float(x), float(y)) for x, y in roi.points]
        a = abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]))) / 2.0 if pts else 0.0
    a *= px * px
    return a if a > 0 else None


def _status(x: Any) -> ToolStatus | None:
    if isinstance(x, ToolStatus):
        return x
    if isinstance(x, str):
        return ToolStatus.__members__.get(x.upper())
    try:
        return ToolStatus(int(x))
    except (TypeError, ValueError):
        return None


def tool_samples(result: Any) -> dict[str, dict[str, Any]]:
    """tool id -> {"status": ToolStatus, "values": {...}, "gating": bool} of an execution, an InspectionResult or its
    JSON view (the view's checks are folded back into the values)."""
    tools = result.get("tools") if isinstance(result, dict) else getattr(result, "tools", None)
    out: dict[str, dict[str, Any]] = {}
    for t in tools or []:
        if isinstance(t, dict):
            vals = dict(t.get("values") or {})
            for c in t.get("checks") or []:
                if c.get("value") is not None:
                    vals[c["name"]] = c["value"]
            out[str(t.get("tool_id"))] = {"status": _status(t.get("status")), "values": vals,
                                          "gating": bool(t.get("gating", True))}
        else:
            out[str(t.tool_id)] = {"status": _status(t.status), "values": dict(t.values or {}),
                                   "gating": bool(getattr(t, "gating", True))}
    return out


VALID = (ToolStatus.OK, ToolStatus.NG, ToolStatus.REPORT_ONLY)


def propose_program(program: Program, samples: list[dict[str, dict[str, Any]]], *,
                    only: set[str] | None = None) -> dict[str, Any]:
    """Proposed limits for every limited value of the program from good samples (tool_samples of each good result).

    Values with no rule keep their limits (listed with their spread). A check that stays NG on a good sample under the
    proposed limits (or has no rule and was NG) is listed as unstable. Returns {"checks": [...], "rules", "samples"}."""
    checks: list[dict[str, Any]] = []
    for no, spec in enumerate(program.tools, start=1):
        if only is not None and spec.id not in only:
            continue
        if not spec.limits:
            continue
        got = [s.get(spec.id) for s in samples]
        valid = [g for g in got if g is not None and g["status"] in VALID]
        unmeasured = sum(1 for g in got if g is not None and g["status"] not in VALID + (ToolStatus.DISABLED,))
        ng = sum(1 for g in got if g is not None and g["status"] == ToolStatus.NG)
        win = window_px(program, spec)
        for name, lim in spec.limits.items():
            vals = [v for v in (_num(g["values"].get(name)) for g in valid) if v is not None]
            kind = kind_of(spec.type, name)
            row = propose_value(vals, kind, old=lim, window_px=win) if kind is not None else _kept(vals, lim)
            row.update({"tool_id": spec.id, "no": no, "name": spec.name or spec.id, "type": spec.type,
                        "value": name, "camera_role": spec.camera_role, "key": f"{spec.id}/{name}",
                        "samples": len(got)})
            if unmeasured:
                row["notes"].append(f"Not measured on {unmeasured} of {len(got)} good pictures (the check could not "
                                    "run there).")
            lo, hi = row.get("lo"), row.get("hi")
            still = [v for v in vals if (lo is not None and v < lo) or (hi is not None and v > hi)]
            if still or (ng and kind is None):
                row["reasons"].append(f"It is NG on {max(len(still), ng if kind is None else 0)} of {len(got)} good "
                                      "pictures.")
                row["flags"].append("failed_good")
                row["unstable"] = True
                row["suggestion"] = row.get("suggestion") or ("Check this tool's window and settings in Program "
                                                              "Studio - or leave it out.")
            checks.append(row)
    return {"checks": checks, "rules": RULES_VERSION, "samples": len(samples)}


def _kept(vals: list[float], lim: Limits) -> dict[str, Any]:
    n = len(vals)
    out: dict[str, Any] = {"kind": None, "words": "", "fault_words": "", "rules": RULES_VERSION,
                           "rule": "no rule for this value: the limits are kept", "n": n,
                           "unit": lim.unit, "old_lo": lim.lo, "old_hi": lim.hi, "lo": lim.lo, "hi": lim.hi,
                           "flags": ["kept"], "reasons": [], "notes": [], "unstable": False, "suggestion": None,
                           "margin": None, "fault": None, "changed": False,
                           "min": None, "mean": None, "max": None, "sigma": None, "cv": None}
    if vals:
        mean = sum(vals) / n
        sigma = math.sqrt(sum((v - mean) ** 2 for v in vals) / (n - 1)) if n > 1 else 0.0
        out.update({"min": min(vals), "mean": mean, "max": max(vals), "sigma": sigma,
                    "cv": sigma / abs(mean) if abs(mean) > 1e-9 else None})
        ms = []
        if lim.lo is not None:
            ms.append(min(vals) - lim.lo)
        if lim.hi is not None:
            ms.append(lim.hi - max(vals))
        out["margin"] = min(ms) if ms else None
    return out


def apply(program: Program, checks: list[dict[str, Any]],
          accept: set[str] | None = None) -> tuple[Program, list[dict[str, Any]]]:
    """A copy of the program with the proposed limits of the accepted checks (keys "tool_id/value"; None = every
    changed one). Returns (program, changes [{key, tool_id, value, old: {lo, hi}, new: {lo, hi}}])."""
    prog = program.model_copy(deep=True)
    changes: list[dict[str, Any]] = []
    for c in checks:
        if c.get("kind") is None or not c.get("changed"):
            continue
        if accept is not None and c["key"] not in accept:
            continue
        spec = prog.tool(c["tool_id"])
        if spec is None or c["value"] not in spec.limits:
            continue
        old = spec.limits[c["value"]]
        spec.limits = {**spec.limits, c["value"]: Limits(lo=c.get("lo"), hi=c.get("hi"), unit=old.unit)}
        changes.append({"key": c["key"], "tool_id": c["tool_id"], "value": c["value"], "name": c.get("name"),
                        "old": {"lo": old.lo, "hi": old.hi}, "new": {"lo": c.get("lo"), "hi": c.get("hi")}})
    return prog, changes


# ------------------------------------------------------------------------------------------------ re-judging
def _outside(lim: Limits | dict[str, Any], x: float | None) -> bool:
    lo = lim.lo if isinstance(lim, Limits) else lim.get("lo")
    hi = lim.hi if isinstance(lim, Limits) else lim.get("hi")
    if x is None:
        return True
    return (lo is not None and x < lo) or (hi is not None and x > hi)


def rejudge_tool(status: ToolStatus | None, values: dict[str, Any], old: dict[str, Limits],
                 new: dict[str, Limits]) -> ToolStatus | None:
    """The tool's status under new limits, from its stored values (the engine's judge compares the same values with
    the limits). Only a status the old limits explain changes: OK (every limited value inside) or NG with a limited
    value outside; an NG for another reason (not found, not measured, a default limit) and every other status stay."""
    if status not in (ToolStatus.OK, ToolStatus.NG):
        return status
    vals = {k: _num(v) for k, v in (values or {}).items()}
    old_fail = [k for k, lim in old.items() if _outside(lim, vals.get(k))]
    if status == ToolStatus.NG and not old_fail:
        return status                               # NG for a reason the limits do not explain
    if status == ToolStatus.OK and old_fail:
        return status                               # values not as judged: leave it
    if any(vals.get(k) is None for k in new):
        return status
    return ToolStatus.NG if any(_outside(lim, vals.get(k)) for k, lim in new.items()) else ToolStatus.OK


def rejudge(result: Any, old_prog: Program, new_prog: Program) -> dict[str, Any]:
    """Old vs new verdict of a stored result: {"old", "new" (TotalStatus names), "tools": {id: [old, new]} (changed
    tools only), "first_fail_new"}. Totals other than OK / NG (not evaluated, timeout, ...) never change."""
    samples = tool_samples(result)
    total = result.get("total") if isinstance(result, dict) else getattr(result, "total", None)
    try:
        old_total = TotalStatus(int(total))
    except (TypeError, ValueError):
        old_total = TotalStatus.NONE
    olds = {t.id: t for t in old_prog.tools}
    news = {t.id: t for t in new_prog.tools}
    changed: dict[str, list[str]] = {}
    statuses: list[tuple[str, ToolStatus | None, bool]] = []
    for tid, s in samples.items():
        st = s.get("status")
        if tid in olds and tid in news and olds[tid].limits != news[tid].limits:
            nst = rejudge_tool(st, s.get("values") or {}, olds[tid].limits, news[tid].limits)
        else:
            nst = st
        if nst != st and st is not None and nst is not None:
            changed[tid] = [st.name, nst.name]
        statuses.append((tid, nst, bool(s.get("gating", True))))
    new_total = old_total
    gating = [(tid, st) for tid, st, g in statuses if g and st != ToolStatus.DISABLED]
    if old_total in (TotalStatus.OK, TotalStatus.NG) and not any(st == ToolStatus.ERROR for _, st in gating):
        bad = [tid for tid, st in gating if st in (ToolStatus.NG, ToolStatus.NOT_EXECUTED)]
        new_total = TotalStatus.NG if bad else TotalStatus.OK
    first = next((tid for tid, st in gating if st != ToolStatus.OK), None)
    return {"old": old_total.name, "new": new_total.name, "tools": changed, "first_fail_new": first,
            "statuses": {tid: (st.name if st is not None else None) for tid, st, _ in statuses},
            "gating": {tid: g for tid, _, g in statuses}}


def suspects(samples: list[tuple[Any, dict[str, dict[str, Any]]]], program: Program,
             z: float = 6.0) -> dict[Any, list[str]]:
    """Results that look unlike the others (an out-of-focus close-up reads a hole at 0 % while the others read 70 %):
    a ruled value further than z robust sigmas (1.4826 x median absolute deviation, at least 2 % of the median and
    half the kind's minimum margin - so 0.04 % against a typical 0.00 % is not "unlike") from the median of all
    results, or a value that reads like the known fault (at or below the floor, e.g. a hole under
    5 % open) while the median is well clear of it. Counts are not used. Returns {result id: [reasons in plain
    words]}; needs 4 results."""
    out: dict[Any, list[str]] = {}
    if len(samples) < 4:
        return out
    for spec in program.tools:
        for name in spec.limits:
            kind = kind_of(spec.type, name)
            if kind is None or kind == "count":
                continue
            col = [(rid, _num(((s.get(spec.id) or {}).get("values") or {}).get(name))) for rid, s in samples]
            xs = sorted(v for _, v in col if v is not None)
            if len(xs) < 4:
                continue
            m = len(xs) // 2
            med = xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2.0
            devs = sorted(abs(v - med) for v in xs)
            mad = (devs[m] if len(devs) % 2 else (devs[m - 1] + devs[m]) / 2.0) * 1.4826
            k = KINDS[kind]
            rule = k.lo or k.hi
            floor_abs = rule.abs_margin / 2.0 if rule is not None else 0.0
            if k.rel_window:
                win = window_px(program, spec)
                floor_abs = floor_abs * win if win else 25.0
            scale = max(mad, 0.02 * abs(med), floor_abs, 1e-6)
            lo_rule = k.lo if k.lo is not None and k.lo.fault is not None and not k.rel_window else None
            floor = lo_rule.fault + lo_rule.guard if lo_rule is not None else None
            for rid, v in col:
                if v is None:
                    continue
                like_fault = floor is not None and v <= floor and med > floor + lo_rule.guard
                if abs(v - med) / scale > z or like_fault:
                    out.setdefault(rid, []).append(f"{spec.name or spec.id}: {name.replace('_', ' ')} {_fmt(v, k)} "
                                                   f"(typical {_fmt(med, k)})")
    return out

# --- lane STABLE (2026-11-25): teaching that notices an ambiguous position ------------------------------------------
# No.102: the CAD locator had two poses about 5 deg / 4 % apart that fitted the part's outline; all five teaching rounds
# landed in one, the outline check learned limits there and a later run in the other pose failed on a good part. The
# rounds now tell when the position is not unique: a round whose locator found a second pose within AMBIGUOUS_MARGIN
# (locate.cad's pose_margin, alignment units) or rounds whose poses spread more than POSE_SPREAD_DEG / POSE_SPREAD_SCALE.
AMBIGUOUS_MARGIN = 0.03
POSE_SPREAD_DEG = 1.5
POSE_SPREAD_SCALE = 0.015
POSITION_SUGGESTION = ("Give the part a plain background that contrasts with it (a matt light board behind it) or a "
                       "stop it lies against, so its outline is clear - and check the part number and side. Until "
                       "then leave the outline check out.")


def pose_ambiguity(samples: list[dict[str, dict[str, Any]]], locator: str = "locator") -> dict[str, Any]:
    """Is the locator's pose unique on the teaching rounds? samples = tool_samples of each round.

    Returns {"ambiguous", "close_rounds" (pose_margin < AMBIGUOUS_MARGIN), "min_margin", "angle_spread_deg",
    "scale_spread_pct", "alt": {round: pose of the second fit}, "reason", "suggestion"} - reason/suggestion only when
    ambiguous. Programs without a CAD locator (no pose_margin values) are never ambiguous."""
    vals = [(i, (s.get(locator) or {}).get("values") or {}) for i, s in enumerate(samples, start=1)]
    margins = [(i, float(v["pose_margin"])) for i, v in vals if _num(v.get("pose_margin")) is not None]
    angles = [float(v["angle_deg"]) for _i, v in vals if _num(v.get("angle_deg")) is not None]
    scales = [float(v["scale"]) for _i, v in vals if _num(v.get("scale")) is not None]
    out: dict[str, Any] = {"ambiguous": False, "close_rounds": [], "min_margin": None, "angle_spread_deg": 0.0,
                           "scale_spread_pct": 0.0, "alt": {}}
    if not margins:
        return out
    out["min_margin"] = round(min(m for _i, m in margins), 4)
    out["close_rounds"] = [i for i, m in margins if m < AMBIGUOUS_MARGIN]
    if len(angles) > 1:
        d = [((a - angles[0] + 180.0) % 360.0) - 180.0 for a in angles]
        out["angle_spread_deg"] = round(max(d) - min(d), 3)
    if len(scales) > 1:
        out["scale_spread_pct"] = round(100.0 * (max(scales) - min(scales)) / (sum(scales) / len(scales)), 3)
    for i, v in vals:
        if i in out["close_rounds"] and all(_num(v.get(k)) is not None for k in
                                            ("alt_x_px", "alt_y_px", "alt_angle_deg", "alt_scale")):
            out["alt"][i] = {"x_px": float(v["alt_x_px"]), "y_px": float(v["alt_y_px"]),
                             "angle_deg": float(v["alt_angle_deg"]), "scale": float(v["alt_scale"]),
                             "part_number": v.get("part_number")}
    spread = out["angle_spread_deg"] > POSE_SPREAD_DEG or out["scale_spread_pct"] > 100.0 * POSE_SPREAD_SCALE
    out["ambiguous"] = bool(out["close_rounds"]) or spread
    if out["ambiguous"]:
        parts = []
        if out["close_rounds"]:
            j = out["close_rounds"][0]
            alt = out["alt"].get(j)
            here = next(v for i, v in vals if i == j)
            where = (f"; the other place is {abs(alt['angle_deg'] - float(here.get('angle_deg', 0.0))):.1f}\u00b0 / "
                     f"{100.0 * abs(alt['scale'] / max(1e-9, float(here.get('scale', 1.0))) - 1.0):.1f} % away"
                     if alt else "")
            parts.append(f"the drawing fits the part in two places about equally (score gap "
                         f"{dict(margins)[j]:.3f} in round {j}{where})")
        if spread:
            parts.append(f"the rounds found the part in different poses (turn spread {out['angle_spread_deg']:.1f}\u00b0, "
                         f"size spread {out['scale_spread_pct']:.1f} %)")
        out["reason"] = "Position not unique here: " + "; ".join(parts) + "."
        out["suggestion"] = POSITION_SUGGESTION
    return out


# lane FLASH: limits for the comparison with the taught good-part outline (inspect.silhouette flash_mm2 / short_mm2).
# They come from leave-one-out runs over the teaching pictures (every good picture against the outline learned from the
# others - see tools.cad_tools.learn_good_outline), NOT from stored results: a picture that is part of the taught outline
# always measures 0 against it, so kind_of() leaves these values alone ("Set limits from good results" keeps them).
# Measured on No.102 (37 good pictures, lane FLASH): leave-one-out values are 0 on almost every picture, with one-off
# segmentation excursions (a shadow strip taken as part: 316 mm2 once in 37); a 60 x 40 px flash is 300-480 mm2 there.
# From one_off_n pictures on, the single worst excursion is treated as a one-off - its picture is part of the taught
# envelope, so the same excursion passes from then on - and the limit rests on the second worst.
GOOD_OUTLINE_RULE = {"rel": 0.5, "area_frac": 0.002, "floor_mm2": 20.0, "one_off_n": 10}


def good_outline_limits(learned: dict[str, Any]) -> tuple[dict[str, Limits], list[str]]:
    """flash_mm2 / short_mm2 upper limits = worst leave-one-out good value x (1 + rel) + max(area_frac x part area,
    floor) (worst = second worst from one_off_n pictures on). Returns (limits, notes)."""
    loo = learned.get("loo") or []
    refs = learned.get("refs") or {}
    areas = [float(r.get("area_mm2") or 0.0) for r in refs.values()]
    area = min(areas) if areas else 0.0
    rule = GOOD_OUTLINE_RULE
    margin = max(rule["area_frac"] * area, rule["floor_mm2"])
    limits: dict[str, Limits] = {}
    notes: list[str] = []
    for name in ("flash_mm2", "short_mm2"):
        xs = [float(r[name]) for r in loo if isinstance(r.get(name), (int, float)) and math.isfinite(float(r[name]))]
        ranked = sorted(xs, reverse=True)
        worst = ranked[0] if ranked else 0.0
        if len(ranked) >= int(rule["one_off_n"]):
            if ranked[0] > ranked[1] * (1.0 + rule["rel"]) + margin:
                notes.append(f"{name}: one good picture measured {ranked[0]:.0f} mm2 against the others (a one-off: "
                             f"it is part of the taught outline now); the limit rests on the second worst.")
            worst = ranked[1]
        limits[name] = Limits(hi=round(worst * (1.0 + rule["rel"]) + margin, 1), unit="mm2")
        if not xs:
            notes.append(f"{name}: no leave-one-out values (fewer than 2 good pictures) - the limit is the margin only "
                         f"({margin:.0f} mm2).")
    return limits, notes
