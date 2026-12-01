r"""Arch liner recipe (night 2, lane SETUP, 2026-11-23): a complete program for the Rivian RH wheel arch liner
(Glacier White 2AW / Midnight 1AW) from master pictures of a good part on a FIXED camera (one image, camera role
"main", no aimed close-ups).

What it builds (the reference is program 12, the Midnight fixture program of 2026-11-22, without its PTZ aims):
  image_quality  quality.image over the part area (limits relaxed around the masters: it watches the camera)
  locator        locate.pattern taught on the part area of the first master (search around it, +/- 5 deg); position
                 limits around the master pose (the holder is fixed)
  dm_find        code.find (labels) over the whole part: the Data Matrix label, wherever it sits; its least area is
                 half the label's area on the master, so the date sticker and clips never count
  dm_code        code.read on the label (fixture dm_find), search anywhere, upscale_3x, expected text
                 \d{5}[A-Z]6303458<paint>\d{6} from the paint code decoded on the master
  part_colour    color.paint on clear paint next to the label, expected paint from the Data Matrix (and cross-checked
                 against the label's paint code at run time), taught on the masters
  dark part:     sticker_find code.find (labels, exclude_tools dm_find) + sticker_date text.read on it (sticker mode:
                 paper_only, confirm 2, date_max_future_days 1, all_labels_read). When code.find does not land on the
                 master's sticker (its 4 : 1 shape limit; the CLC sticker is about 3.96 : 1), sticker_date reads a
                 fixed area around the master's sticker instead (fixture locator) and the report says so.
  white part:    sticker_date text.read in labels mode over an area around the sticker found on the master (white on
                 white: no paper_only, no all_labels_read - the part itself is light).
  clip_N         presence.pattern_count at each spot clicked on the master; the templates are disabled
                 locate.pattern tools clip_tpl_N taught there (every clip counts against every template, as in P12).
Teaching only touches what must be taught (locator and clip templates, the paint catalogue, the quality limits):
teach_code would replace the expected text with a pattern generalised from one or two codes.
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Iterable
from typing import Any

import cv2
import numpy as np

from ..engine import TeachError, execute, teach_tool
from ..engine.render import render_overlays
from ..model.geometry import Pose2D
from ..model.program import CameraRole, Limits, Program, Reason, ROISpec, ToolSpec
from ..model.status import ToolStatus, TotalStatus
from ..scan.build import _relax_quality, _run, merge_resources, quality_gate
from ..tools.options import with_new_program_options
from ..tools.text import find_labels
from . import readability as R

ROLE = "main"
PAINTS = {"1AW": "Midnight", "2AW": "Glacier White"}
ALIASES = {"1aw": "1AW", "midnight": "1AW", "black": "1AW", "2aw": "2AW", "glacier white": "2AW", "white": "2AW",
           "glacier": "2AW"}
DARK = {"1AW"}
LABEL_PAINT_REGEX = r"\d{5}[A-Z]\d{7}(\d[A-Z]{2})\d{6}"
CLIP_TEMPLATE_PREFIX = "clip_tpl_"
PAPER_ONLY_MIN_EDGE_PX = 6.0     # text.read print_runs_off band is 4 px: keep paper_only only with 2 px to spare


class RecipeError(ValueError):
    """The masters cannot give a program (no image, part area too small...)."""


def dm_regex(paint_code: str | None) -> str:
    code = re.escape(paint_code) if paint_code else "(?:1AW|2AW)"
    return r"\d{5}[A-Z]6303458" + code + r"\d{6}"


def paint_code_of(text: str | None) -> str | None:
    m = re.fullmatch(LABEL_PAINT_REGEX, text or "")
    return m.group(1).upper() if m else None


def normalise_paint(value: Any) -> str | None:
    """Paint code (1AW / 2AW) from a code, a name or black / white; None for auto (from the Data Matrix)."""
    if value is None or str(value).strip().lower() in ("", "auto"):
        return None
    code = ALIASES.get(str(value).strip().lower())
    if code is None:
        raise RecipeError(f"unknown paint {value!r}: use Glacier White (2AW), Midnight (1AW) or auto")
    return code


# ---------------------------------------------------------------------------------------------------- geometry
def to_part(pose: Pose2D, x: float, y: float) -> tuple[float, float]:
    """Image px -> the pose's part frame (inverse of Pose2D.apply)."""
    dx, dy = x - pose.x, y - pose.y
    c, s, k = math.cos(pose.theta), math.sin(pose.theta), pose.scale or 1.0
    return (c * dx + s * dy) / k, (-s * dx + c * dy) / k


def _rect(cx: float, cy: float, w: float, h: float, angle: float = 0.0) -> ROISpec:
    return ROISpec(shape="rect", cx=round(float(cx), 2), cy=round(float(cy), 2), w=round(float(w), 2),
                   h=round(float(h), 2), angle_deg=round(float(angle), 3))


def _box_of(item: Any) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = item
    return float(x0), float(y0), float(x1), float(y1)


