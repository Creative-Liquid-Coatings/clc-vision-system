"""Panorama of everything a PTZ camera can reach, and aiming from pictures (2026-11-25, lane PTZ).

build_panorama(): sweeps the reachable range (or a sub-range) at a wide zoom in a serpentine of overlapping tiles,
places every tile by the extents model, refines the placement by registering overlapping neighbours, and blends them
into one equirectangular picture. The result is saved as a capture of kind "panorama" whose extra.ptz_map says how its
pixels map to pan/tilt:

    pan  = pan_at_x0  + x * pan_per_px          (camera units: the values the camera's Pan / Tilt controls take)
    tilt = tilt_at_y0 + y * tilt_per_px
    az   = az_at_x0 + x / px_per_deg,  el = el_at_y0 - y / px_per_deg   (degrees, same thing in angles)

That linear formula points the optical axis there at the widest zoom; aim_units() adds the zoom-dependent boresight and
backlash corrections. capture_angles() / capture_pixels() convert between any picture that knows where the camera
looked (a panorama or mosaic with extra.ptz_map, or a frame whose meta carries the pose: source.frame_meta.ptz or
extra.ptz_pose) and world directions; that is what click-to-aim and scour use.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from .control import FeaturePtz, PtzError
from .geometry import Grid, View, footprint
from .model import PtzModel, usable_range
from .stitch import Accumulator, Tile, register

MAP_VERSION = 1
PANORAMA_MAX_PIXELS = 12_000_000


# ------------------------------------------------------------------------------------------------ maps
def ptz_map_for(grid: Grid, model: PtzModel, zoom: float | None, serial: str, kind: str) -> dict[str, Any]:
    pdu, tdu = model.pan_deg_per_unit, model.tilt_deg_per_unit
    bp, bt = model.bore(model.zrange()[0])
    return {"version": MAP_VERSION, "serial": serial, "kind": kind, "projection": "equirect",
            "px_per_deg": grid.ppd, "az_at_x0": grid.az0, "el_at_y0": grid.el0,
            "pan_deg_per_unit": pdu, "tilt_deg_per_unit": tdu,
            "pan_at_x0": (grid.az0 - bp) / pdu, "pan_per_px": 1.0 / (grid.ppd * pdu),
            "tilt_at_y0": (grid.el0 - bt) / tdu, "tilt_per_px": -1.0 / (grid.ppd * tdu),
            "zoom": zoom, "width": grid.width, "height": grid.height,
            "note": "pan = pan_at_x0 + x * pan_per_px, tilt = tilt_at_y0 + y * tilt_per_px (camera units, widest "
                    "zoom); az = az_at_x0 + x / px_per_deg, el = el_at_y0 - y / px_per_deg (degrees)"}


def grid_from_map(m: dict[str, Any], scale: float = 1.0) -> Grid:
    """The grid of a ptz_map; scale != 1 for a picture stored at another size (previews)."""
    ppd = float(m["px_per_deg"]) * scale
    return Grid(float(m["az_at_x0"]), float(m["el_at_y0"]), ppd, int(round(m["width"] * scale)),
                int(round(m["height"] * scale)))


def frame_pose(meta: dict[str, Any]) -> dict[str, Any] | None:
    extra = meta.get("extra") or {}
    pose = extra.get("ptz_pose")
    if not pose:
        fm = (meta.get("source") or {}).get("frame_meta") or {}
        pose = fm.get("ptz")
    if not isinstance(pose, dict) or pose.get("pan") is None or pose.get("tilt") is None:
        return None
    return pose


def picture_mapping(meta: dict[str, Any], model: PtzModel | None):
    """('grid', Grid) for maps, ('view', View) for posed frames; raises PtzError when the picture has neither."""
    extra = meta.get("extra") or {}
    m = extra.get("ptz_map")
    if isinstance(m, dict) and m.get("px_per_deg"):
        g = grid_from_map(m)
        if int(meta.get("width") or g.width) != g.width:
            g = grid_from_map(m, int(meta["width"]) / float(m["width"]))
        return "grid", g
    pose = frame_pose(meta)
    if pose is not None and model is not None:
        w, h = int(meta.get("width") or model.width), int(meta.get("height") or model.height)
        dp = int(pose.get("dir_pan") or 1)
        dt = int(pose.get("dir_tilt") or 1)
        return "view", model.view(float(pose["pan"]), float(pose["tilt"]), pose.get("zoom"), dp, dt, size=(w, h))
    raise PtzError("This picture does not record where the camera was pointing. Use a panorama, or a picture taken "
                   "with the PTZ panel (it records pan, tilt and zoom).")


def capture_angles(meta: dict[str, Any], model: PtzModel | None, xs, ys):
    kind, m = picture_mapping(meta, model)
    if kind == "grid":
        return m.angles(xs, ys)
    return m.to_angles(xs, ys)


def capture_pixels(meta: dict[str, Any], model: PtzModel | None, az, el):
    kind, m = picture_mapping(meta, model)
    if kind == "grid":
        return m.pixels(az, el)
    x, y, _ = m.to_pixels(az, el)
    return x, y


def aim_units(model: PtzModel, az: float, el: float, zoom: float | None, current: dict[str, Any] | None) -> tuple[float, float]:
    """Pan/tilt (camera units) that centre direction az/el at this zoom, approached from the current position."""
    pan, tilt = model.units(az, el, zoom, 1, 1)
    if current and current.get("pan") is not None:
        dp = 1 if pan >= float(current["pan"]) else -1
        dt = 1 if tilt >= float(current["tilt"]) else -1
        pan, tilt = model.units(az, el, zoom, dp, dt)
    return pan, tilt


def fov_outline(model: PtzModel, pose: dict[str, Any], n: int = 6) -> tuple[np.ndarray, np.ndarray]:
    v = model.view(float(pose["pan"]), float(pose["tilt"]), pose.get("zoom"))
    return v.outline(n)


# ------------------------------------------------------------------------------------------------ plan
def _centres(lo: float, hi: float, step: float) -> list[float]:
    if hi - lo <= 1e-9:
        return [lo]
    n = int(math.ceil((hi - lo) / max(step, 1e-9))) + 1
    return [lo + (hi - lo) * i / (n - 1) for i in range(n)]


def plan_panorama(model: PtzModel, zoom: float | None, pan_range: tuple[float, float] | None,
                  tilt_range: tuple[float, float] | None, overlap: float = 0.3) -> list[tuple[float, float]]:
    """Serpentine tile centres (camera units) covering the range at this zoom, top row first."""
    pr, tr = model.ranges["pan"], model.ranges["tilt"]
    pa, pb = pan_range or usable_range(model, "pan")
    ta, tb = tilt_range or usable_range(model, "tilt")        # the HD Camera's base hides tilt below -50
    pa, pb = max(min(pa, pb), pr["min"]), min(max(pa, pb), pr["max"])
    ta, tb = max(min(ta, tb), tr["min"]), min(max(ta, tb), tr["max"])
    ov = min(max(float(overlap), 0.1), 0.6)
    step_p = (1 - ov) * model.hfov(zoom) / abs(model.pan_deg_per_unit)
    step_t = (1 - ov) * model.vfov(zoom) / abs(model.tilt_deg_per_unit)
    rows = _centres(ta, tb, step_t)
    up = model.tilt_deg_per_unit > 0
    rows = sorted(rows, reverse=up)                       # top of the picture first
    out: list[tuple[float, float]] = []
    for i, t in enumerate(rows):
        cols = _centres(pa, pb, step_p)
        if i % 2:
            cols = cols[::-1]
        for p in cols:
            out.append((round(p / pr["step"]) * pr["step"], round(t / tr["step"]) * tr["step"]))
    return out


def grid_for_views(views: list[View], ppd: float, max_pixels: float) -> Grid:
    azs, els = [], []
    for v in views:
        a, e = v.outline(10)
        azs.append(a)
        els.append(e)
    az = np.concatenate(azs)
    el = np.concatenate(els)
    centres = np.array([v.pan for v in views])
    az = np.clip(az, centres.min() - 120, centres.max() + 120)
    a0, a1 = float(az.min()), float(az.max())
    e0, e1 = max(float(el.min()), -90.0), min(float(el.max()), 90.0)
    area = max((a1 - a0) * (e1 - e0), 1e-6)
    ppd = min(ppd, math.sqrt(max_pixels / area))
    return Grid.around(a0, a1, e0, e1, ppd)


def downscaled(img: np.ndarray, view: View, target_ppd: float) -> tuple[np.ndarray, View]:
    """A tile shrunk to about the grid's resolution before warping (no aliasing), with its view adjusted."""
    s = target_ppd / max(view.px_per_deg, 1e-9)
    if s > 0.7:
        return img, view
    w, h = max(8, int(round(view.width * s))), max(8, int(round(view.height * s)))
    small = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
    return small, View(w, h, view.f * w / float(view.width), view.pan, view.tilt)


