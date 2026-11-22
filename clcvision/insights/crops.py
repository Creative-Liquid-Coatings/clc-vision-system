"""Zoomed views of one check's region, rendered from the stored lossless evidence image.

Why: the original station's "why it failed" screen zoomed into each failing region in turn; an operator recognises
a missing clip in a 300 px close-up at once, but not as a few pixels of a 1080p frame. The region comes from what the
tool itself drew (its overlays, in image px, so a fixtured ROI is exactly where the part was) and falls back to the
ROI placed through the fixture pose stored in the result. Nothing is re-inspected: this is display only.
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

from ..model.geometry import Pose2D
from ..model.program import Program, ToolSpec
from ..model.results import InspectionResult, ToolResult

CROP_PAD = 0.35          # context around the region, as a share of its size on each side
MIN_SIDE_PX = 64         # never crop less than this (a 6 px point overlay still gets some context)
OUT_SIDE = 360           # longer side of the rendered crop
STYLE_BGR = {"ok": (59, 138, 31), "ng": (40, 40, 198), "warn": (0, 106, 178), "info": (192, 101, 21)}


def role_scale(program: Program | None, role: str) -> float:
    """px per mm of a camera role, as the engine defaults it (1 / nominal mm per px, else 1)."""
    if program is not None:
        for cam in program.cameras:
            if cam.role == role and cam.nominal_mm_per_px:
                return 1.0 / float(cam.nominal_mm_per_px)
    return 1.0


def _tool(result: InspectionResult, tool_id: str) -> ToolResult | None:
    return next((t for t in result.tools if t.tool_id == tool_id), None)


def _circle_points(points: list[list[float]]) -> list[list[float]]:
    """Bounding points of a circle overlay ([[cx, cy, r]], [[cx, cy], [r]] or [[cx, cy], [x_rim, y_rim]])."""
    if not points or len(points[0]) < 2:
        return []
    cx, cy = float(points[0][0]), float(points[0][1])
    if len(points[0]) >= 3:
        r = float(points[0][2])
    elif len(points) >= 2 and len(points[1]) == 1:
        r = float(points[1][0])
    elif len(points) >= 2 and len(points[1]) >= 2:
        r = math.hypot(float(points[1][0]) - cx, float(points[1][1]) - cy)
    else:
        return [[cx, cy]]
    return [[cx - r, cy - r], [cx + r, cy + r]]


def overlay_points(tr: ToolResult) -> list[list[float]]:
    pts: list[list[float]] = []
    for o in tr.overlays or []:
        raw = [list(p) for p in (o.points or []) if isinstance(p, (list, tuple)) and len(p) >= 1]
        if o.kind == "circle":
            pts.extend(_circle_points(raw))
        else:
            pts.extend([[float(p[0]), float(p[1])] for p in raw if len(p) >= 2])
    return [p for p in pts if all(math.isfinite(v) for v in p)]


def roi_points(result: InspectionResult, program: Program | None, spec: ToolSpec | None) -> list[list[float]]:
    """The tool's ROI placed through its fixture's stored pose (or the image frame when it has no fixture)."""
    if spec is None:
        return []
    from ..tools.common import ToolFailure, roi_polygon
    pose: Pose2D | None = None
    if spec.fixture is None:
        pose = Pose2D.identity(role_scale(program, spec.camera_role))
    else:
        fixture = _tool(result, spec.fixture)
        pose = fixture.pose if fixture is not None else None
    if pose is None:
        return []
    try:
        return [[float(x), float(y)] for x, y in roi_polygon(spec.roi, pose)]
    except (ToolFailure, ValueError, TypeError):
        return []


def tool_region(result: InspectionResult, program: Program | None, tool_id: str) -> list[list[float]]:
    """Image points that outline what a tool looked at (overlays first, ROI through the pose second)."""
    tr = _tool(result, tool_id)
    spec = program.tool(tool_id) if program is not None else None
    pts = overlay_points(tr) if tr is not None else []
    return pts or roi_points(result, program, spec)


def crop_box(points: list[list[float]], shape: tuple[int, ...]) -> tuple[int, int, int, int] | None:
    """Padded, clipped integer box (x0, y0, x1, y1 exclusive) around points; None when nothing is inside."""
    if not points:
        return None
    h, w = int(shape[0]), int(shape[1])
    a = np.asarray(points, np.float64)
    lo, hi = a.min(axis=0), a.max(axis=0)

    def span(lo_v: float, hi_v: float, size: int) -> tuple[int, int]:
        extent = max(hi_v - lo_v, 1.0)
        half = max(extent / 2.0 + max(extent * CROP_PAD, 8.0), MIN_SIDE_PX / 2.0)
        centre = (lo_v + hi_v) / 2.0 + 0.5            # pixel-centred points -> pixel edges
        a0, a1 = centre - half, centre + half
        if a0 < 0:                                     # keep the size: slide inside the image instead of cutting
            a1, a0 = a1 - a0, 0.0
        if a1 > size:
            a0, a1 = max(0.0, a0 - (a1 - size)), float(size)
        return math.floor(a0), math.ceil(a1)

    x0, x1 = span(float(lo[0]), float(hi[0]), w)
    y0, y1 = span(float(lo[1]), float(hi[1]), h)
    if hi[0] < 0 or hi[1] < 0 or lo[0] > w or lo[1] > h or x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def to_bgr8(img: np.ndarray) -> np.ndarray:
    a = np.asarray(img)
    if a.dtype != np.uint8:
        f = a.astype(np.float32)
        lo, hi = (float(f.min()), float(f.max())) if f.size else (0.0, 1.0)
        a = np.clip((f - lo) * (255.0 / (hi - lo)) if hi > lo else np.zeros_like(f), 0, 255).astype(np.uint8)
    if a.ndim == 2:
        return cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    if a.ndim == 3 and a.shape[2] == 4:
        return cv2.cvtColor(a, cv2.COLOR_BGRA2BGR)
    if a.ndim == 3 and a.shape[2] == 1:
        return cv2.cvtColor(a[:, :, 0], cv2.COLOR_GRAY2BGR)
    return np.ascontiguousarray(a)


def render_crop(image: np.ndarray, box: tuple[int, int, int, int], tr: ToolResult | None,
                out_side: int = OUT_SIDE) -> np.ndarray:
    """The boxed region enlarged to out_side px with the tool's own overlays drawn on top."""
    x0, y0, x1, y1 = box
    crop = to_bgr8(image[y0:y1, x0:x1])
    h, w = crop.shape[:2]
    scale = out_side / float(max(h, w))
    interp = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
    out = cv2.resize(crop, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=interp)
    if tr is None:
        return out
    thick = max(1, round(out_side / 180))
    for o in tr.overlays or []:
        colour = STYLE_BGR.get(o.style, STYLE_BGR["info"])
        raw = [list(p) for p in (o.points or []) if isinstance(p, (list, tuple))]
        if o.kind == "circle":
            pts = _circle_points(raw)
            if len(pts) == 2:
                c = ((pts[0][0] + pts[1][0]) / 2.0, (pts[0][1] + pts[1][1]) / 2.0)
                r = (pts[1][0] - pts[0][0]) / 2.0
                cv2.circle(out, (round((c[0] - x0 + 0.5) * scale - 0.5), round((c[1] - y0 + 0.5) * scale - 0.5)),
                           max(1, round(r * scale)), colour, thick, cv2.LINE_AA)
            continue
        pts2 = [((p[0] - x0 + 0.5) * scale - 0.5, (p[1] - y0 + 0.5) * scale - 0.5) for p in raw if len(p) >= 2]
        if not pts2:
            continue
        arr = np.round(np.asarray(pts2) * 16).astype(np.int32).reshape(-1, 1, 2)
        if o.kind in ("polygon", "polyline", "line") and len(pts2) >= 2:
            cv2.polylines(out, [arr], o.kind == "polygon", colour, thick, cv2.LINE_AA, 4)
        elif o.kind == "point":
            for x, y in pts2:
                cv2.drawMarker(out, (round(x), round(y)), colour, cv2.MARKER_CROSS, 12 * thick, thick, cv2.LINE_AA)
    return out


