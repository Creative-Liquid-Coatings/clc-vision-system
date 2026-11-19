"""Turn scan candidates into ToolSpec-compatible proposals (program geometry conventions, docs/ARCHITECTURE.md).

Pure function of the candidates: every image-derived number (thresholds, area shares, counts, colours) was measured
per frame by the scan, so proposals can be regenerated for another program scale or locator frame without images.

Frames: the proposed locator (locate.pattern, image frame: mm = px / px_per_mm) defines the part frame of all
other proposals - its origin is the locator ROI centre on the scanned image, angle 0, scale px_per_mm (exactly the
pose locate.pattern reports on the master). A program that already has a locator passes its pose on the scanned
image instead (frame=Pose2D, fixture_id=its id). Without a locator the checks use the image frame (fixture None).
Initial limits keep the scanned frames comfortably OK; teaching on good frames tightens them (scan.build).
"""
from __future__ import annotations

import math
import re
from typing import Any

from ..model.geometry import Pose2D
from ..model.program import Limits, Program, Reason, ROISpec, ToolSpec
from .types import Candidate, ScanResult

_CODES: dict[str, dict[str, int]] = {}


def value_code(tool_type: str, value: str) -> int:
    """Reason code of a value-limit violation: 1-based index of the value in the tool type's VALUES."""
    if not _CODES:
        from ..engine import tool_types
        for t in tool_types():
            _CODES[t["type"]] = {v["name"]: i + 1 for i, v in enumerate(t["values"])}
    return _CODES[tool_type][value]


def program_scale(program: Program | dict | None, role: str = "main", default: float = 1.0) -> float:
    """px per mm of the program's camera role (nominal_mm_per_px; uncalibrated camera -> 1.0 = mm are px)."""
    if program is None:
        return default
    from ..engine.executor import role_scales
    prog = program if isinstance(program, Program) else Program.model_validate(program)
    return float(role_scales(prog, None).get(role, default))


def _r(v: float, d: int = 3) -> float:
    return round(float(v), d)


def to_roi(shape: dict[str, Any], frame: Pose2D) -> ROISpec:
    """Pixel geometry -> ROISpec in the frame of pose (p_px = scale * R(theta) * p_mm + t)."""
    s, th = frame.scale, frame.theta
    c, sn = math.cos(th), math.sin(th)

    def inv(x: float, y: float) -> tuple[float, float]:
        dx, dy = x - frame.x, y - frame.y
        return (c * dx + sn * dy) / s, (-sn * dx + c * dy) / s

    if shape["shape"] == "polygon":
        return ROISpec(shape="polygon", points=[(_r(a), _r(b)) for a, b in (inv(x, y) for x, y in shape["points"])])
    cx, cy = inv(shape["cx"], shape["cy"])
    if shape["shape"] == "circle":
        return ROISpec(shape="circle", cx=_r(cx), cy=_r(cy), r=_r(shape["r"] / s))
    ang = (shape.get("angle_deg", 0.0) - math.degrees(th) + 180.0) % 360.0 - 180.0
    return ROISpec(shape="rect", cx=_r(cx), cy=_r(cy), w=_r(shape["w"] / s), h=_r(shape["h"] / s), angle_deg=_r(ang, 2))


def fit_inside(shape: dict[str, Any], width: int, height: int, min_keep: float = 0.7) -> dict[str, Any] | None:
    """Shrink a rect / circle ROI (px) until it lies inside the image (tools refuse ROIs < 90 % inside)."""
    s = dict(shape)
    for _ in range(12):
        if shape["shape"] == "circle":
            x0, y0, x1, y1 = s["cx"] - s["r"], s["cy"] - s["r"], s["cx"] + s["r"], s["cy"] + s["r"]
        elif shape["shape"] == "polygon":
            xs = [p[0] for p in s["points"]]
            ys = [p[1] for p in s["points"]]
            x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        else:
            t = math.radians(s.get("angle_deg", 0.0))
            ex = abs(s["w"] / 2 * math.cos(t)) + abs(s["h"] / 2 * math.sin(t))
            ey = abs(s["w"] / 2 * math.sin(t)) + abs(s["h"] / 2 * math.cos(t))
            x0, y0, x1, y1 = s["cx"] - ex, s["cy"] - ey, s["cx"] + ex, s["cy"] + ey
        if x0 >= -0.5 and y0 >= -0.5 and x1 <= width - 0.5 and y1 <= height - 0.5:
            return s
        if shape["shape"] == "polygon":
            return None
        f = 0.94
        if shape["shape"] == "circle":
            s["r"] *= f
            if s["r"] < min_keep * shape["r"]:
                return None
        else:
            s["w"], s["h"] = s["w"] * f, s["h"] * f
            if s["w"] < min_keep * shape["w"] or s["h"] < min_keep * shape["h"]:
                return None
    return None