def _overlaps(a, b) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def pick_paint_patch(image: np.ndarray, region: tuple[int, int, int, int], label_box, avoid: Iterable) -> tuple:
    """Clear paint next to the label (the label sits on the part, so the paint beside it is part surface):
    (cx, cy, w, h) image px of the calmest candidate patch without glare, inside the part area, off the labels."""
    gray = R.gray_u8(image)
    x0, y0, x1, y1 = region
    avoid = [_box_of(a) for a in avoid if a is not None]
    if label_box is not None:
        lx0, ly0, lx1, ly1 = _box_of(label_box)
        lw, lh = lx1 - lx0, ly1 - ly0
        pw, ph = 0.9 * lw, 0.9 * lh
        lcx, lcy = (lx0 + lx1) / 2.0, (ly0 + ly1) / 2.0
        cands = []
        for k in (1.0, 1.6, 2.4):
            dx, dy = k * (0.5 * lw + 0.5 * pw + 0.2 * lw), k * (0.5 * lh + 0.5 * ph + 0.2 * lh)
            for ox, oy in ((dx, 0), (-dx, 0), (0, -dy), (0, dy), (dx, -dy), (-dx, -dy), (dx, dy), (-dx, dy)):
                cands.append((lcx + ox, lcy + oy))
        avoid = avoid + [(lx0, ly0, lx1, ly1)]
    else:
        pw, ph = 0.1 * (x1 - x0), 0.08 * (y1 - y0)
        cands = [(x, y) for y in np.linspace(y0 + ph, y1 - ph, 8) for x in np.linspace(x0 + pw, x1 - pw, 10)]
    best, best_score = None, None
    for cx, cy in cands:
        b = (cx - pw / 2, cy - ph / 2, cx + pw / 2, cy + ph / 2)
        if b[0] < x0 + 4 or b[1] < y0 + 4 or b[2] > x1 - 4 or b[3] > y1 - 4:
            continue
        if any(_overlaps(b, _grow(a, 0.15)) for a in avoid):
            continue
        patch = gray[int(b[1]):int(b[3]), int(b[0]):int(b[2])]
        if patch.size < 64:
            continue
        score = float(patch.std()) + 200.0 * float(np.mean(patch >= 250)) + 100.0 * float(np.mean(patch <= 6))
        if best_score is None or score < best_score:
            best, best_score = (cx, cy, pw, ph), score
    if best is None:
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        best = (cx, cy, 0.1 * (x1 - x0), 0.08 * (y1 - y0))
    return tuple(round(float(v), 1) for v in best)


def _grow(b, f):
    w, h = b[2] - b[0], b[3] - b[1]
    return (b[0] - f * w, b[1] - f * h, b[2] + f * w, b[3] + f * h)


# ---------------------------------------------------------------------------------------------------- tools
def _reasons(*items: tuple[int, str, str]) -> list[Reason]:
    return [Reason(code=c, text=t, action=a) for c, t, a in items]


def _pyramid(w: float, h: float) -> int:
    return int(np.clip(round(math.log2(max(w, h) / 60.0)), 2, 5))


