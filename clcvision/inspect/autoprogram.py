"""Make an inspection program from a part map: a DRAFT (never approved or activated) whose tools come from the
features the user accepted, with tolerances from the map and a note on each tool saying where it came from.

    prog, report = make_program(pm, image, features=["F001", "F005"], name="Bracket LH", number=31)
    ctx.programs.save_draft(prog, user)            # the route does this (engineer+, audited)

Tools (as the night-2 arch-liner recipe, clcvision.setup.arch_liner, and the scanner's builder, scan.build):
  image_quality   quality.image over the part, limits relaxed to gross changes (scan.build._relax_quality)
  locator         locate.pattern on the part (outline box), the fixture of everything below
  code_N          code.read with the decoded content as an expected pattern (date and serial left free)
  label_N         code.find (labels) - the label is there
  clip_model/clip_count  one taught clip template + presence.pattern_count with the exact clip count
  hole_N          presence.area (the opening is open) + hole_N_dia measure.circle (round holes >= 12 px)
  slot_N          presence.area
  part_colour     color.id against the colour measured on this picture (catalogue of one, dE00 8)
  outline         compare.template on the part (taught on this picture), loose
  surface         a surface.* tool from lane DEFECT, only when such a type is registered
Every tool is run on the source picture; a tool that does not pass there is dropped with a note, so the draft runs
OK on its own source picture (report["source_run"]).
"""
from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

from ..engine import TeachError, execute, teach_tool, tool_types
from ..model.program import CameraRole, Limits, Program, Reason, ROISpec, ToolSpec
from ..model.status import ToolStatus, TotalStatus
from ..scan.build import _relax_quality, merge_resources, quality_gate
from ..tools.options import with_new_program_options
from .detect.base import to_bgr8
from .identify import PART_REF_KEY, part_reference

ROLE = "main"
MAX_HOLES = 8
MAX_SLOTS = 4
MAX_LABELS = 4


class AutoProgramError(ValueError):
    """Nothing to build from (no part, no accepted features)."""


# ------------------------------------------------------------------------------------------------ plan
def _default_on(f: dict[str, Any]) -> bool:
    t, c = f["type"], f["confidence"]
    if t == "code":
        return bool(f["content"]) or c >= 0.5
    if t == "label":
        return c >= 0.6
    if t == "clip":
        return f["subtype"] == "repeated"
    if t == "hole":
        return f["subtype"] == "round" and c >= 0.6
    if t == "slot":
        return c >= 0.65
    if t == "color":
        return bool(f["details"].get("main"))
    return False


TOOL_FOR = {"code": "code.read", "label": "code.find", "clip": "presence.pattern_count", "hole": "presence.area",
            "slot": "presence.area", "color": "color.id"}


def plan(pm: dict[str, Any]) -> list[dict[str, Any]]:
    """The tools a program would get, one row per usable feature, with the default choice (for the UI)."""
    rows = [{"feature_id": None, "kind": "image quality", "tool_type": "quality.image", "default": True,
             "fixed": True, "title": "Image quality gate (lights, lens, focus)"},
            {"feature_id": None, "kind": "locator", "tool_type": "locate.pattern", "default": True, "fixed": True,
             "title": "Locator on the part (fixture for every other tool)"}]
    for f in pm.get("features", []):
        if f["type"] not in TOOL_FOR:
            continue
        if f["type"] == "clip" and f["subtype"] not in ("repeated", "possible"):
            continue
        if f["type"] == "color" and not f["details"].get("main"):
            continue
        tool = TOOL_FOR[f["type"]] if not (f["type"] == "code" and not f["content"]) else "code.find"
        fmt = {"DataMatrix": "Data Matrix", "QRCode": "QR code"}.get(f["subtype"], f["subtype"])
        title = {"code": (f"Read the {fmt} ({f['content'][:24]})" if f["content"] else
                          "Code present (not readable in this picture)"),
                 "label": "Label present", "clip": "Clip count" if f["subtype"] == "repeated" else "Possible clip",
                 "hole": "Hole open" + (" and its diameter" if f["subtype"] == "round" else ""),
                 "slot": "Slot open", "color": f"Part colour {f['content']}"}[f["type"]]
        rows.append({"feature_id": f["id"], "kind": f["type"], "tool_type": tool, "default": _default_on(f),
                     "fixed": False, "title": title})
    if pm.get("outline"):
        rows.append({"feature_id": "outline", "kind": "outline", "tool_type": "compare.template", "default": True,
                     "fixed": False, "title": "Outline / template compare of the whole part"})
    surf = surface_types()
    if surf:
        rows.append({"feature_id": "surface", "kind": "surface", "tool_type": surf[0], "default": True,
                     "fixed": False, "title": "Surface defects (scratches, spots, dents)"})
    return rows