def _search_margin(roi: dict[str, Any], W: int, H: int, want: float) -> float:
    """Largest search margin <= want (px) whose search rectangle stays >= 92 % inside the image (the tools refuse
    regions mostly outside it); 0 -> search the whole image."""
    hw, hh = roi["w"] / 2.0, roi["h"] / 2.0
    m = want
    while m >= 8.0:
        x0, x1 = roi["cx"] - hw - m, roi["cx"] + hw + m
        y0, y1 = roi["cy"] - hh - m, roi["cy"] + hh + m
        inside = max(0.0, min(x1, W) - max(x0, 0.0)) * max(0.0, min(y1, H) - max(y0, 0.0))
        if inside >= 0.92 * (x1 - x0) * (y1 - y0):
            return m
        m *= 0.8
    return 0.0


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "tool"


def _band(mean: float, std: float, rel: float, floor: float, lo_min: float = 0.0, hi_max: float | None = None):
    m = max(4.0 * std, rel * abs(mean), floor)
    lo, hi = max(lo_min, mean - m), mean + m
    if hi_max is not None:
        hi = min(hi_max, hi)
    return _r(lo, 3), _r(hi, 3)


def _presence(c: Candidate, roi: dict[str, Any], what: str, action: str, name: str, frame: Pose2D,
              fixture: str | None, tid: str, pct: tuple[float, float] | None = None) -> ToolSpec:
    m = c.metrics
    mean, std = (pct if pct else (m.get("pct_mean", 0.0), m.get("pct_std", 0.0)))
    lo, hi = _band(mean, std, 0.3, 2.0, 0.5, 100.0)
    bright = c.contrast > 0
    return ToolSpec(id=tid, type="presence.area", name=name, fixture=fixture, roi=to_roi(roi, frame),
                    params={"mode": "bright" if bright else "dark", "threshold": _r(m["threshold"], 1)},
                    limits={"area_pct": Limits(lo=lo, hi=hi, unit="%")},
                    reasons=[Reason(code=value_code("presence.area", "area_pct"), text=what, action=action)])


def _texts(c: Candidate) -> tuple[str, str, str]:
    """(check name, reason text, corrective action) per candidate."""
    n = c.name
    base = n.split(" ")[0]
    if c.kind == "slot_group":
        cnt = c.metrics.get("count", 0)
        if c.metrics.get("count_ok"):
            return (f"{n} slots ({cnt})", f"{n}: slot missing, blocked or extra",
                    f"Check {n.lower()} for flash or blocked slots; reject the part if a slot is closed.")
        return (f"{n} present", f"{n} blocked or missing", f"Check {n.lower()} is open and free of flash.")
    if c.kind == "label":
        return (f"{n} present", f"{n} missing or misplaced",
                f"Apply {n.lower()} in its marked position and orientation, then re-inspect.")
    if c.kind == "code":
        return (f"{n} read", f"{n} not readable", "Check the label print / replace the label; clean the lens.")
    if c.kind == "colour":
        return ("Part colour" if c.metrics.get("role") == "part" else f"{n} colour", f"Wrong colour at {n.lower()}",
                "Check paint / material matches the ordered variant; segregate wrong-colour parts.")
    if c.kind == "circle":
        return (f"{n} diameter", f"{n} diameter out of tolerance",
                f"Check {n.lower()}: measure it, check the punch / drill or plug; quarantine the batch.")
    if c.kind == "edge":
        return (f"{n} position", f"{n} out of position",
                "Check the part is fully seated and the flange is formed correctly; measure the part.")
    if c.kind == "edge_pair":
        return (n, f"{n} out of tolerance", f"Measure {n.lower()}; check the forming / trimming tool.")
    if base == "Hole":
        return (f"{n} present", f"{n} blocked, missing or filled", f"Check {n.lower()} is punched and free of debris.")
    if base == "Slot":
        return (f"{n} present", f"{n} blocked or missing", f"Check {n.lower()} is open and free of flash.")
    if base == "Tab":
        return (f"{n} present", f"{n} missing or bent", f"Check {n.lower()} is present and not bent.")
    return (f"{n} present", f"{n} missing or not seated", f"Fit {n.lower()} / press it fully home, then re-inspect.")


