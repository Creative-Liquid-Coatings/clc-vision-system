"""The drawing model (2026-11-25, lane DRAW): what an imported engineering drawing means for inspection.

    {"version": 1, "format": "dxf"|"svg"|"picture"|"measured", "units": "mm"|"px", "scale_known": bool,
     "unit_note": str, "bbox": [x0, y0, x1, y1],
     "loops": [{"id": "L001", "role": "outline"|"hole"|"slot"|"cutout"|"island"|"frame",
                "parent": "L000"|None, "layer": str, "points": [[x, y], ...], "area": float,
                "segments": [{"id": "E01", "start": i, "end": j, "kind": "line"|"arc"|"circle"|..., "radius": r|None,
                              "length": float}],
                "shape": {"shape": "circle"|"slot"|"rect"|"other", "center", "diameter"|"length"/"width"/"angle"}}],
     "outline": "L001" | None,          # the main (largest) outer outline; other top-level loops are other views
     "paths": [{"layer", "points"}],   # open geometry (centre lines, leaders, unclosed edges)
     "notes": [{"text", "pos", "height", "kind": "text"|"mtext"|"attrib"}],
     "dimensions": [{"text", "value"|None, "kind", "pos"}],
     "warnings": [str], "summary": {...}}

Coordinates: millimetres (or picture pixels when the scale of a drawing picture is unknown), x right, y DOWN.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .geometry import (
    Loop,
    Primitive,
    chain_loops,
    classify_closed,
    inside,
    merge_segments,
    perimeter,
    polygon_area,
    seg_points,
    signed_area,
    split_by_corners,
)

VERSION = 1
SKIP_LAYER_WORDS = ("defpoints",)


class DrawingError(ValueError):
    """The file is not a drawing this station can read; the message says what to do."""

    def __init__(self, message: str, action: str = "") -> None:
        super().__init__(message)
        self.action = action or "Export the drawing as DXF (ASCII), SVG or PNG and upload that file."


def _r(v: float, nd: int = 4) -> float:
    return float(round(float(v), nd))


def _pts(a: np.ndarray, nd: int = 4) -> list[list[float]]:
    return np.round(np.asarray(a, np.float64), nd).tolist()


def _is_frame(loop_pts: np.ndarray, area: float, children: list[int], loops: list[np.ndarray], areas: list[float],
              notes_inside: int) -> bool:
    """An axis-aligned rectangle round the drawing (sheet border / title block) rather than a part outline."""
    if len(loop_pts) > 8 or not children:
        return False
    x0, y0 = loop_pts.min(axis=0)
    x1, y1 = loop_pts.max(axis=0)
    if abs((x1 - x0) * (y1 - y0) - area) > 0.02 * area:
        return False
    biggest_child = max(areas[c] for c in children)
    return biggest_child < 0.6 * area and (notes_inside > 0 or len(children) >= 1 and biggest_child < 0.35 * area)


def build(prims: list[Primitive], *, fmt: str, units: str = "mm", scale_known: bool = True, unit_note: str = "",
          notes: list[dict[str, Any]] | None = None, dimensions: list[dict[str, Any]] | None = None,
          warnings: list[str] | None = None, join_tol: float | None = None, traced: bool = False,
          info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Assemble the drawing model from tessellated primitives (view coordinates)."""
    notes = list(notes or [])
    dimensions = list(dimensions or [])
    warnings = list(warnings or [])
    usable = [p for p in prims if len(p.points) >= 2 and np.isfinite(p.points).all()]
    if not usable:
        raise DrawingError("The drawing has no lines, arcs or curves this station can use.",
                           "Check that the part outline is drawn with lines, arcs, polylines, circles or splines "
                           "(not only hatch or text), then upload again.")
    allpts = np.vstack([p.points for p in usable])
    lo, hi = allpts.min(axis=0), allpts.max(axis=0)
    extent = float(max(hi - lo)) or 1.0
    tol = join_tol if join_tol is not None else max(1e-4, extent * 2e-4)
    loops, opened = chain_loops(usable, tol)
    if not loops:
        # a second try with a looser join: drawings exported with rounding gaps
        loops, opened = chain_loops(usable, tol * 25)
        if loops:
            warnings.append("Some line ends did not meet exactly; they were joined with a small gap.")
    if not loops:
        raise DrawingError("No closed outline found in the drawing: the lines do not form a closed shape.",
                           "Close the part outline in the CAD program (join the lines into one polyline) and "
                           "export again.")
    # drop degenerate / duplicate loops
    clean: list[Loop] = []
    seen: set[tuple[int, int, int]] = set()
    for lp in loops:
        a = polygon_area(lp.points)
        if a <= (extent * 1e-5) ** 2:
            continue
        c = lp.points.mean(axis=0)
        key = (round(a / max(extent * extent * 1e-6, 1e-12)), round(c[0] / tol), round(c[1] / tol))
        if key in seen:
            continue
        seen.add(key)
        clean.append(lp)
    loops = sorted(clean, key=lambda lp: -polygon_area(lp.points))
    n = len(loops)
    areas = [polygon_area(lp.points) for lp in loops]
    # containment: parent = smallest loop that contains this one
    probes = [lp.points[:: max(1, len(lp.points) // 7)][:7] for lp in loops]
    parent = [-1] * n
    for i in range(n):
        for j in range(i - 1, -1, -1):          # bigger loops come first
            if areas[j] <= areas[i]:
                continue
            if inside(probes[i], loops[j].points).mean() >= 0.7:
                if parent[i] == -1 or areas[j] < areas[parent[i]]:
                    parent[i] = j
    children = [[k for k in range(n) if parent[k] == i] for i in range(n)]
    depth = [0] * n
    for i in range(n):
        d, p = 0, parent[i]
        while p != -1 and d < 50:
            d, p = d + 1, parent[p]
        depth[i] = d
    note_pts = np.array([nt["pos"] for nt in notes if nt.get("pos") is not None], np.float64).reshape(-1, 2)
    frames: set[int] = set()
    for i in range(n):
        if depth[i] != 0:
            continue
        inner_notes = 0
        if len(note_pts):
            inn = inside(note_pts, loops[i].points)
            for c in children[i]:
                inn &= ~inside(note_pts, loops[c].points)
            inner_notes = int(inn.sum())
        if _is_frame(loops[i].points, areas[i], children[i], [lp.points for lp in loops], areas, inner_notes):
            frames.add(i)
    if frames:
        warnings.append("A rectangle round the whole drawing was taken as the sheet border and ignored.")
    # effective depth: frames do not count
    eff = [0] * n
    for i in range(n):
        d, p = 0, parent[i]
        while p != -1:
            if p not in frames:
                d += 1
            p = parent[p]
        eff[i] = d
    out_loops: list[dict[str, Any]] = []
    ids = {i: f"L{k + 1:03d}" for k, i in enumerate(range(n))}
    main = None
    for i, lp in enumerate(loops):
        if i in frames:
            role = "frame"
        elif eff[i] == 0:
            role = "outline"
            if main is None:
                main = i
        elif eff[i] % 2 == 1:
            role = "inner"
        else:
            role = "island"
        shape = classify_closed(lp.points, loose=traced) if role in ("inner", "island") else {
            "shape": "other", "area": areas[i], "center": lp.points.mean(axis=0).tolist()}
        if lp.circle is not None and role != "frame":
            cx, cy, r = lp.circle
            shape = {"shape": "circle", "center": [cx, cy], "diameter": 2 * r, "area": math.pi * r * r,
                     "roundness_rms": 0.0}
        if role == "inner":
            role = {"circle": "hole", "slot": "slot"}.get(shape["shape"], "cutout")
        pts = lp.points
        if signed_area(pts) < 0 and role == "outline":
            pass
        if traced:
            segs = split_by_corners(pts)
        else:
            segs = merge_segments(pts, lp.segments)
        seg_out = []
        for k, sg in enumerate(segs):
            seg_out.append({"id": f"E{k + 1:02d}", "start": int(sg["start"]), "end": int(sg["end"]),
                            "kind": sg.get("kind") or "line",
                            "radius": None if sg.get("radius") is None else _r(sg["radius"]),
                            "length": _r(perimeter(seg_points(pts, sg), closed=False))})
        shp = {k: (_r(v) if isinstance(v, float) else ([_r(x) for x in v] if isinstance(v, list) else v))
               for k, v in shape.items()}
        out_loops.append({"id": ids[i], "role": role, "parent": ids[parent[i]] if parent[i] != -1 else None,
                          "layer": lp.layer, "points": _pts(pts), "area": _r(areas[i]),
                          "perimeter": _r(perimeter(pts)), "segments": seg_out, "shape": shp})
    if main is None:
        raise DrawingError("Only a sheet border was found, no part outline inside it.",
                           "Check the drawing has the part outline as closed lines, or remove the border and export "
                           "again.")
    others = [lp for lp in out_loops if lp["role"] == "outline" and lp["id"] != ids[main]]
    if others:
        warnings.append(f"The drawing has {len(others) + 1} separate outlines (views or parts); the largest is used "
                        "for comparison.")
    paths = [{"layer": p.layer, "points": _pts(p.points)} for p in opened[:2000]]
    keep = [lp for lp in out_loops if lp["role"] != "frame"]
    kpts = np.vstack([np.asarray(lp["points"]) for lp in keep])
    lo, hi = kpts.min(axis=0), kpts.max(axis=0)
    main_loop = next(lp for lp in out_loops if lp["id"] == ids[main])
    mlo = np.asarray(main_loop["points"]).min(axis=0)
    mhi = np.asarray(main_loop["points"]).max(axis=0)
    holes = [lp for lp in out_loops if lp["parent"] == ids[main] and lp["role"] in ("hole", "slot", "cutout")]
    summary = {"outline_size": [_r(mhi[0] - mlo[0], 3), _r(mhi[1] - mlo[1], 3)],
               "outline_area": main_loop["area"],
               "holes": sum(1 for h in holes if h["role"] == "hole"),
               "slots": sum(1 for h in holes if h["role"] == "slot"),
               "cutouts": sum(1 for h in holes if h["role"] == "cutout"),
               "hole_diameters": sorted(_r(h["shape"]["diameter"], 3) for h in holes if h["role"] == "hole"),
               "outlines": 1 + len(others), "loops": len(out_loops), "open_paths": len(opened),
               "notes": len(notes), "dimensions": len(dimensions)}
    return {"version": VERSION, "format": fmt, "units": units, "scale_known": bool(scale_known),
            "unit_note": unit_note, "bbox": [_r(lo[0]), _r(lo[1]), _r(hi[0]), _r(hi[1])],
            "outline": ids[main], "loops": out_loops, "paths": paths, "notes": notes[:500],
            "dimensions": dimensions[:500], "warnings": warnings, "summary": summary, "info": dict(info or {})}


# ------------------------------------------------------------------------------------------------ access helpers
def loop_by_id(model: dict[str, Any], lid: str | None) -> dict[str, Any] | None:
    for lp in model.get("loops", []):
        if lp["id"] == lid:
            return lp
    return None


def main_outline(model: dict[str, Any]) -> dict[str, Any]:
    lp = loop_by_id(model, model.get("outline"))
    if lp is None:
        raise DrawingError("The drawing has no part outline.")
    return lp


def inner_features(model: dict[str, Any], outline_id: str | None = None) -> list[dict[str, Any]]:
    """Holes, slots and cutouts directly inside the outline."""
    oid = outline_id or model.get("outline")
    return [lp for lp in model.get("loops", []) if lp.get("parent") == oid and lp["role"] in ("hole", "slot", "cutout")]


def scaled(model: dict[str, Any], factor: float, units: str) -> dict[str, Any]:
    """A copy of the model with every coordinate multiplied by factor (unit change)."""
    import copy
    m = copy.deepcopy(model)
    f = float(factor)
    for lp in m["loops"]:
        lp["points"] = (np.asarray(lp["points"]) * f).round(5).tolist()
        lp["area"] = _r(lp["area"] * f * f)
        lp["perimeter"] = _r(lp["perimeter"] * f)
        for sg in lp["segments"]:
            sg["length"] = _r(sg["length"] * f)
            if sg.get("radius") is not None:
                sg["radius"] = _r(sg["radius"] * f)
        sh = lp["shape"]
        for k in ("diameter", "length", "width", "roundness_rms"):
            if k in sh:
                sh[k] = _r(sh[k] * f)
        if "area" in sh:
            sh["area"] = _r(sh["area"] * f * f)
        if "center" in sh:
            sh["center"] = [_r(v * f) for v in sh["center"]]
    for p in m["paths"]:
        p["points"] = (np.asarray(p["points"]) * f).round(5).tolist()
    for nt in m["notes"] + m["dimensions"]:
        if nt.get("pos") is not None:
            nt["pos"] = [_r(v * f) for v in nt["pos"]]
        if nt.get("height"):
            nt["height"] = _r(nt["height"] * f)
    m["bbox"] = [_r(v * f) for v in m["bbox"]]
    s = m["summary"]
    s["outline_size"] = [_r(v * f, 3) for v in s["outline_size"]]
    s["outline_area"] = _r(s["outline_area"] * f * f)
    s["hole_diameters"] = [_r(v * f, 3) for v in s["hole_diameters"]]
    m["units"] = units
    return m