def build_tools(*, region, facts: dict[str, Any], clips: list[dict[str, float]], paint_patch, image_size) -> list[ToolSpec]:
    """All tools of the arch liner program (untaught), ROIs from the master's measurements."""
    x0, y0, x1, y1 = region
    rw, rh = x1 - x0, y1 - y0
    lcx, lcy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    code, paint = facts.get("paint_code"), facts.get("paint")
    tools: list[ToolSpec] = []
    q = quality_gate((x0, y0, x1, y1), 1.0)
    q.params = {"saturation_level": 250}
    tools.append(q)
    seat = "Re-seat the part in the holder, then trigger again."
    tools.append(ToolSpec(
        id="locator", type="locate.pattern", name="Part in the holder", fixture=None, roi=_rect(lcx, lcy, rw, rh),
        params={"angle_range_deg": 5.0, "search_area": "roi", "search_margin_mm": round(0.08 * max(rw, rh), 1),
                "pyramid_levels": _pyramid(rw, rh)},
        limits={"score": Limits(lo=0.6)},
        reasons=_reasons((1, "No part in the holder, or a different part",
                          f"Put a {paint or 'good'} RH arch liner in the holder, seated, then trigger again."),
                         (2, "Part not in its holder position (moved sideways)", seat),
                         (3, "Part not in its holder position (moved up or down)", seat),
                         (4, "Part not in its holder position (turned)", seat),
                         (20, "No part in the holder", "Put the part in the holder, then trigger again."))))
    label = facts.get("label_box")
    label_area = float(facts.get("label_area") or 0.0) or 0.004 * rw * rh
    sticker_area = float(facts.get("sticker_area") or 0.0)
    dm_min = 0.5 * label_area
    if sticker_area and sticker_area >= 0.85 * dm_min:
        dm_min = 0.5 * (sticker_area + label_area)
    look = "Check the part: the part label must be on it and face the camera."
    tools.append(ToolSpec(
        id="dm_find", type="code.find", name="Data Matrix label on the part", fixture="locator",
        roi=_rect(0, 0, rw, rh),
        params={"kinds": "labels", "order": "score", "rank": 1, "min_area_mm2": round(dm_min), "min_score": 0.1},
        limits={"count": Limits(lo=1)},
        reasons=_reasons((1, "Data Matrix label not found on the part", look),
                         (2, "Data Matrix label not found on the part", look))))
    lw, lh = (label[2] - label[0], label[3] - label[1]) if label else (0.15 * rw, 0.08 * rw)
    tools.append(ToolSpec(
        id="dm_code", type="code.read", name=f"Data Matrix (RH arch liner, {paint or 'any paint'})",
        fixture="dm_find", roi=_rect(0, 0, 2.2 * lw, 2.6 * lh),   # label under 1/4 of the ROI: code.read's label pass
        params={"formats": ["DataMatrix"], "expected_regex": dm_regex(code), "search": "labels",
                "presence": "required", "upscale_3x": True},
        reasons=_reasons((20, "Data Matrix missing or unreadable", "Check the part label; re-label or scrap per quality."),
                         (21, f"Data Matrix is not an RH arch liner in {paint or 'a known paint'}",
                          "Wrong part or wrong label: set the part aside for quality."))))
    pcx, pcy, pw, ph = paint_patch
    tools.append(ToolSpec(
        id="part_colour", type="color.paint", name=f"Paint colour ({paint or 'from the label'})", fixture="locator",
        roi=_rect(pcx - lcx, pcy - lcy, pw, ph),
        params={"check": "must_be", "expected": paint, "label_tool": "dm_code", "label_regex": LABEL_PAINT_REGEX,
                "spot_radius_mm": round(max(2.0, 0.12 * min(pw, ph)), 1), "grid": 3},
        reasons=_reasons((21, f"Wrong paint colour (not {paint or 'the expected paint'})",
                          "Wrong variant: set the part aside for quality."),
                         (20, "Paint colour not recognised", "Check the part and the light; call quality if the part looks right."),
                         (25, "Label paint code does not match the part colour", "Wrong label or wrong part: set aside for quality."))))
    ids = [f"{CLIP_TEMPLATE_PREFIX}{i}" for i in range(1, len(clips) + 1)]
    for i, c in enumerate(clips, 1):
        tools.append(ToolSpec(
            id=f"clip_{i}", type="presence.pattern_count", name=f"Spring clip {i}", fixture="locator",
            roi=_rect(c["x"] - lcx, c["y"] - lcy, 2.4 * c["w"], 2.4 * c["h"]),
            params={"model": ", ".join(ids), "min_score": 0.7, "angle_range_deg": 15.0, "max_count": 2,
                    "pyramid_levels": 1},
            limits={"count": Limits(lo=1)},
            reasons=_reasons((1, f"Spring clip {i} missing",
                              "Fit the spring clip, then re-inspect. Quality decides on parts already made."))))
    for i, c in enumerate(clips, 1):
        tools.append(ToolSpec(
            id=f"{CLIP_TEMPLATE_PREFIX}{i}", type="locate.pattern", name=f"Clip {i} template (taught on the master)",
            fixture=None, roi=_rect(c["x"], c["y"], c["w"], c["h"]),
            params={"angle_range_deg": 15.0, "search_area": "image"}, gating=False, enabled=False))
    # Report missing critical hardware before date-sticker OCR on the same image.
    st = facts.get("sticker") or {}
    sticker_reasons = _reasons(
        (20, "Date sticker missing or unreadable", "Check the CLC date sticker; re-apply a dated sticker."),
        (21, "Date sticker unreadable", "Check the CLC date sticker; re-apply a dated sticker."),
        (23, "Date sticker missing", "Apply the CLC date sticker."),
        (24, "Date on the sticker not confirmed (two reads disagree)", "Check the date sticker by eye; set the part aside for quality."),
        (25, "Date on the sticker is in the future", "Check the date sticker and the sticker printer's clock; set the part aside for quality."),
        (26, "Print runs off the date sticker", "Check the date sticker by eye; re-apply a properly printed sticker."))
    long_px = float(st.get("long_px") or 0.06 * max(rw, rh))
    short_px = float(st.get("short_px") or long_px / 4.0)
    base = {"search": "labels", "pattern": "date", "charset": "dates", "presence": "required", "confirm": 2,
            "psm": 11, "char_height_px": 32.0, "date_max_future_days": 1.0,
            "min_label_px": round(max(8.0, 0.5 * short_px), 1)}
    if facts.get("dark", True):
        facts.setdefault("paper_only", True)
        tools.append(ToolSpec(
            id="sticker_find", type="code.find", name="Date sticker on the part", fixture="locator",
            roi=_rect(0, 0, rw, rh),
            params={"kinds": "labels", "order": "score", "rank": 1,
                    "min_area_mm2": round(0.5 * sticker_area) if sticker_area else round(0.1 * label_area),
                    "min_score": 0.1, "exclude_tools": ["dm_find"]},
            limits={"count": Limits(lo=1)},
            reasons=_reasons((1, "Date sticker not found on the part", "Check the part: the CLC date sticker must be on it and face the camera."),
                             (2, "Date sticker not found on the part", "Check the part: the CLC date sticker must be on it and face the camera."))))
        side = 1.3 * long_px
        tools.append(ToolSpec(
            id="sticker_date", type="text.read", name="Date sticker (date read twice, not in the future)",
            fixture="sticker_find", roi=_rect(0, 0, side, side),
            params={**base, "max_labels": 2, "paper_only": facts["paper_only"], "all_labels_read": True},
            reasons=sticker_reasons))
    else:
        scx, scy = st.get("centre") or (lcx, lcy)
        side = 2.5 * long_px
        tools.append(ToolSpec(
            id="sticker_date", type="text.read", name="Date sticker (date read twice, not in the future)",
            fixture="locator", roi=_rect(scx - lcx, scy - lcy, side, side),
            params={**base, "max_labels": 3, "paper_only": False, "all_labels_read": False}, reasons=sticker_reasons))
    return tools