def propose_one(c: Candidate, s: float, frame: Pose2D, fixture: str | None, image_wh: tuple[int, int],
                tid: str | None = None) -> dict[str, Any] | None:
    """One proposal for one candidate (None when no usable ROI fits the image)."""
    m = c.metrics
    W, H = image_wh
    name, what, action = _texts(c)
    tid = tid or _slug(name.replace(" present", "").replace(" read", "_code"))
    roi_px = fit_inside(m.get("roi_px") or c.shape, W, H)
    if roi_px is None:
        return None
    alt = None
    resources: dict[str, Any] = {}
    spec: ToolSpec
    if c.kind == "locator":
        name, tid = "Part locator", "locator"
        margin = _search_margin(roi_px, W, H, max(40.0, 0.12 * max(roi_px["w"], roi_px["h"])))
        # top pyramid level ~20 px: a whole-part template then matches in ~50 ms instead of ~120 ms
        levels = int(min(5, max(2, math.floor(math.log2(max(2.0, min(roi_px["w"], roi_px["h"]) / 20.0))) + 1)))
        search = {"search_area": "roi", "search_margin_mm": _r(margin / s, 2)} if margin else {"search_area": "image"}
        spec = ToolSpec(id=tid, type="locate.pattern", name=name, fixture=None,
                        roi=to_roi(roi_px, Pose2D(0.0, 0.0, 0.0, s)),
                        params={"angle_range_deg": 10.0, **search, "pyramid_levels": levels},
                        limits={"score": Limits(lo=0.6)},
                        reasons=[Reason(code=value_code("locate.pattern", "score"), text="Part not found or not seated",
                                        action="Check the part is present and fully seated; clean the lens; re-teach "
                                               "the locator after a design change."),
                                 Reason(code=20, text="Part not found",
                                        action="Check the part is present, the right variant and fully seated.")])
    elif c.kind in ("bright_blob", "dark_blob", "label") or (c.kind == "slot_group" and not m.get("count_ok")):
        spec = _presence(c, roi_px, what, action, name, frame, fixture, tid)
    elif c.kind == "slot_group":
        n = int(m["count"])
        spec = ToolSpec(id=tid, type="presence.blob_count", name=name, fixture=fixture, roi=to_roi(roi_px, frame),
                        params={"polarity": "bright" if c.contrast > 0 else "dark", "threshold_mode": "fixed",
                                "threshold": _r(m["threshold"], 1), "min_area_mm2": _r(m["area_lo_px"] / s / s, 4),
                                "max_area_mm2": _r(m["area_hi_px"] / s / s, 4), "exclude_border": False},
                        limits={"count": Limits(lo=n - 0.5, hi=n + 0.5)},
                        reasons=[Reason(code=value_code("presence.blob_count", "count"), text=what, action=action)])
        pres = m.get("presence_roi_px")
        pres = fit_inside(pres, W, H) if pres else None
        if pres is not None:
            alt = _presence(c, pres, f"{c.name} blocked or missing", action, f"{c.name} present", frame, fixture,
                            tid).model_dump(mode="json")
    elif c.kind == "circle":
        r = roi_px["r"]
        d = 2.0 * r
        spec = ToolSpec(id=tid, type="measure.circle", name=name, fixture=fixture, roi=to_roi(roi_px, frame),
                        params={"r_min_mm": _r(0.6 * r / s), "r_max_mm": _r(1.4 * r / s),
                                "polarity": "falling" if c.contrast > 0 else "rising",
                                "min_contrast": _r(max(5.0, min(15.0, 0.45 * abs(c.contrast))), 1)},
                        limits={"diameter_mm": Limits(lo=_r(0.6 * d / s), hi=_r(1.4 * d / s), unit="mm")},
                        reasons=[Reason(code=value_code("measure.circle", "diameter_mm"), text=what, action=action),
                                 Reason(code=20, text=f"{c.name} not found",
                                        action=f"Check {c.name.lower()} is present and not blocked.")])
        pres = m.get("presence_roi_px")
        pres = fit_inside(pres, W, H) if pres else None
        if pres is not None:
            alt = _presence(c, pres, f"{c.name} missing or blocked", action, f"{c.name} present", frame, fixture,
                            tid).model_dump(mode="json")
    elif c.kind == "code":
        spec = ToolSpec(id=tid, type="code.read", name=name, fixture=fixture, roi=to_roi(roi_px, frame),
                        params={"formats": [m.get("format", "DataMatrix")]},
                        reasons=[Reason(code=20, text=what, action=action),
                                 Reason(code=21, text=f"{c.name} text does not match",
                                        action="Wrong label or part: check the part number / variant.")])
    elif c.kind == "colour":
        expected = "Part colour" if m.get("role") == "part" else f"{c.name}"
        lab = m.get("lab") or [50.0, 0.0, 0.0]
        resources = {"colors": [{"name": expected, "L": _r(lab[0], 2), "a": _r(lab[1], 2), "b": _r(lab[2], 2),
                                 "n_images": 1, "spread_de": 0.0}]}
        spec = ToolSpec(id=tid, type="color.id", name=name, fixture=fixture, roi=to_roi(roi_px, frame),
                        params={"expected": expected, "max_de": 6.0},
                        reasons=[Reason(code=21, text=what, action=action),
                                 Reason(code=20, text=f"Colour at {c.name.lower()} not identified", action=action)])
    elif c.kind == "edge":
        w = roi_px["w"]
        tol = max(4.0, 0.2 * w)
        spec = ToolSpec(id=tid, type="edge.position", name=name, fixture=fixture, roi=to_roi(roi_px, frame),
                        params={"polarity": "rising", "select": "strongest",
                                "min_contrast": _r(max(5.0, min(15.0, 0.45 * abs(c.contrast))), 1)},
                        limits={"position_mm": Limits(lo=_r((w / 2 - tol) / s), hi=_r((w / 2 + tol) / s), unit="mm")},
                        reasons=[Reason(code=value_code("edge.position", "position_mm"), text=what, action=action),
                                 Reason(code=20, text=f"{c.name} not found",
                                        action="Check the part is seated and the flange / edge is present.")])
    elif c.kind == "edge_pair":
        wpx = m["width_px"]
        tol = max(3.0, 0.15 * wpx)
        spec = ToolSpec(id=tid, type="edge.width", name=name, fixture=fixture, roi=to_roi(roi_px, frame),
                        params={"polarity_start": m["polarity_start"], "polarity_end": m["polarity_end"],
                                "select": "strongest", "min_contrast": _r(max(5.0, min(15.0, 0.45 * abs(c.contrast))), 1)},
                        limits={"width_mm": Limits(lo=_r((wpx - tol) / s), hi=_r((wpx + tol) / s), unit="mm")},
                        reasons=[Reason(code=value_code("edge.width", "width_mm"), text=what, action=action),
                                 Reason(code=20, text=f"{c.name}: first edge not found",
                                        action="Check part seating and lighting."),
                                 Reason(code=21, text=f"{c.name}: second edge not found",
                                        action="Check part seating and lighting.")])
    else:
        return None
    default_on = c.kind == "locator" or (c.score >= 0.6 and c.stability >= 0.7 and c.kind not in ("edge", "edge_pair")) \
        or (c.kind in ("code", "label") and c.score >= 0.4)
    return {"candidate_id": c.id, "kind": c.kind, "name": spec.name, "score": _r(c.score, 3),
            "tool": spec.model_dump(mode="json"), "roi_px": {k: (_r(v, 2) if isinstance(v, float) else v)
                                                             for k, v in roi_px.items()},
            "fixture": spec.fixture, "resources": resources, "alt": alt, "select": bool(default_on)}