def surface_types() -> list[str]:
    try:
        return sorted(t["type"] for t in tool_types() if str(t["type"]).startswith("surface."))
    except Exception:  # noqa: BLE001
        return []


# ------------------------------------------------------------------------------------------------ helpers
def code_pattern(text: str, parsed: dict[str, Any] | None = None) -> tuple[str, str]:
    """(expected regex, why) for a decoded code: what identifies the part stays fixed, dates and serials free."""
    parsed = parsed or {}
    f = parsed.get("fields") or {}
    if parsed.get("scheme") == "liner label" and f.get("Part") and f.get("Paint code"):
        return (rf"\d{{5}}[A-Z]{re.escape(f['Part'])}{re.escape(f['Paint code'])}\d{{6}}",
                f"part {f['Part']} and paint {f['Paint code']} fixed; date code, plant letter and serial free")
    pattern = re.escape(text)
    free = []
    for key in ("Serial number", "Batch / lot", "Production date", "Expiry", "Packaging date", "Best before",
                "Count", "Secondary serial"):
        v = f.get(key)
        if v and v in text:
            pattern = pattern.replace(re.escape(v), r"[A-Za-z0-9\-]{%d,%d}" % (max(1, len(v) - 2), len(v) + 2), 1)
            free.append(key.lower())
    if free:
        return pattern, "fixed except " + ", ".join(free)
    m = re.search(r"(\d{4,})$", text)
    if m and len(text) >= 10:
        n = len(m.group(1))
        return re.escape(text[:m.start()]) + r"\d{%d}" % n, f"fixed except the last {n} digits (serial)"
    return pattern, "exact content"


def _box_of(poly: Any, grow: float = 1.0, minimum: float = 8.0) -> tuple[float, float, float, float]:
    p = np.asarray(poly, np.float64).reshape(-1, 2)
    x0, y0 = p.min(axis=0)
    x1, y1 = p.max(axis=0)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    w, h = max(minimum, (x1 - x0) * grow), max(minimum, (y1 - y0) * grow)
    return cx, cy, w, h


class _Frame:
    """Image px -> program ROI units (part mm when px_per_mm is known, else px) relative to the locator centre."""

    def __init__(self, lcx: float, lcy: float, s: float) -> None:
        self.lcx, self.lcy, self.s = lcx, lcy, s

    def rect(self, cx: float, cy: float, w: float, h: float, angle: float = 0.0) -> ROISpec:
        s = self.s
        return ROISpec(shape="rect", cx=round((cx - self.lcx) / s, 3), cy=round((cy - self.lcy) / s, 3),
                       w=round(w / s, 3), h=round(h / s, 3), angle_deg=round(float(angle), 2))

    def circle(self, cx: float, cy: float, r: float) -> ROISpec:
        s = self.s
        return ROISpec(shape="circle", cx=round((cx - self.lcx) / s, 3), cy=round((cy - self.lcy) / s, 3),
                       r=round(r / s, 3))


def _pyramid(w: float, h: float) -> int:
    return int(np.clip(round(math.log2(max(w, h) / 60.0)), 2, 5)) if max(w, h) > 60 else 1


def _teach(prog: Program, tid: str, img: dict[str, np.ndarray], notes: list[str]) -> bool:
    temp = prog.model_copy(deep=True)
    temp.tool(tid).enabled = True
    try:
        out = teach_tool(temp, tid, [img])
    except TeachError as exc:
        notes.append(f"{tid}: could not be taught ({exc}).")
        return False
    spec = out.spec.model_copy(deep=True)
    spec.enabled = prog.tool(tid).enabled
    spec.gating = prog.tool(tid).gating
    prog.tools = [spec if t.id == tid else t for t in prog.tools]
    prog.resources = merge_resources(prog.resources or {}, out.resources or {})
    return True