def clean_clips(clips: Any, region, image_size) -> list[dict[str, float]]:
    """Clip spots {x, y[, w, h]} (image px, centre) inside the part area; default size 4 % of the part area's long side."""
    if not clips:
        return []
    if not isinstance(clips, list) or len(clips) > 8:
        raise RecipeError("clips must be a list of at most 8 spots {x, y}")
    x0, y0, x1, y1 = region
    default = max(24.0, 0.04 * max(x1 - x0, y1 - y0))
    out = []
    for c in clips:
        try:
            x, y = float(c["x"]), float(c["y"])
            w = float(c.get("w") or default)
            h = float(c.get("h") or 0.85 * w if c.get("w") else 0.85 * default)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise RecipeError("each clip spot needs x and y (image pixels)") from None
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            raise RecipeError(f"clip spot ({x:.0f}, {y:.0f}) is outside the part area")
        w, h = max(12.0, min(w, 0.5 * (x1 - x0))), max(12.0, min(h, 0.5 * (y1 - y0)))
        out.append({"x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1)})
    return out


# ---------------------------------------------------------------------------------------------------- teach / run
def _imgs(frames: list[np.ndarray]) -> list[dict[str, np.ndarray]]:
    return [{ROLE: f} for f in frames]


def teach_all(program: Program, frames: list[np.ndarray], report: dict[str, Any] | None = None) -> Program:
    """Teach the locator, the clip templates and the paint on the masters; relax the quality gate and set the
    locator's position limits around the masters."""
    report = report if report is not None else {}
    warn = report.setdefault("warnings", [])
    imgs = _imgs(frames)
    prog = program.model_copy(deep=True)
    res = dict(prog.resources or {})
    res.pop("templates", None)
    prog.resources = res
    loc = teach_tool(prog, "locator", imgs[:1])
    prog.tools = [loc.spec if t.id == "locator" else t for t in prog.tools]
    prog.resources = merge_resources(prog.resources or {}, loc.resources or {})
    for t in list(prog.tools):
        if not t.id.startswith(CLIP_TEMPLATE_PREFIX):
            continue
        temp = prog.model_copy(deep=True)
        temp.tool(t.id).enabled = True
        try:
            out = teach_tool(temp, t.id, imgs[:1])
            prog.resources = merge_resources(prog.resources or {}, out.resources or {})
        except TeachError as exc:
            warn.append(f"{t.name}: could not be taught ({exc}). Click the clip again in step 3.")
            prog.tools = [x for x in prog.tools if x.id != t.id]
    _fix_clip_models(prog)
    if prog.tool("part_colour") is not None and prog.tool("part_colour").params.get("expected"):
        try:
            out = teach_tool(prog, "part_colour", imgs)
            prog.tools = [out.spec if t.id == "part_colour" else t for t in prog.tools]
            prog.resources = merge_resources(prog.resources or {}, out.resources or {})
        except TeachError as exc:
            warn.append(f"Paint colour could not be taught ({exc}). Move its box onto clear paint in step 5.")
    runs = _run(prog, imgs)
    prog = _relax_quality(prog, runs, lambda tid: True)
    loc_v = (runs.get("locator") or {}).get("values") or {}
    lt = prog.tool("locator")
    if lt is not None and isinstance(loc_v.get("x_px"), (int, float)):
        w = frames[0].shape[1]
        tol = round(max(12.0, 0.006 * w), 1)
        lt.limits = {**lt.limits,
                     "x_px": Limits(lo=round(loc_v["x_px"] - tol, 1), hi=round(loc_v["x_px"] + tol, 1), unit="px"),
                     "y_px": Limits(lo=round(loc_v["y_px"] - tol, 1), hi=round(loc_v["y_px"] + tol, 1), unit="px"),
                     "angle_deg": Limits(lo=-2.0, hi=2.0, unit="deg")}
        if lt.params.get("orientation_required") is True:
            from ..inspect.orientation_training import guided_placement
            guided_placement(lt, frames[0].shape, loc_v["x_px"], loc_v["y_px"])
    return prog


def _fix_clip_models(prog: Program) -> None:
    ids = [t.id for t in prog.tools if t.id.startswith(CLIP_TEMPLATE_PREFIX)]
    for t in prog.tools:
        if t.type == "presence.pattern_count" and t.id.startswith("clip_"):
            t.params = {**t.params, "model": ", ".join(ids)}
            if not ids:
                t.enabled = False


def first_failure(program: Program, ex) -> dict[str, Any] | None:
    if ex.first_fail is None:
        return None
    res = next((r for r in ex.tools if r.tool_id == ex.first_fail), None)
    spec = program.tool(ex.first_fail)
    return {"id": ex.first_fail, "name": spec.name if spec else ex.first_fail,
            "status": res.status.name if res else "", "message": res.message if res else "",
            "action": res.action if res else ""}


def _scalars(values: dict[str, Any]) -> dict[str, Any]:
    keep = {}
    for k, v in (values or {}).items():
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)) and math.isfinite(float(v)):
            keep[k] = round(float(v), 3)
        elif isinstance(v, str) and len(v) <= 120:
            keep[k] = v
    return keep


