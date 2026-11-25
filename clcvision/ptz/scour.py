"""Scour: look at every pixel of a drawn area, zoomed in, and stitch it into one sharp picture (2026-11-25, lane PTZ).

Input: an overview picture that knows where the camera looked (a panorama / mosaic with extra.ptz_map, or a frame with
its pan/tilt/zoom pose), a polygon on it (overview pixels) and the detail wanted:
    "fine"     the zoom halfway (geometrically) between the widest and the narrowest,
    "finest"   the camera's longest zoom,
    a number   px_per_mm on the part (needs the overview's px_per_mm), or {"px_per_deg": n} / {"zoom": z}.

plan_scour() covers the polygon with overlapping tiles at that zoom (rows top to bottom, serpentine, tiles that do not
touch the polygon are skipped, positions outside the camera's reach are clamped and reported), and estimate_seconds()
predicts the time from the model's settle-time fit before anything moves.
run_scour() visits the tiles: move, settle (picture still + camera reports the target), autofocus or a focus bracket,
grab, sharpness check against the tiles so far (retried once when below half the median), pose check (if something
else moved the camera meanwhile - the station re-applying its program - the tile is taken again), place by the model,
and reports every tile as a partial result for the live UI (its outline on the overview). At the end the tiles are
registered to their neighbours and feather-blended into an equirectangular mosaic (px_per_deg at the tile's centre
resolution), with ptz_map so the mosaic is itself an overview for click-to-aim or a finer scour.
fixed_scour(): a camera without zoom cannot see more than its sensor: the polygon's bounding box is cut from a fresh
full-resolution frame, flagged "no zoom on this camera".
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from .control import FeaturePtz, PtzError, off_target
from .geometry import Grid, footprint
from .model import PtzModel
from .panorama import capture_angles, capture_pixels, picture_mapping, ptz_map_for
from .stitch import Accumulator, Tile, register

MAX_TILES = 400
MAX_MOSAIC_PIXELS = 60_000_000
FOCUS_MS = {"auto": 900.0, "bracket": 1800.0, "none": 150.0}


def densify(poly: np.ndarray, per_edge: int = 8) -> np.ndarray:
    pts = []
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        for k in range(per_edge):
            pts.append(a + (b - a) * (k / per_edge))
    return np.array(pts, dtype=np.float64)


def polygon_angles(meta: dict[str, Any], model: PtzModel, polygon: list[list[float]]) -> np.ndarray:
    poly = np.asarray(polygon, dtype=np.float64).reshape(-1, 2)
    if len(poly) < 3:
        raise PtzError("Draw an area with at least three corners.")
    dense = densify(poly)
    az, el = capture_angles(meta, model, dense[:, 0], dense[:, 1])
    return np.stack([np.asarray(az, np.float64), np.asarray(el, np.float64)], axis=1)


def overview_scale(meta: dict[str, Any], model: PtzModel, at: tuple[float, float]) -> float:
    """Overview pixels per degree near a point (maps: constant; frames: local, from the pose)."""
    kind, m = picture_mapping(meta, model)
    if kind == "grid":
        return float(m.ppd)
    x, y = at
    az0, el0 = m.to_angles(x - 5, y)
    az1, el1 = m.to_angles(x + 5, y)
    return 10.0 / max(math.hypot(float(az1 - az0), float(el1 - el0)), 1e-9)


def choose_detail(model: PtzModel, detail: Any, meta: dict[str, Any], polygon: list[list[float]]) -> dict[str, Any]:
    """The zoom for a detail wish: "fine", "finest" (longest zoom), "best" (the longest zoom calibration measured),
    a px_per_mm number (needs the overview's scale), {"px_per_deg": n} or {"zoom": z}. A zoom beyond what calibration
    measured is flagged unproven: its scale is an extrapolation."""
    zlo, zhi = model.zrange()
    poly = np.asarray(polygon, dtype=np.float64).reshape(-1, 2)
    centre = (float(poly[:, 0].mean()), float(poly[:, 1].mean()))
    ov_ppd = overview_scale(meta, model, centre)
    ov_pxmm = meta.get("px_per_mm")
    notes: list[str] = []
    best = model.proven_zoom if (model.calibrated and model.proven_zoom is not None) else zhi
    best = min(max(float(best), zlo), zhi) if model.ranges.get("zoom") else best
    if isinstance(detail, dict) and detail.get("zoom") is not None:
        zoom = min(max(float(detail["zoom"]), zlo), zhi)
    elif isinstance(detail, dict) and detail.get("px_per_deg"):
        zoom = model.zoom_for_ppd(float(detail["px_per_deg"]))
    elif detail in (None, "", "fine"):
        zoom = model.zoom_for_ppd(math.sqrt(model.ppd(zlo) * model.ppd(best)))
    elif detail == "finest":
        zoom = zhi
    elif detail in ("best", "proven"):
        zoom = best
    else:
        try:
            want = float(detail if not isinstance(detail, dict) else detail.get("px_per_mm"))
        except (TypeError, ValueError):
            raise PtzError("detail must be 'fine', 'best', 'finest' or a number of pixels per mm") from None
        if not ov_pxmm:
            raise PtzError("This overview has no scale (px per mm); set the scale on it first, or ask for 'fine'.")
        mm_per_deg = ov_ppd / float(ov_pxmm)
        need = want * mm_per_deg
        zoom = model.zoom_for_ppd(need)
        if need > model.ppd(zhi) * 1.001:
            notes.append(f"The camera cannot reach {want:g} px/mm here; using its finest "
                         f"({model.ppd(zhi) / mm_per_deg:.2f} px/mm).")
    step = (model.ranges.get("zoom") or {}).get("step") or 1
    zoom = round(zoom / step) * step if model.ranges.get("zoom") else None
    unproven = bool(model.calibrated) and zoom is not None and not model.proven(zoom)
    if unproven:
        notes.append(f"Zoom {zoom:g} is beyond the longest zoom calibration could measure ({model.proven_zoom:g}): "
                     "its scale is an estimate (unproven), so sizes and stitching may be off. 'Best' detail uses the "
                     "longest measured zoom.")
    ppd = model.ppd(zoom)
    pxmm = ppd / (ov_ppd / float(ov_pxmm)) if ov_pxmm else None
    return {"zoom": zoom, "px_per_deg": ppd, "px_per_mm": pxmm, "overview_px_per_deg": ov_ppd, "notes": notes,
            "hfov": model.hfov(zoom), "vfov": model.vfov(zoom), "unproven": unproven,
            "proven_zoom": model.proven_zoom if model.calibrated else None}


def _centres(top: float, bottom: float, size: float, step: float) -> list[float]:
    """Tile centres from top to bottom (top > bottom) so tiles of this size cover the span."""
    span = top - bottom
    if span <= size:
        return [(top + bottom) / 2.0]
    n = int(math.ceil((span - size) / max(step, 1e-9))) + 1
    a, b = top - size / 2.0, bottom + size / 2.0
    return [a + (b - a) * i / (n - 1) for i in range(n)]


COVER_SHRINK = 0.96         # coverage is checked with each tile's central 96 % (pose error, registration margin)
COVER_GOAL = 0.998          # planned coverage of the area to reach before giving up adding tiles
COVER_MAX_PX = 1_500_000    # coverage is computed on a grid of at most this many pixels


def _snap(model: PtzModel, az: float, el: float, zoom: float | None, pdir: int, tdir: int) -> tuple[float, float, bool]:
    """The reachable camera pose (unit steps, inside the ranges) nearest to centring az/el; clamped flag."""
    pr, tr = model.ranges["pan"], model.ranges["tilt"]
    pan, tilt = model.units(az, el, zoom, pdir, tdir)
    pq = round(pan / pr["step"]) * pr["step"]
    tq = round(tilt / tr["step"]) * tr["step"]
    pc, tc = min(max(pq, pr["min"]), pr["max"]), min(max(tq, tr["min"]), tr["max"])
    return float(pc), float(tc), (pc, tc) != (pq, tq)


def _tile_poly(model: PtzModel, pan: float, tilt: float, zoom: float | None, pdir: int, tdir: int, cgrid: Grid) -> np.ndarray:
    v = model.view(pan, tilt, zoom, pdir, tdir)
    inner = type(v)(max(2, int(v.width * COVER_SHRINK)), max(2, int(v.height * COVER_SHRINK)), v.f, v.pan, v.tilt)
    az, el = inner.outline(6)
    gx, gy = cgrid.pixels(az, el)
    return np.stack([gx, gy], 1)


def plan_scour(model: PtzModel, poly_ae: np.ndarray, zoom: float | None, overlap: float = 0.25) -> dict[str, Any]:
    """Tiles that cover the area at this zoom. Tile centres are snapped to poses the head can really take (unit
    steps, inside its range) BEFORE coverage is checked; where snapping merged two tiles or left a gap, tiles are
    added on the gaps until the snapped tiles cover the area (planned coverage, with a margin per tile)."""
    ov = min(max(float(overlap), 0.1), 0.5)
    ppd = model.ppd(zoom)
    hf, vf = model.hfov(zoom), model.vfov(zoom)
    margin = 3.0 / ppd
    az0, az1 = float(poly_ae[:, 0].min()) - margin, float(poly_ae[:, 0].max()) + margin
    el0, el1 = float(poly_ae[:, 1].min()) - margin, float(poly_ae[:, 1].max()) + margin
    w, h = (az1 - az0) * ppd, (el1 - el0) * ppd
    if w * h > MAX_MOSAIC_PIXELS:
        raise PtzError(f"That area at this detail would be a {w * h / 1e6:.0f} MP picture (limit "
                       f"{MAX_MOSAIC_PIXELS / 1e6:.0f} MP): draw a smaller area or ask for less detail.")
    grid = Grid.around(az0, az1, el0, el1, ppd)
    gx, gy = grid.pixels(poly_ae[:, 0], poly_ae[:, 1])
    mask = np.zeros((grid.height, grid.width), np.uint8)
    cv2.fillPoly(mask, [np.round(np.stack([gx, gy], 1) * 16).astype(np.int32)], 1, lineType=cv2.LINE_8, shift=4)
    # coverage grid (coarse copy of the mosaic grid)
    cs = min(1.0, math.sqrt(COVER_MAX_PX / max(float(grid.width * grid.height), 1.0)))
    cgrid = Grid.around(az0, az1, el0, el1, ppd * cs)
    cx, cy = cgrid.pixels(poly_ae[:, 0], poly_ae[:, 1])
    cmask = np.zeros((cgrid.height, cgrid.width), np.uint8)
    cv2.fillPoly(cmask, [np.round(np.stack([cx, cy], 1) * 16).astype(np.int32)], 1, lineType=cv2.LINE_8, shift=4)
    if not cmask.any():
        cmask[int(np.clip(np.mean(cy), 0, cgrid.height - 1)), int(np.clip(np.mean(cx), 0, cgrid.width - 1))] = 1
    area = float(cmask.sum())
    rows = _centres(el1, el0, 0.92 * vf, (1 - ov) * vf)
    tdir = -1 if model.tilt_deg_per_unit > 0 else 1                 # rows go down
    poses: dict[tuple[float, float], dict[str, Any]] = {}
    clamped = skipped = merged = 0
    covered = np.zeros_like(cmask)

    def add(pc: float, tc: float, az: float, el: float, pdir: int, why: str) -> bool:
        nonlocal skipped
        poly = _tile_poly(model, pc, tc, zoom, pdir, tdir, cgrid)
        tile_mask = np.zeros_like(cmask)
        cv2.fillPoly(tile_mask, [np.round(poly * 16).astype(np.int32)], 1, lineType=cv2.LINE_8, shift=4)
        if not (tile_mask & cmask).any():
            skipped += 1
            return False
        np.maximum(covered, tile_mask, out=covered)
        poses[(pc, tc)] = {"pan": pc, "tilt": tc, "az": az, "el": el, "planned": why}
        return True

    for ri, el in enumerate(rows):
        r0 = max(0, int((el1 - (el + vf / 2)) * ppd))
        r1 = min(grid.height, int(math.ceil((el1 - (el - vf / 2)) * ppd)) + 1)
        cols_any = np.nonzero(mask[r0:r1].any(axis=0))[0]
        if len(cols_any) == 0:
            continue
        a_lo = az0 + cols_any.min() / ppd
        a_hi = az0 + cols_any.max() / ppd
        cols = _centres(a_hi, a_lo, 0.92 * hf, (1 - ov) * hf)[::-1]       # left to right
        pdir = 1 if ri % 2 == 0 else -1
        for az in cols:
            pc, tc, cl = _snap(model, az, el, zoom, pdir, tdir)
            clamped += int(cl)
            if (pc, tc) in poses:
                merged += 1                     # two planned centres round to the same pose: refilled below
                continue
            add(pc, tc, az, el, pdir, "grid")
    # refill: centre extra tiles on what the snapped tiles leave uncovered (largest gap first)
    added = 0
    budget = max(8, 2 * len(poses) + 8)
    while budget > 0 and area > 0:
        budget -= 1
        gap = (cmask > 0) & (covered == 0)
        if gap.sum() <= max(1.0, (1.0 - COVER_GOAL) * area):
            break
        n, lab, stats, cents = cv2.connectedComponentsWithStats(gap.astype(np.uint8), connectivity=8)
        k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        ys, xs = np.nonzero(lab == k)
        # aim at the gap pixel nearest to the gap's centroid (a crescent's centroid may lie outside it)
        j = int(np.argmin((xs - cents[k][0]) ** 2 + (ys - cents[k][1]) ** 2))
        gaz, gel = cgrid.angles(float(xs[j]), float(ys[j]))
        pdir = 1
        pc, tc, cl = _snap(model, float(gaz), float(gel), zoom, pdir, tdir)
        if (pc, tc) in poses:               # its nearest pose is taken: step one unit towards the gap
            p_now, t_now = model.units(float(gaz), float(gel), zoom, pdir, tdir)
            pr, tr = model.ranges["pan"], model.ranges["tilt"]
            cand = [(pc + sp * pr["step"], tc + stp * tr["step"]) for sp in (-1, 0, 1) for stp in (-1, 0, 1) if sp or stp]
            cand = [(p, t) for p, t in cand if pr["min"] <= p <= pr["max"] and tr["min"] <= t <= tr["max"]
                    and (p, t) not in poses]
            if not cand:
                break
            pc, tc = min(cand, key=lambda q: (q[0] - p_now) ** 2 + (q[1] - t_now) ** 2)
        if add(pc, tc, float(gaz), float(gel), pdir, "refill"):
            added += 1
        else:
            cmask[ys, xs] = 0               # unreachable gap: stop chasing it
            area = float(cmask.sum()) or area
    planned_cov = float(((covered > 0) & (cmask > 0)).sum() / max(area, 1.0))
    # visiting order: rows top to bottom (by tilt), serpentine along pan
    tv = sorted({t for _, t in poses}, reverse=tdir < 0)
    tiles: list[dict[str, Any]] = []
    for ri, t in enumerate(tv):
        row = sorted((p for p in poses.values() if p["tilt"] == t), key=lambda p: p["pan"], reverse=bool(ri % 2))
        for ci, p in enumerate(row):
            tiles.append({"row": ri, "col": ci, **p})
    if len(tiles) > MAX_TILES:
        raise PtzError(f"That needs {len(tiles)} pictures (limit {MAX_TILES}): draw a smaller area or ask for less detail.")
    if not tiles:
        raise PtzError("The drawn area is outside what the camera can reach.")
    return {"tiles": tiles, "grid": grid, "mask": mask, "skipped": skipped, "clamped": clamped, "zoom": zoom,
            "overlap": ov, "polygon_px": np.stack([gx, gy], 1), "merged": merged, "added": added,
            "planned_coverage": round(planned_cov, 4)}


def estimate_seconds(model: PtzModel, plan: dict[str, Any], current: dict[str, Any] | None, focus: str) -> float:
    cur = current or {}
    p, t, z = cur.get("pan"), cur.get("tilt"), cur.get("zoom")
    total = 0.0
    fm = FOCUS_MS.get(focus, FOCUS_MS["auto"])
    for i, tl in enumerate(plan["tiles"]):
        d_deg = 0.0 if p is None else math.hypot((tl["pan"] - p) * model.pan_deg_per_unit,
                                                 (tl["tilt"] - t) * model.tilt_deg_per_unit)
        d_zoom = abs((plan["zoom"] or 0) - (z or 0)) if i == 0 and z is not None and plan["zoom"] is not None else 0.0
        total += model.settle_estimate_ms(d_deg, d_zoom) + fm + 120.0
        p, t = tl["pan"], tl["tilt"]
    return round(total / 1000.0 + 0.5 + 0.15 * len(plan["tiles"]) * 0.2, 1)


def _outline_on_overview(meta: dict[str, Any], model: PtzModel, view) -> list[list[float]] | None:
    try:
        az, el = view.outline(3)
        x, y = capture_pixels(meta, model, az, el)
        return [[round(float(a), 1), round(float(b), 1)] for a, b in zip(np.ravel(x), np.ravel(y))]
    except Exception:  # noqa: BLE001 - outline is cosmetic
        return None


def run_scour(ptz: FeaturePtz, model: PtzModel, meta: dict[str, Any], polygon: list[list[float]], *,
              detail: Any = "fine", overlap: float = 0.25, focus: str = "auto",
              progress: Callable[[float, str], None] | None = None, check: Callable[[], None] | None = None,
              partial: Callable[[dict[str, Any]], None] | None = None, guard: Callable[[], None] | None = None,
              log: Callable[[str], None] | None = None, timeout_s: float = 15.0,
              plan: dict[str, Any] | None = None, choice: dict[str, Any] | None = None) -> dict[str, Any]:
    prog = progress or (lambda f, t: None)
    chk = check or (lambda: None)
    say = log or (lambda s: None)
    t0 = time.perf_counter()
    choice = choice or choose_detail(model, detail, meta, polygon)
    if plan is None:
        plan = plan_scour(model, polygon_angles(meta, model, polygon), choice["zoom"], overlap)
    zoom, grid = plan["zoom"], plan["grid"]
    rng = ptz.ranges()
    has_focus = rng.get("focus") is not None
    af_capable = bool((rng.get("focus") or {}).get("auto_capable"))
    if not has_focus:
        focus = "none"
    elif focus == "auto" and not af_capable:
        focus = "bracket"
    start = ptz.pose()
    est = estimate_seconds(model, plan, start, focus)
    say(f"{len(plan['tiles'])} tiles at zoom {zoom}, {choice['px_per_deg']:.1f} px/deg, estimate {est:.0f} s")
    tiles: list[Tile] = []
    metas: list[dict[str, Any]] = []
    sharp: list[float] = []
    dirs = [1, 1]
    prev = (start.get("pan"), start.get("tilt"))
    centre_focus: float | None = None
    span = 150.0
    n = len(plan["tiles"])

    def shoot(target: dict[str, Any]) -> tuple[Any, float, float | None]:
        nonlocal centre_focus
        if focus == "auto":
            fr, s = ptz.autofocus_frame()
            return fr, s, None
        if focus == "bracket":
            if centre_focus is None:
                if af_capable:
                    ptz.autofocus_frame()
                    centre_focus = float(ptz.pose().get("focus") or rng["focus"]["default"])
                    ptz.command(autofocus=False)
                else:
                    centre_focus = float(ptz.pose().get("focus") or rng["focus"]["default"])
            fr, s, v, _ = ptz.focus_bracket(centre_focus, span, 5, overshoot=model.backlash_focus or 0.0)
            centre_focus = v
            return fr, s, v
        fr, s = ptz.stable_frame(4)
        return fr, s, None

    for i, tl in enumerate(plan["tiles"]):
        chk()
        prog(0.92 * i / n, f"Tile {i + 1} of {n}")
        tm = time.perf_counter()
        # zoom with every tile (an unchanged target costs nothing): a camera whose owner re-applied its own view
        # meanwhile (the live station's camera keeper reopens a dropped camera with the program's Zoom 2000; seen on
        # the real HD Camera, 2026-11-25) is put back and the check below sees the difference
        kw: dict[str, Any] = {"pan": tl["pan"], "tilt": tl["tilt"], **({"zoom": zoom} if zoom is not None else {})}
        if i == 0 and focus == "auto":
            kw["autofocus"] = True
        retried = redone = False
        frame = None
        s = 0.0
        fval = None
        for attempt in range(3):
            if guard:
                guard()
            res = ptz.move(**kw, timeout_s=timeout_s)
            frame, s, fval = shoot(res.target)
            med = float(np.median(sharp)) if sharp else 0.0
            if med > 0 and s < 0.5 * med and not retried:
                retried = True
                ptz.settle(res.target, timeout_s=timeout_s)
                f2, s2, v2 = shoot(res.target)
                if s2 > s:
                    frame, s, fval = f2, s2, v2
            now = ptz.pose()
            moved = off_target(now, {k: v for k, v in res.target.items() if k in ("pan", "tilt", "zoom")},
                               getattr(ptz, "tolerance", None))
            if focus == "auto" and now.get("autofocus") is False:
                moved["autofocus"] = (True, False)
            if not moved:
                break
            redone = True                       # someone moved the camera meanwhile: take it again
            say(f"tile {i + 1}: camera was moved during the shot ({moved}); taking it again")
            kw = {"pan": tl["pan"], "tilt": tl["tilt"], **({"zoom": zoom} if zoom is not None else {})}
            if focus == "auto":
                kw["autofocus"] = True
        if tl["pan"] != prev[0] and prev[0] is not None:
            dirs[0] = 1 if tl["pan"] > prev[0] else -1
        if tl["tilt"] != prev[1] and prev[1] is not None:
            dirs[1] = 1 if tl["tilt"] > prev[1] else -1
        prev = (tl["pan"], tl["tilt"])
        img = frame.image
        hh, ww = img.shape[:2]
        v = model.view(tl["pan"], tl["tilt"], zoom, dirs[0], dirs[1], size=(ww, hh))
        tile = Tile(i, img, v, dict(tl))
        tile.box = footprint(v, grid)
        tiles.append(tile)
        sharp.append(float(s))
        mt = {"tile": i, "of": n, "row": tl["row"], "col": tl["col"], "pan": tl["pan"], "tilt": tl["tilt"],
              "zoom": zoom, "dir": list(dirs), "sharpness": round(float(s), 2), "retried": retried, "redone": redone,
              "focus": fval, "ms": round((time.perf_counter() - tm) * 1000.0, 1),
              "box": list(tile.box) if tile.box else None, "outline": _outline_on_overview(meta, model, v)}
        metas.append(mt)
        if partial:
            partial(mt)
    prog(0.93, "Registering the tiles")
    reg = register(tiles, grid, max_side=512, check=chk)
    prog(0.97, "Blending")
    acc = Accumulator(grid, 3 if tiles[0].image.ndim == 3 else 1)
    for tile, mt in zip(tiles, metas):
        box = acc.add(tile.image, tile.corrected(grid))
        mt["box"] = list(box) if box else None
        mt["offset_px"] = [round(tile.offset[0], 2), round(tile.offset[1], 2)]
    image = acc.image(background=0, dtype=tiles[0].image.dtype if tiles[0].image.dtype == np.uint16 else np.uint8)
    covered = acc.covered()
    mask = plan["mask"].astype(bool)
    coverage = float((covered & mask).sum() / max(mask.sum(), 1))
    back = {k: start[k] for k in ("pan", "tilt", "zoom") if start.get(k) is not None and rng.get(k)}
    try:
        ptz.move(**back, wait=False)
    except Exception:  # noqa: BLE001
        pass
    med = float(np.median(sharp)) if sharp else 0.0
    return {"image": image, "grid": grid, "ptz_map": ptz_map_for(grid, model, zoom, ptz.serial, "mosaic"),
            "tiles": metas, "registration": reg, "coverage": round(coverage, 4), "zoom": zoom,
            "px_per_deg": choice["px_per_deg"], "px_per_mm": choice["px_per_mm"], "notes": choice["notes"],
            "sharpness": {"median": round(med, 2), "min": round(min(sharp), 2) if sharp else 0.0,
                          "min_relative": round(min(sharp) / med, 3) if med > 0 else None},
            "polygon": [[round(float(x), 1), round(float(y), 1)] for x, y in plan["polygon_px"][::8]],
            "skipped": plan["skipped"], "clamped": plan["clamped"], "focus": focus,
            "estimate_seconds": est, "seconds": round(time.perf_counter() - t0, 2)}


def fixed_scour(image: np.ndarray, meta: dict[str, Any], polygon: list[list[float]]) -> dict[str, Any]:
    """No zoom: the polygon's bounding box from a fresh full-resolution frame."""
    poly = np.asarray(polygon, dtype=np.float64).reshape(-1, 2)
    if len(poly) < 3:
        raise PtzError("Draw an area with at least three corners.")
    h, w = image.shape[:2]
    ow, oh = float(meta.get("width") or w), float(meta.get("height") or h)
    sx, sy = w / ow, h / oh
    p = poly * np.array([sx, sy])
    x0, y0 = max(0, int(math.floor(p[:, 0].min())) - 4), max(0, int(math.floor(p[:, 1].min())) - 4)
    x1, y1 = min(w, int(math.ceil(p[:, 0].max())) + 5), min(h, int(math.ceil(p[:, 1].max())) + 5)
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise PtzError("The drawn area is outside the picture.")
    crop = image[y0:y1, x0:x1].copy()
    pxmm = meta.get("px_per_mm")
    return {"image": crop, "polygon": [[round(float(a - x0), 1), round(float(b - y0), 1)] for a, b in p],
            "offset": [x0, y0], "scale": [sx, sy], "px_per_mm": (float(pxmm) * sx) if pxmm else None,
            "flags": ["no zoom on this camera"], "coverage": 1.0, "tiles": 1}