def _results(prog: Program, img: dict[str, np.ndarray]) -> tuple[Any, dict[str, Any]]:
    ex = execute(prog, img)
    return ex, {r.tool_id: r for r in ex.tools}


# ------------------------------------------------------------------------------------------------ build
def make_program(pm: dict[str, Any], image: np.ndarray, *, features: list[str] | None = None, name: str,
                 number: int, part_numbers: list[str] | None = None, author: str = "",
                 capture_id: str | None = None, imaging: dict[str, Any] | None = None,
                 imaging_camera: str | None = None, verify_orientation: bool = False) -> tuple[Program, dict[str, Any]]:
    img = {ROLE: to_bgr8(image) if image.ndim == 3 else image}
    h, w = image.shape[:2]
    by_id = {f["id"]: f for f in pm.get("features", [])}
    if features is None:
        chosen = [f for f in pm.get("features", []) if _default_on(f)]
        want_outline, want_surface = bool(pm.get("outline")), True
    else:
        chosen = [by_id[i] for i in features if i in by_id]
        want_outline, want_surface = "outline" in features, "surface" in features
    ppm = pm.get("px_per_mm")
    s = float(ppm) if ppm else 1.0
    notes: list[str] = []
    dropped: list[dict[str, str]] = []
    # the part box: outline, else region, else whole picture
    src = pm.get("outline") or pm.get("region") or [[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]]
    orientation_view = None
    if verify_orientation:
        from .orientation_training import require_proof, review_map

        orientation_view = review_map(img[ROLE], pm)
    pcx, pcy, pw, ph = _box_of(src, 1.04, 32.0)
    pw, ph = min(pw, float(w)), min(ph, float(h))
    pcx = float(np.clip(pcx, pw / 2.0, w - pw / 2.0))
    pcy = float(np.clip(pcy, ph / 2.0, h - ph / 2.0))
    box = (int(pcx - pw / 2), int(pcy - ph / 2), int(pcx + pw / 2), int(pcy + ph / 2))
    fr = _Frame(pcx, pcy, s)
    unit = "mm" if ppm else "px"
    notes_of: dict[str, str] = {"image_quality": "Watches the camera (lights, lens, focus); limits relaxed from this picture."}

    def ts(note: str = "", **kw: Any) -> ToolSpec:
        notes_of[kw["id"]] = note
        return ToolSpec(**kw)

    tools: list[ToolSpec] = [quality_gate(box, s, "image_quality")]
    tools.append(ts(
        id="locator", type="locate.pattern", name="Part locator", fixture=None,
        roi=ROISpec(shape="rect", cx=round(pcx / s, 3), cy=round(pcy / s, 3), w=round(pw / s, 3), h=round(ph / s, 3)),
        params={"angle_range_deg": 10.0, "search_area": "roi", "search_margin_mm": round(0.1 * max(pw, ph) / s, 2),
                "pyramid_levels": _pyramid(pw, ph)},
        limits={"score": Limits(lo=0.6)}, note="The part (outline box of the part map); every tool below follows it.",
        reasons=[Reason(code=1, text="Part not found", action="Check the part is in the fixture and in view.")]))
    origin: dict[str, str] = {}
    n_code = n_label = n_hole = n_slot = 0
    for f in chosen:
        t = f["type"]
        if t == "code":
            n_code += 1
            tid = f"code_{n_code}"
            host = next((lab for lab in pm.get("features", []) if lab["type"] == "label"
                         and _inside(f["center"], lab["polygon"])), None)
            if host is not None:
                cx, cy, bw, bh = _box_of(host["polygon"], 1.5)
            else:
                cx, cy, bw, bh = _box_of(f["polygon"], 2.5)
            code_area = f["size_px"][0] * max(f["size_px"][1], 1.0)
            if bw * bh < 4.0 * code_area:
                k = math.sqrt(4.2 * code_area / (bw * bh))
                bw, bh = bw * k, bh * k
            if f["content"]:
                regex, why = code_pattern(f["content"], f["details"].get("parsed"))
                module = f["details"].get("module_px") or 99
                tools.append(ts(
                    id=tid, type="code.read", name=f"{f['subtype']} code", fixture="locator",
                    roi=fr.rect(cx, cy, bw, bh),
                    params={"formats": [f["subtype"]], "expected_regex": regex, "search": "roi",
                            "presence": "required", "upscale_3x": bool(module < 3.0)},
                    note=f"From {f['id']}: read {f['content']!r}; expected pattern {why}."))
            else:
                tools.append(ts(
                    id=tid, type="code.find", name="Code / label present", fixture="locator",
                    roi=fr.rect(cx, cy, bw, bh), params={"kinds": "any"}, limits={"count": Limits(lo=1)},
                    note=f"From {f['id']}: the code was not readable in the source picture, so the program only "
                          "checks it is there. Frame it at 4 px per module to read it."))
            origin[tid] = f["id"]
        elif t == "label" and n_label < MAX_LABELS:
            if any(c["type"] == "code" and _inside(c["center"], f["polygon"]) for c in chosen):
                continue                   # its code tool already proves the label is there
            n_label += 1
            tid = f"label_{n_label}"
            cx, cy, bw, bh = _box_of(f["polygon"], 1.6)
            tools.append(ts(
                id=tid, type="code.find", name=f"{f['subtype'].capitalize()} present", fixture="locator",
                roi=fr.rect(cx, cy, bw, bh), params={"kinds": "any"}, limits={"count": Limits(lo=1)},
                note=f"From {f['id']}: {f['subtype']} {f['size_px'][0]:.0f} x {f['size_px'][1]:.0f} px."))
            origin[tid] = f["id"]
        elif t in ("hole", "slot"):
            if t == "hole" and n_hole >= MAX_HOLES or t == "slot" and n_slot >= MAX_SLOTS:
                continue
            if t == "hole":
                n_hole += 1
                tid = f"hole_{n_hole}"
            else:
                n_slot += 1
                tid = f"slot_{n_slot}"
            det = f["details"]
            inside, surface = det.get("inside_grey"), det.get("surface_grey")
            mode = "bright" if inside is not None and surface is not None and inside > surface else "dark"
            thr = round((inside + surface) / 2.0, 1) if inside is not None and surface is not None else 128.0
            if t == "hole" and f["subtype"] == "round":
                d = float(det.get("diameter_px") or f["size_px"][0])
                roi = fr.circle(f["center"][0], f["center"][1], 0.4 * d)
            else:
                cx, cy, bw, bh = _box_of(f["polygon"], 0.8, 4.0)
                roi = fr.rect(cx, cy, bw, bh)
            tools.append(ts(
                id=tid, type="presence.area", name=f"{t.capitalize()} open", fixture="locator", roi=roi,
                params={"mode": mode, "threshold": thr}, limits={"area_pct": Limits(lo=50.0, unit="%")},
                note=f"From {f['id']}: {mode} opening (inside grey {inside}, surface {surface})."))
            origin[tid] = f["id"]
            if t == "hole" and f["subtype"] == "round" and float(det.get("diameter_px") or 0) >= 12.0:
                r = float(det["diameter_px"]) / 2.0
                tools.append(ts(
                    id=f"{tid}_dia", type="measure.circle", name="Hole diameter", fixture="locator",
                    roi=fr.circle(f["center"][0], f["center"][1], 1.7 * r),
                    params={"r_min_mm": round(0.7 * r / s, 3), "r_max_mm": round(1.35 * r / s, 3)},
                    note=f"From {f['id']}: diameter {2 * r:.1f} px; tolerance set from the source picture."))
                origin[f"{tid}_dia"] = f["id"]
        elif t == "color" and f["details"].get("main"):
            roi = _colour_patch(pm, f)
            if roi is None:
                notes.append(f"{f['id']}: no calm patch of the part colour away from labels; colour check left out.")
                continue
            cx, cy, side = roi
            lab = f["details"].get("lab") or [50.0, 0.0, 0.0]
            cname = (f["content"] or "part colour")[:40]
            tools.append(ts(
                id="part_colour", type="color.id", name="Part colour", fixture="locator",
                roi=fr.rect(cx, cy, side, side), params={"expected": cname, "max_de": 8.0},
                note=f"From {f['id']}: {f['content']}; the colour is measured on this picture (catalogue of one, "
                      "dE00 8). Teach the paint on more parts before relying on it."))
            tools[-1].params["_lab"] = lab
            origin["part_colour"] = f["id"]
    clips = [f for f in chosen if f["type"] == "clip"]
    if clips:
        tools += _clip_tools(clips, fr, s, origin, ts)
    if want_outline and pm.get("outline"):
        op = np.asarray(pm["outline"], np.float64)
        oc = op.mean(axis=0)
        op = oc + (op - oc) * 0.97
        step = max(1, len(op) // 60)
        pts = [(round((x - pcx) / s, 3), round((y - pcy) / s, 3)) for x, y in op[::step]]
        import cv2
        area = float(cv2.contourArea(op.astype(np.float32)))
        tools.append(ts(
            id="outline", type="compare.template", name="Outline / template compare", fixture="locator",
            roi=ROISpec(shape="polygon", points=pts),
            params={"abs_threshold": 45.0, "var_threshold": 3.0, "segment_px": 16, "normalize_mean": True,
                    "min_defect_px": int(max(40, 0.002 * area))},
            limits={"defect_area_px": Limits(hi=round(0.02 * area, 1))},
            note="Compares the part inside its outline with this picture (loose: 2 % of the part may differ). "
                 "Teach it on more OK parts before production."))
        origin["outline"] = "outline"
    surf = surface_types()
    if want_surface and surf:
        tools.append(ts(id="surface", type=surf[0], name="Surface defects", fixture="locator",
                              roi=fr.rect(pcx, pcy, pw * 0.9, ph * 0.9),
                              note="Surface defect check (lane DEFECT tool) over the part."))
        origin["surface"] = "surface"
    lab_hint = {}
    for t in tools:
        if "_lab" in t.params:
            lab_hint[t.id] = t.params.pop("_lab")
    parts = list(part_numbers or [])
    for p in (pm.get("summary") or {}).get("part_numbers") or []:
        if p not in parts:
            parts.append(p)
    prog = Program(number=int(number), name=name, part_numbers=parts[:8],
                   cameras=[CameraRole(role=ROLE, nominal_mm_per_px=round(1.0 / ppm, 6) if ppm else None)],
                   tools=tools, max_cycle_ms=1500, resources={}, author=author,
                   notes=f"Made from the part map of capture {capture_id or pm.get('capture') or '?'} "
                         f"({(pm.get('summary') or {}).get('text', '')}). ROI units: {unit}. Draft: check and "
                         "teach on more parts before approval.")
    prog.resources = {"colors": [{"name": prog.tool("part_colour").params["expected"], "L": lab_hint["part_colour"][0],
                                  "a": lab_hint["part_colour"][1], "b": lab_hint["part_colour"][2]}]} \
        if prog.tool("part_colour") is not None else {}
    prog.resources = with_new_program_options(prog.resources)     # lane SPEED2: new programs use the speed options
    _teach(prog, "locator", img, notes)
    if prog.tool("clip_model") is not None and not _teach(prog, "clip_model", img, notes):
        _drop(prog, ["clip_model", "clip_count"], dropped, "the clip template could not be taught")
    if prog.tool("outline") is not None and not _teach(prog, "outline", img, notes):
        _drop(prog, ["outline"], dropped, "the template could not be taught")
    report = _settle(prog, img, notes, dropped, notes_of)
    if orientation_view is not None:
        label = next((t for t in prog.tools if t.type == "code.read" and t.enabled and t.gating
                      and t.params.get("formats") == ["DataMatrix"] and t.params.get("expected_regex")), None)
        if label is None:
            raise AutoProgramError("The view shows the orientation, but no selected Data Matrix could be read. "
                                   "Capture a sharper label view or select its decoded code before teaching.")
        prog.resources["required_checks"] = {label.id: {
            "type": label.type, "camera_role": label.camera_role, "fixture": label.fixture, "minimums": {},
            "fixed_params": {k: label.params[k] for k in ("formats", "expected_regex", "presence")},
        }}
        require_proof(prog, img[ROLE], orientation_view)
        report["orientation_training"] = orientation_view
        source, _ = _results(prog, img)
        if not any(t.tool_id == "locator" and t.status.name == "OK" for t in source.tools):
            from .orientation_training import OrientationViewError

            raise OrientationViewError("The taught landmarks did not pass on the master: " +
                                       next((t.message for t in source.tools if t.tool_id == "locator"), "no locator result"))
        report["source_run"] = _source_report(source)
    prog.notes += "\n" + "\n".join(f"{t.id}: {notes_of[t.id]}" for t in prog.tools if notes_of.get(t.id))
    prog.resources = {**(prog.resources or {}), PART_REF_KEY: part_reference(pm)}
    report.update({"origin": origin, "notes": notes, "dropped": dropped, "unit": unit, "box": list(box),
                   "tools": [{"id": t.id, "type": t.type, "name": t.name, "from": origin.get(t.id),
                              "enabled": t.enabled, "notes": notes_of.get(t.id, "")} for t in prog.tools]})
    # lane PIN: the camera's full imaging state (exposure, gain, white balance, ...) - the station writes and keeps it
    if imaging:
        from ..fleet.imaging import pin_program
        prog = pin_program(prog, ROLE, dict(imaging), source="Make program", serial=imaging_camera)
        notes.append(f"Camera picture settings recorded from {imaging_camera or 'the camera'} "
                     f"({', '.join(sorted(imaging))}): the station keeps them before every inspection.")
    report["imaging"] = {"keys": sorted(imaging or {}), "values": dict(imaging or {}), "camera": imaging_camera}
    return prog, report


def _inside(pt: Any, poly: Any) -> bool:
    import cv2
    p = np.asarray(poly, np.float32)
    return p.shape[0] >= 3 and cv2.pointPolygonTest(p, (float(pt[0]), float(pt[1])), False) >= 0


def _colour_patch(pm: dict[str, Any], f: dict[str, Any]) -> tuple[float, float, float] | None:
    """A square inside the colour region and the outline, away from labels, codes and other features."""
    import cv2
    poly = np.asarray(f["polygon"], np.float64)
    x0, y0 = poly.min(axis=0)
    x1, y1 = poly.max(axis=0)
    k = min(1.0, 400.0 / max(1.0, max(x1 - x0, y1 - y0)))
    W, H = int((x1 - x0) * k) + 3, int((y1 - y0) * k) + 3

    def to(p: Any) -> np.ndarray:
        return np.round((np.asarray(p, np.float64) - [x0, y0]) * k).astype(np.int32)

    m = np.zeros((H, W), np.uint8)
    cv2.fillPoly(m, [to(poly)], 255)
    if pm.get("outline"):
        o = np.zeros_like(m)
        cv2.fillPoly(o, [to(pm["outline"])], 255)
        m &= o
    for g in pm.get("features", []):
        if g["type"] in ("color", "edge") or len(g["polygon"]) < 3:
            continue
        cv2.fillPoly(m, [to(g["polygon"])], 0)
        c = np.asarray(g["polygon"], np.float64)
        cc = c.mean(axis=0)
        cv2.fillPoly(m, [to(cc + (c - cc) * 1.4)], 0)
    if not m.any():
        return None
    dist = cv2.distanceTransform(m, cv2.DIST_L2, 5)
    _, dmax, _, loc = cv2.minMaxLoc(dist)
    if dmax < 3:
        return None
    side = min(2.0 * dmax / math.sqrt(2.0) * 0.9 / k, 120.0)
    return x0 + loc[0] / k, y0 + loc[1] / k, max(8.0, side)


def _clip_tools(clips: list[dict[str, Any]], fr: _Frame, s: float, origin: dict[str, str], ts: Any) -> list[ToolSpec]:
    repeated = [c for c in clips if c["subtype"] == "repeated"]
    use = repeated or clips
    model = max(use, key=lambda c: c["confidence"])
    cx, cy, bw, bh = _box_of(model["polygon"], 1.25, 12.0)
    tools = [ts(id="clip_model", type="locate.pattern", name="Clip template", fixture=None,
                      roi=ROISpec(shape="rect", cx=round(cx / s, 3), cy=round(cy / s, 3), w=round(bw / s, 3),
                                  h=round(bh / s, 3)),
                      params={"angle_range_deg": 10.0, "search_area": "roi", "pyramid_levels": _pyramid(bw, bh)},
                      enabled=False, gating=False, note=f"Template of one clip ({model['id']}) for the clip count.")]
    allpts = np.concatenate([np.asarray(c["polygon"], np.float64) for c in use])
    acx, acy, aw, ah = _box_of(allpts, 1.0, 12.0)
    aw, ah = aw + 1.2 * bw, ah + 1.2 * bh
    n = len(use)
    tools.append(ts(
        id="clip_count", type="presence.pattern_count", name="Clip count", fixture="locator",
        roi=fr.rect(acx, acy, aw, ah),
        params={"model": "clip_model", "min_score": 0.6, "angle_range_deg": 10.0, "max_count": n + 4},
        limits={"count": Limits(lo=n, hi=n)},
        note=f"From {', '.join(c['id'] for c in use)}: {n} look-alike clips; all must be there.",
        reasons=[Reason(code=1, text="Clip missing or extra", action="Check every clip is fitted.")]))
    origin["clip_model"] = model["id"]
    origin["clip_count"] = ",".join(c["id"] for c in use)
    return tools


def _drop(prog: Program, ids: list[str], dropped: list[dict[str, str]], why: str) -> None:
    for tid in ids:
        if prog.tool(tid) is not None:
            dropped.append({"id": tid, "type": prog.tool(tid).type, "why": why,
                            "name": getattr(prog.tool(tid), "name", "") or tid})
    prog.tools = [t for t in prog.tools if t.id not in ids]


def _settle(prog: Program, img: dict[str, np.ndarray], notes: list[str], dropped: list[dict[str, str]],
            notes_of: dict[str, str]) -> dict[str, Any]:
    """Run on the source picture; set the measured tolerances; drop what still does not pass there."""
    ex, res = _results(prog, img)
    for t in prog.tools:
        r = res.get(t.id)
        if r is None:
            continue
        v = r.values or {}
        if t.type == "color.id" and all(isinstance(v.get(k), (int, float)) for k in ("L", "a", "b")):
            prog.resources["colors"] = [{"name": t.params["expected"], "L": round(float(v["L"]), 3),
                                         "a": round(float(v["a"]), 3), "b": round(float(v["b"]), 3)}]
        elif t.type == "presence.area" and isinstance(v.get("area_pct"), (int, float)):
            t.limits = {"area_pct": Limits(lo=round(max(5.0, 0.6 * float(v["area_pct"])), 2), unit="%")}
        elif t.type == "measure.circle" and isinstance(v.get("diameter_mm"), (int, float)):
            d = float(v["diameter_mm"])
            tol = max(0.08 * d, 2.0 / (1.0 / max(1e-9, prog.cameras[0].nominal_mm_per_px or 1.0)))
            t.limits = {"diameter_mm": Limits(lo=round(d - tol, 3), hi=round(d + tol, 3))}
            notes_of[t.id] = notes_of.get(t.id, "") + f" Measured {d:.2f}; limits +/- {tol:.2f}."
        elif t.type == "presence.pattern_count" and isinstance(v.get("lowest_score"), (int, float)):
            lo = float(v["lowest_score"])
            if v.get("count") == (t.limits.get("count").lo if t.limits.get("count") else None):
                t.params["min_score"] = round(max(0.5, min(0.7, lo - 0.1)), 3)
        elif t.type == "locate.pattern" and t.id == "locator" and isinstance(v.get("score"), (int, float)):
            t.limits = {"score": Limits(lo=round(max(0.5, min(0.6, float(v["score"]) - 0.25)), 3))}
    runs = {r.tool_id: {"values": {k: x for k, x in (r.values or {}).items() if isinstance(x, (int, float))}}
            for r in ex.tools}
    relaxed = _relax_quality(prog, runs, lambda tid: tid == "image_quality")
    prog.tools = relaxed.tools
    for _ in range(3):
        ex, res = _results(prog, img)
        bad = [r for r in ex.tools if r.status != ToolStatus.OK and prog.tool(r.tool_id) is not None
               and prog.tool(r.tool_id).enabled and prog.tool(r.tool_id).gating]
        if not bad:
            break
        for r in bad:
            if r.tool_id == "locator":
                notes.append(f"The locator did not find the part on its own picture ({r.message}).")
                continue
            _drop(prog, [r.tool_id], dropped, f"did not pass on the source picture: {r.status.name} "
                                              f"{r.message or ''}".strip())
            if r.tool_id == "clip_count":
                _drop(prog, ["clip_model"], dropped, "its clip count was dropped")
    return {"source_run": _source_report(ex)}


def _source_report(ex: Any) -> dict[str, Any]:
    return {"total": ex.total.name, "ok": ex.total == TotalStatus.OK,
            "tools": [{"id": r.tool_id, "status": r.status.name, "message": r.message,
                       "time_ms": round(r.time_ms, 1)} for r in ex.tools]}