def propose(scan: ScanResult | list[Candidate], *, px_per_mm: float = 1.0, image_size: tuple[int, int] | None = None,
            frame: Pose2D | None = None, fixture_id: str | None = None,
            include_locator: bool = True) -> list[dict[str, Any]]:
    """Proposals for all candidates. Default frame: the proposed locator's (fixture "locator"); pass frame +
    fixture_id to use an existing locator's pose on the scanned image; no locator at all -> image frame."""
    cands = scan.candidates if isinstance(scan, ScanResult) else list(scan)
    if image_size is None:
        if not isinstance(scan, ScanResult):
            raise ValueError("image_size is needed when proposing from a candidate list")
        image_size = scan.image_size
    s = float(px_per_mm) if px_per_mm and px_per_mm > 0 else 1.0
    loc = next((c for c in cands if c.kind == "locator"), None)
    out: list[dict[str, Any]] = []
    if frame is not None and fixture_id:
        fix, fr = fixture_id, frame
    elif loc is not None and include_locator:
        lp = propose_one(loc, s, Pose2D(0.0, 0.0, 0.0, s), None, image_size)
        if lp is not None:
            out.append(lp)
            roi = lp["roi_px"]
            fix, fr = "locator", Pose2D(float(roi["cx"]), float(roi["cy"]), 0.0, s)
        else:
            fix, fr = None, Pose2D(0.0, 0.0, 0.0, s)
    else:
        fix, fr = None, Pose2D(0.0, 0.0, 0.0, s)
    used = {p["tool"]["id"] for p in out}
    for c in cands:
        if c.kind == "locator":
            continue
        p = propose_one(c, s, fr, fix, image_size)
        if p is None:
            continue
        base, k = p["tool"]["id"], 2
        while p["tool"]["id"] in used:
            p["tool"]["id"] = f"{base}_{k}"
            k += 1
        if p["alt"]:
            p["alt"]["id"] = p["tool"]["id"]
        used.add(p["tool"]["id"])
        out.append(p)
    return out