def crop_image(image: np.ndarray, result: InspectionResult, program: Program | None, tool_id: str,
               out_side: int = OUT_SIDE) -> np.ndarray | None:
    box = crop_box(tool_region(result, program, tool_id), image.shape)
    if box is None:
        return None
    return render_crop(image, box, _tool(result, tool_id), out_side)


def region_mean_bgr(image: np.ndarray, result: InspectionResult, program: Program | None,
                    tool_id: str) -> tuple[float, float, float] | None:
    """Mean colour inside the tool's ROI (clipped glare pixels excluded), for the measured-colour swatch when the
    tool did not report L*a*b* itself."""
    spec = program.tool(tool_id) if program is not None else None
    pts = roi_points(result, program, spec)
    if len(pts) < 3:
        tr = _tool(result, tool_id)
        pts = [p for o in (tr.overlays if tr else []) if o.kind == "polygon" for p in o.points][:64]
    if len(pts) < 3:
        return None
    bgr = to_bgr8(image)
    from ..tools.common import ToolFailure, region_from_polygon
    try:                                              # the same pixel set the tools measure
        reg = region_from_polygon(np.asarray(pts, np.float64), bgr.shape[:2])
        x0, y0, x1, y1 = reg.box
        pixels = bgr[y0:y1, x0:x1][reg.mask > 0]
    except ToolFailure:
        return None
    pixels = pixels[pixels.max(axis=1) < 254] if pixels.size else pixels
    if pixels.shape[0] < 10:
        return None
    m = pixels.astype(np.float64).mean(axis=0)
    return float(m[0]), float(m[1]), float(m[2])


def jpeg(img: np.ndarray, quality: int = 88) -> bytes:
    ok, buf = cv2.imencode(".jpg", to_bgr8(img), [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return buf.tobytes()


def describe_region(points: list[list[float]]) -> dict[str, Any] | None:
    if not points:
        return None
    a = np.asarray(points, np.float64)
    return {"x0": float(a[:, 0].min()), "y0": float(a[:, 1].min()), "x1": float(a[:, 0].max()),
            "y1": float(a[:, 1].max())}