def run_image(program: Program, frame: np.ndarray) -> dict[str, Any]:
    t0 = time.perf_counter()
    ex = execute(program, {ROLE: frame})
    tools = []
    for r in ex.tools:
        spec = program.tool(r.tool_id)
        if spec is None or not spec.enabled:
            continue
        tools.append({"id": r.tool_id, "name": spec.name, "status": r.status.name, "message": r.message,
                      "values": _scalars(r.values), "time_ms": round(r.time_ms, 1)})
    return {"ok": ex.total == TotalStatus.OK, "total": ex.total.name, "first_fail": first_failure(program, ex),
            "tools": tools, "time_ms": round((time.perf_counter() - t0) * 1000.0, 1)}


def overlay_jpeg(program: Program, frame: np.ndarray, max_w: int = 1600, quality: int = 80) -> bytes:
    ex = execute(program, {ROLE: frame})
    canvas = render_overlays(frame, ex.tools, ex.total)
    if canvas.shape[1] > max_w:
        k = max_w / canvas.shape[1]
        canvas = cv2.resize(canvas, (max_w, int(round(canvas.shape[0] * k))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RecipeError("could not encode the picture")
    return buf.tobytes()


def tool_frame_pose(program: Program, tool_id: str, frame: np.ndarray) -> Pose2D | None:
    """Pose of the tool's fixture on this frame (identity for image-frame tools); None when the fixture fails."""
    spec = program.tool(tool_id)
    if spec is None:
        raise RecipeError(f"no check '{tool_id}' in the program")
    if spec.fixture is None:
        return Pose2D(0.0, 0.0, 0.0, 1.0)
    ex = execute(program, {ROLE: frame})
    return ex.poses.get(spec.fixture)


def set_roi(program: Program, tool_id: str, box: dict[str, float], frame: np.ndarray) -> Program:
    """Move / resize a check's box drawn on the master (image px {x, y, w, h}). A box that follows a finder (the
    label or the sticker) keeps its centre on what was found and only changes size."""
    spec = program.tool(tool_id)
    if spec is None:
        raise RecipeError(f"no check '{tool_id}' in the program")
    try:
        x, y, w, h = (float(box[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        raise RecipeError("box must be {x, y, w, h} in image pixels") from None
    if w < 8 or h < 8:
        raise RecipeError("the box is smaller than 8 x 8 pixels")
    prog = program.model_copy(deep=True)
    t = prog.tool(tool_id)
    if t.fixture in ("dm_find", "sticker_find"):
        t.roi = _rect(0, 0, w, h)
        return prog
    pose = tool_frame_pose(program, tool_id, frame)
    if pose is None:
        raise RecipeError("the part is not found on this picture, so the box cannot be placed: fix the locator first")
    cx, cy = to_part(pose, x + w / 2.0, y + h / 2.0)
    k = pose.scale or 1.0
    t.roi = _rect(cx, cy, w / k, h / k, -math.degrees(pose.theta) if t.fixture else 0.0)
    if t.type == "locate.pattern" and t.fixture is None and t.id == "locator":
        t.params = {**t.params, "search_margin_mm": round(0.08 * max(w, h), 1), "pyramid_levels": _pyramid(w, h)}
        for other in prog.tools:            # the part frame origin moves with the locator box: keep the others put
            if other.fixture == "locator" and other.roi.shape == "rect":
                ox, oy = other.roi.cx + pose.x - (x + w / 2.0), other.roi.cy + pose.y - (y + h / 2.0)
                other.roi = _rect(ox, oy, other.roi.w, other.roi.h, other.roi.angle_deg)
        q = prog.tool("image_quality")
        if q is not None:
            q.roi = _rect(x + w / 2.0, y + h / 2.0, w, h)
    return prog


def set_limits(program: Program, tool_id: str, limits: dict[str, Any]) -> Program:
    prog = program.model_copy(deep=True)
    t = prog.tool(tool_id)
    if t is None:
        raise RecipeError(f"no check '{tool_id}' in the program")
    new = dict(t.limits)
    for name, lim in (limits or {}).items():
        if lim is None:
            new.pop(name, None)
            continue
        lo, hi = lim.get("lo"), lim.get("hi")
        lo = None if lo in (None, "") else float(lo)
        hi = None if hi in (None, "") else float(hi)
        if lo is not None and hi is not None and lo > hi:
            raise RecipeError(f"{name}: the low limit is above the high limit")
        new[name] = Limits(lo=lo, hi=hi, unit=(t.limits.get(name).unit if name in t.limits else lim.get("unit", "")))
    t.limits = new
    return prog


# ---------------------------------------------------------------------------------------------------- recipe
def _ocr_reader(image: np.ndarray, dark: bool) -> Callable[[list[int]], str | None]:
    """read_sticker for readability.check: text.read (sticker mode on a dark part) on a sticker candidate."""
    def read(box: list[int]) -> str | None:
        x0, y0, x1, y1 = box
        side = 1.4 * max(x1 - x0, y1 - y0) + 16
        spec = ToolSpec(id="probe", type="text.read", fixture=None, roi=_rect((x0 + x1) / 2.0, (y0 + y1) / 2.0, side, side),
                        params={"search": "labels", "pattern": "date", "charset": "dates", "presence": "required",
                                "max_labels": 2, "psm": 11, "char_height_px": 32.0, "paper_only": dark,
                                "min_label_px": max(8.0, 0.3 * min(x1 - x0, y1 - y0))})
        ex = execute(Program(number=1, name="probe", tools=[spec]), {ROLE: image})
        r = ex.tools[0]
        return str(r.values.get("text")) if r.status == ToolStatus.OK and r.values.get("date") else None
    return read


def propose(frames: list[np.ndarray], *, name: str = "", number: int = 1, region: Any = None, clips: Any = None,
            paint: Any = None, camera_features: dict[str, Any] | None = None,
            part_numbers: Iterable[str] = ()) -> tuple[Program, dict[str, Any]]:
    """A complete, taught arch liner program from master pictures (see the module notes) and its report."""
    t0 = time.perf_counter()
    if not frames:
        raise RecipeError("give at least one master picture")
    base = frames[0]
    if any(f.shape[:2] != base.shape[:2] for f in frames):
        raise RecipeError("all master pictures must have the same size (same camera)")
    try:
        box = R.region_box(region, base.shape)
    except ValueError as exc:
        raise RecipeError(str(exc)) from exc
    wanted = normalise_paint(paint)
    first = R.check(base, region)
    code_text = first["code"]["text"]
    code = paint_code_of(code_text) or wanted
    warnings: list[str] = []
    if wanted and paint_code_of(code_text) and paint_code_of(code_text) != wanted:
        warnings.append(f"The Data Matrix says {PAINTS.get(paint_code_of(code_text), paint_code_of(code_text))}, "
                        f"not {PAINTS[wanted]}: the program follows the Data Matrix.")
    if code_text is None:
        warnings.append("The Data Matrix did not read on the master: the program expects any RH arch liner code "
                        f"{'in ' + PAINTS[code] if code else ''}. Check the camera distance and focus.")
    dark = code in DARK if code else first["exposure"]["mean"] < 90
    readings = [R.check(f, region, read_sticker=_ocr_reader(f, dark)) for f in frames]
    st = readings[0]["sticker"]
    if st["verdict"] == "not_found":
        warnings.append("No date sticker found on the master: the sticker check searches the whole part.")
    facts = {"dm_text": code_text, "paint_code": code, "paint": PAINTS.get(code) if code else None, "dark": dark,
             "module_px": first["code"]["module_px"], "label_box": first["code"]["label_box"],
             "label_area": first["code"]["label_area"], "sticker": st if st["verdict"] != "not_found" else {},
             "sticker_area": st.get("area") if st["verdict"] != "not_found" else None,
             "sticker_text": st.get("text"), "sticker_box": st.get("box")}
    clip_spots = clean_clips(clips, box, base.shape)
    avoid = [facts["sticker_box"]] + [[c["x"] - c["w"], c["y"] - c["h"], c["x"] + c["w"], c["y"] + c["h"]]
                                      for c in clip_spots]
    patch = pick_paint_patch(base, box, facts["label_box"], avoid)
    tools = build_tools(region=box, facts=facts, clips=clip_spots, paint_patch=patch, image_size=base.shape)
    title = name.strip() if name and name.strip() else \
        f"RH arch liner - {facts['paint'] or 'paint from label'}{' (' + code + ')' if code else ''} - fixed camera"
    cam = CameraRole(role=ROLE, features=dict(camera_features or {}))
    program = Program(number=int(number), name=title[:120], part_numbers=[p for p in part_numbers if p][:20],
                      cameras=[cam], tools=tools, max_cycle_ms=10000, author="", resources=with_new_program_options(),
                      notes=f"Quick setup (arch liner recipe) from {len(frames)} master picture(s), fixed camera, "
                            f"{base.shape[1]} x {base.shape[0]}.")
    report: dict[str, Any] = {"warnings": warnings}
    try:
        program = teach_all(program, frames, report)
    except TeachError as exc:
        raise RecipeError(f"the part could not be taught on the master: {exc}") from exc
    program, mode = _settle_sticker(program, frames, facts)
    facts["sticker_mode"] = mode
    program, note = _choose_paper_only(program, frames, facts)
    if note:
        report["warnings"].append(note)
    if mode == "fixed_area":
        report["warnings"].append("The sticker finder did not land on the master's sticker, so the date is read in a "
                                  "fixed area around where the sticker is on the master. Keep the sticker near there.")
    results = [run_image(program, f) for f in frames]
    st_res = [next((x for x in r["tools"] if x["id"] == "sticker_date"), None) for r in results]
    if facts.get("sticker") and any(s is None or s["status"] != "OK" for s in st_res) and \
            not any("date sticker does not pass" in w for w in report["warnings"]):
        report["warnings"].append("The date on the master's sticker does not read with the proposed check: see the "
                                  "sticker check in the test step (move or resize its box, or bring the camera closer).")
    report.update({"facts": _public_facts(facts), "readability": readings, "masters": results,
                   "tools": describe(program, results), "all_ok": all(r["ok"] for r in results),
                   "build_ms": round((time.perf_counter() - t0) * 1000.0, 1), "region": list(box),
                   "clips": clip_spots, "paint_patch": list(patch)})
    report["cycle_ms"] = round(max((r["time_ms"] for r in results), default=0.0), 1)
    return program, report


def _public_facts(facts: dict[str, Any]) -> dict[str, Any]:
    st = facts.get("sticker") or {}
    return {"dm_text": facts.get("dm_text"), "paint_code": facts.get("paint_code"), "paint": facts.get("paint"),
            "dark_part": facts.get("dark"), "module_px": facts.get("module_px"), "label_box": facts.get("label_box"),
            "sticker_box": facts.get("sticker_box"), "sticker_text": facts.get("sticker_text"),
            "sticker_print_px": st.get("print_px"), "sticker_edge_px": st.get("edge_px"),
            "sticker_mode": facts.get("sticker_mode"), "sticker_paper_only": facts.get("paper_only")}


def _settle_sticker(program: Program, frames, facts) -> tuple[Program, str]:
    """Dark part: keep sticker_find when it lands on the master's sticker, else read a fixed area around it."""
    if program.tool("sticker_find") is None:
        return program, "labels_area"
    box = facts.get("sticker_box")
    if not box:
        return program, "finder"
    ex = execute(program, {ROLE: frames[0]})
    res = next((r for r in ex.tools if r.tool_id == "sticker_find"), None)
    hit = res is not None and res.status == ToolStatus.OK and \
        box[0] - 4 <= float(res.values.get("x_px", -1)) <= box[2] + 4 and \
        box[1] - 4 <= float(res.values.get("y_px", -1)) <= box[3] + 4
    if hit:
        return program, "finder"
    prog = program.model_copy(deep=True)
    loc = prog.tool("locator")
    st = facts.get("sticker") or {}
    scx, scy = st.get("centre") or ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
    long_px = float(st.get("long_px") or max(box[2] - box[0], box[3] - box[1]))
    # other bright blobs of a sticker's size on the master (clip towers, holder parts) stay out of the area:
    # all_labels_read would demand a date from them
    region = (int(loc.roi.cx - loc.roi.w / 2), int(loc.roi.cy - loc.roi.h / 2),
              int(loc.roi.cx + loc.roi.w / 2), int(loc.roi.cy + loc.roi.h / 2))
    others = [b["box"] for b in R.paper_blobs(R.gray_u8(frames[0]), region)
              if b["area"] >= 0.3 * float(facts.get("sticker_area") or 0.0) and not _overlaps(b["box"], box)]
    side = fixed_area_side(scx, scy, long_px, facts.get("label_box"), loc.roi, others)
    side = _clear_area(R.gray_u8(frames[0]), scx, scy, side, long_px, facts, loc.roi, others,
                       float(prog.tool("sticker_date").params.get("min_label_px", 8.0)))
    t = prog.tool("sticker_date")
    t.fixture = "locator"
    t.roi = _rect(scx - loc.roi.cx, scy - loc.roi.cy, side, side)
    prog.tools = [x for x in prog.tools if x.id != "sticker_find"]
    return prog, "fixed_area"


def _sticker_ok(program: Program, frames) -> tuple[bool, list[str]]:
    msgs = []
    for f in frames:
        ex = execute(program, {ROLE: f})
        r = next((x for x in ex.tools if x.tool_id == "sticker_date"), None)
        if r is None or r.status != ToolStatus.OK:
            msgs.append(r.message if r is not None else "no result")
    return not msgs, msgs


def _choose_paper_only(program: Program, frames, facts) -> tuple[Program, str]:
    """Dark part: sticker mode reads the sticker cut out of the part (paper_only), which also turns on text.read's
    cut-print checks. Those reject print within a fixed 4 px of the sticker's edge, and on a sticker this small in the
    picture good print sits about that close (the master's print is facts.sticker.edge_px from the edge). Keep
    paper_only when the masters pass with it; else use it off when the masters pass that way; else keep it on and say
    why (the read is right with it, the cut-print band is the problem)."""
    t = program.tool("sticker_date")
    if t is None or not facts.get("dark"):
        return program, ""
    edge = (facts.get("sticker") or {}).get("edge_px")
    ok, msgs = _sticker_ok(program, frames)
    if ok:
        facts["paper_only"] = True
        return program, ""
    alt = program.model_copy(deep=True)
    alt.tool("sticker_date").params = {**alt.tool("sticker_date").params, "paper_only": False}
    ok_alt, _ = _sticker_ok(alt, frames)
    if ok_alt:
        facts["paper_only"] = False
        return alt, (f"The date sticker reads on the masters only without paper_only (its print is {edge} px from the "
                     "sticker's edge; text.read's cut-print check rejects under 4 px). Move the camera closer to get "
                     "the cut-print check back.")
    facts["paper_only"] = True
    cut = any("cut off" in m or "runs off" in m for m in msgs)
    return program, ("The date sticker does not pass on the masters: " + msgs[0] +
                     (f" The print is {edge} px from the sticker's edge and text.read's cut-print check rejects under "
                      "4 px: the camera must come closer (about 4 px per Data Matrix module) or the check must scale "
                      "with the sticker." if cut and edge is not None else " See the test step."))


def _clear_area(gray, cx, cy, side, long_px, facts, roi, others, min_label_px) -> float:
    """Shrink the square until text.read's own label search finds no other label of half the sticker's size or more
    in it besides the sticker (part edges and highlights can look like paper to it)."""
    st = facts.get("sticker") or {}
    sticker_area = float(st.get("long_px") or long_px) * float(st.get("short_px") or long_px / 4.0)
    others = list(others)
    for _ in range(4):
        x0, y0 = max(0, int(cx - side / 2)), max(0, int(cy - side / 2))
        crop = gray[y0:int(cy + side / 2), x0:int(cx + side / 2)]
        if crop.size == 0:
            break
        found = []
        for reg in find_labels(crop, min_label_px, 6):
            pts = reg.corners() + np.array([x0, y0])
            inside = cv2.pointPolygonTest(pts.astype(np.float32).reshape(-1, 1, 2), (float(cx), float(cy)), False) >= 0
            if not inside and reg.length * reg.width >= 0.5 * sticker_area:
                found.append([float(pts[:, 0].min()), float(pts[:, 1].min()), float(pts[:, 0].max()), float(pts[:, 1].max())])
        if not found:
            break
        others += found
        new = fixed_area_side(cx, cy, long_px, facts.get("label_box"), roi, others)
        if new >= side - 1.0:
            break
        side = new
    return side


def fixed_area_side(cx: float, cy: float, long_px: float, label_box, part_roi: ROISpec, others=()) -> float:
    """Side of the square read around the master's sticker: up to 4 sticker lengths (the sticker sits a little
    differently on every part), but never over the Data Matrix label or another bright blob of a sticker's size
    (all_labels_read would demand a date from them), and at least 1.3 sticker lengths."""
    side = 4.0 * long_px
    for b in ([label_box] if label_box is not None else []) + list(others):
        lx0, ly0, lx1, ly1 = _grow(_box_of(b), 0.1)
        dx = max(lx0 - cx, cx - lx1, 0.0)
        dy = max(ly0 - cy, cy - ly1, 0.0)
        side = min(side, 2.0 * max(dx, dy) - 2.0)
    return round(max(1.3 * long_px, side), 1)


WHAT = {"image_quality": "Picture bright and sharp enough", "locator": "Part seated in the holder",
        "dm_find": "Data Matrix label found on the part", "dm_code": "Data Matrix reads, right part and paint",
        "part_colour": "Paint colour matches the label", "sticker_find": "Date sticker found on the part",
        "sticker_date": "Date on the sticker reads (twice, not in the future)"}


def describe(program: Program, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for t in program.tools:
        if t.id.startswith(CLIP_TEMPLATE_PREFIX):
            continue
        per = [next((x for x in r["tools"] if x["id"] == t.id), None) for r in results]
        ok = sum(1 for p in per if p and p["status"] in ("OK", "REPORT_ONLY"))
        last = next((p for p in per if p), None)
        out.append({"id": t.id, "name": t.name, "type": t.type, "enabled": t.enabled, "fixture": t.fixture,
                    "what": WHAT.get(t.id, "Spring clip present" if t.id.startswith("clip_") else t.name),
                    "ok": ok, "n": len(results), "values": last["values"] if last else {},
                    "message": next((p["message"] for p in per if p and p["status"] not in ("OK", "REPORT_ONLY")), ""),
                    "limits": {k: v.model_dump() for k, v in t.limits.items()},
                    "roi": t.roi.model_dump()})
    return out


def rois_on_image(program: Program, frame: np.ndarray) -> dict[str, dict[str, float]]:
    """Every check's box on this picture (image px, axis-aligned bounds), from one run, for drawing and editing."""
    ex = execute(program, {ROLE: frame})
    out = {}
    for spec in program.tools:
        if not spec.enabled:
            continue
        pose = Pose2D(0.0, 0.0, 0.0, 1.0) if spec.fixture is None else ex.poses.get(spec.fixture)
        if pose is not None:
            box = _roi_box(spec, pose)
            if box is not None:
                out[spec.id] = box
    return out


def roi_on_image(program: Program, tool_id: str, frame: np.ndarray) -> dict[str, float] | None:
    """One check's box on this picture (image px, axis-aligned bounds)."""
    return rois_on_image(program, frame).get(tool_id)


def _roi_box(spec: ToolSpec, pose: Pose2D) -> dict[str, float] | None:
    r = spec.roi
    if r.shape != "rect":
        return None
    hw, hh = r.w / 2.0, r.h / 2.0
    a = math.radians(r.angle_deg)
    pts = [(r.cx + dx * math.cos(a) - dy * math.sin(a), r.cy + dx * math.sin(a) + dy * math.cos(a))
           for dx, dy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))]
    img = pose.apply(pts) if spec.fixture else np.array(pts)
    x0, y0 = float(np.min(img[:, 0])), float(np.min(img[:, 1]))
    x1, y1 = float(np.max(img[:, 0])), float(np.max(img[:, 1]))
    return {"x": round(x0, 1), "y": round(y0, 1), "w": round(x1 - x0, 1), "h": round(y1 - y0, 1)}