# ------------------------------------------------------------------------------------------------ build
def build_panorama(ptz: FeaturePtz, model: PtzModel, *, zoom: float | None = None,
                   pan_range: tuple[float, float] | None = None, tilt_range: tuple[float, float] | None = None,
                   overlap: float = 0.3, max_pixels: float = PANORAMA_MAX_PIXELS,
                   progress: Callable[[float, str], None] | None = None, check: Callable[[], None] | None = None,
                   partial: Callable[[dict[str, Any]], None] | None = None, guard: Callable[[], None] | None = None,
                   log: Callable[[str], None] | None = None, timeout_s: float = 15.0) -> dict[str, Any]:
    prog = progress or (lambda f, t: None)
    chk = check or (lambda: None)
    t0 = time.perf_counter()
    if zoom is None:
        zoom = model.zrange()[0] if model.ranges.get("zoom") else None
    plan = plan_panorama(model, zoom, pan_range, tilt_range, overlap)
    if len(plan) > 160:
        raise PtzError(f"That panorama needs {len(plan)} pictures; choose a smaller range or a wider zoom.")
    start = ptz.pose()
    rng = ptz.ranges()
    af = bool((rng.get("focus") or {}).get("auto_capable"))
    views: list[View] = []
    tiles: list[Tile] = []
    meta_tiles: list[dict[str, Any]] = []
    prev = (start.get("pan") or 0.0, start.get("tilt") or 0.0)
    dirs = [1, 1]
    est_grid = grid_for_views([model.view(p, t, zoom) for p, t in plan], model.ppd(zoom), max_pixels)
    for i, (p, t) in enumerate(plan):
        chk()
        if guard:
            guard()
        prog(0.9 * i / len(plan), f"Picture {i + 1} of {len(plan)}")
        kw: dict[str, Any] = {"pan": p, "tilt": t}
        if i == 0 and zoom is not None:
            kw["zoom"] = zoom
        if i == 0 and af:
            kw["autofocus"] = True
        tm = time.perf_counter()
        res = ptz.move(**kw, timeout_s=timeout_s)
        if p != prev[0]:
            dirs[0] = 1 if p > prev[0] else -1
        if t != prev[1]:
            dirs[1] = 1 if t > prev[1] else -1
        prev = (p, t)
        frame, sharp = ptz.stable_frame(6) if af else (ptz.grab(), 0.0)
        img = frame.image
        h, w = img.shape[:2]
        v = model.view(p, t, zoom, dirs[0], dirs[1], size=(w, h))
        small, sv = downscaled(img, v, est_grid.ppd)
        tiles.append(Tile(i, small, sv, {"pan": p, "tilt": t}))
        views.append(v)
        box = footprint(v, est_grid)
        mt = {"tile": i, "of": len(plan), "pan": p, "tilt": t, "dir": list(dirs), "settled": res.settled,
              "settle_ms": round(res.settle_ms, 1), "ms": round((time.perf_counter() - tm) * 1000.0, 1),
              "box": list(box) if box else None}
        meta_tiles.append(mt)
        if partial:
            partial(mt)
    prog(0.92, "Placing the pictures")
    grid = grid_for_views(views, model.ppd(zoom), max_pixels)
    for tl in tiles:
        tl.box = footprint(tl.view, grid)
    reg = register(tiles, grid, max_side=384, check=chk)
    prog(0.96, "Blending")
    acc = Accumulator(grid, 3)
    for tl, mt in zip(tiles, meta_tiles):
        v = tl.corrected(grid)
        box = acc.add(tl.image, v)
        mt["box"] = list(box) if box else None
        mt["offset_px"] = [round(tl.offset[0], 2), round(tl.offset[1], 2)]
    image = acc.image(background=0)
    cover = acc.covered()
    # leave the camera where it was
    back = {k: start[k] for k in ("pan", "tilt", "zoom") if start.get(k) is not None and rng.get(k)}
    try:
        ptz.move(**back, wait=False)
    except Exception:  # noqa: BLE001
        pass
    return {"image": image, "covered": cover, "grid": grid, "ptz_map": ptz_map_for(grid, model, zoom, ptz.serial, "panorama"),
            "tiles": meta_tiles, "registration": reg, "zoom": zoom, "seconds": round(time.perf_counter() - t0, 2)}
