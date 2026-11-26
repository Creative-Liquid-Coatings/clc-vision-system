"""Compare a part in a picture with its engineering drawing (2026-11-25, lane DRAW).

    report = compare(image, drawing, region=None, px_per_mm=None, partmap=None, tolerance_mm=1.0, mirror="auto")
    overlay = render_overlay(image, report)

1. The part's silhouette: the part map's outline and holes when the Inspect page made one, else segmentation inside the
   drawn region (segment.py).
2. Alignment drawing -> picture (a similarity: rotation, uniform scale, shift; optionally mirrored = the other hand or the
   part turned over). Coarse: area-weighted centroid and principal axis of part and drawing, scale from the areas (or
   fixed by px_per_mm), 4 rotations x (mirrored or not), each scored by the chamfer distance to the part's edges. Fine:
   robust ICP (Tukey weights, so a damaged edge or a missing hole does not drag the fit) on the edge points.
3. Measurements: every outline segment of the drawing gets its deviation from the part's edge (signed: + = the part
   sticks out beyond the drawing / extra material, - = material missing), holes and slots are checked found / missing /
   moved / wrong size, unexpected holes are reported as extra, and areas of missing or extra material beyond the
   tolerance are listed. Verdict OK when everything is within the tolerance.
Scale: from px_per_mm (given, capture or part map) when known; otherwise from the alignment, which assumes the part is
the drawing's size - then a uniform size error cannot be seen, and the report says so.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np
from scipy.spatial import cKDTree

from .geometry import (
    affine_apply,
    classify_closed,
    fit_circle,
    polygon_area,
    region_moments,
    resample,
    seg_points,
)
from .model import DrawingError, inner_features, main_outline
from .segment import PartShape, SegmentError, from_partmap, segment_part, to_bgr

Progress = Callable[[float, str], None]


CANNOT_JUDGE = "Cannot judge"
OUT_OF_VIEW_SHARE = 0.02        # share of the drawing's outline outside the picture above which there is no verdict


def _noop(_f: float, _t: str) -> None:
    return None


def _similarity(src: np.ndarray, dst: np.ndarray, w: np.ndarray, fixed_scale: float | None) -> np.ndarray:
    """Weighted least-squares similarity (rotation + uniform scale + shift, no reflection) src -> dst, 2 x 3."""
    wsum = float(w.sum())
    if wsum <= 0:
        raise ValueError("no weight")
    ms = (w[:, None] * src).sum(axis=0) / wsum
    md = (w[:, None] * dst).sum(axis=0) / wsum
    a = src - ms
    b = dst - md
    cov = (w[:, None] * b).T @ a / wsum
    u, s, vt = np.linalg.svd(cov)
    d = np.diag([1.0, 1.0 if np.linalg.det(u @ vt) >= 0 else -1.0])
    r = u @ d @ vt
    var_s = float((w * (a * a).sum(axis=1)).sum()) / wsum
    scale = fixed_scale if fixed_scale is not None else float(np.trace(np.diag(s) @ d)) / max(var_s, 1e-12)
    t = md - scale * r @ ms
    return np.column_stack([scale * r, t])


def _mirror_m(mirrored: bool) -> np.ndarray:
    return np.array([[-1.0, 0, 0], [0, 1.0, 0]]) if mirrored else np.array([[1.0, 0, 0], [0, 1.0, 0]])


def _compose(m: np.ndarray, pre: np.ndarray) -> np.ndarray:
    """m o pre (both 2 x 3)."""
    a = np.vstack([m, [0, 0, 1]])
    b = np.vstack([pre, [0, 0, 1]])
    return (a @ b)[:2]


def _angle_scale(m: np.ndarray) -> tuple[float, float, bool]:
    a = m[:, :2]
    det = float(np.linalg.det(a))
    mirrored = det < 0
    b = a @ np.diag([-1.0, 1.0]) if mirrored else a
    scale = math.sqrt(abs(det))
    ang = math.degrees(math.atan2(b[1, 0], b[0, 0]))
    return ang, scale, mirrored


class _Aligner:
    def __init__(self, part: PartShape, src: np.ndarray, fixed_scale: float | None) -> None:
        self.target = part.edge_points(0.5)
        self.tree = cKDTree(self.target)
        self.src = src
        self.fixed = fixed_scale
        lo = self.target.min(axis=0) - 20
        hi = self.target.max(axis=0) + 20
        self.q = min(1.0, 500.0 / float(max(hi - lo)))
        self.lo = lo
        size = np.ceil((hi - lo) * self.q).astype(int) + 2
        edge = np.full((size[1], size[0]), 255, np.uint8)
        pts = np.round((self.target - lo) * self.q).astype(int)
        edge[np.clip(pts[:, 1], 0, size[1] - 1), np.clip(pts[:, 0], 0, size[0] - 1)] = 0
        self.dt = cv2.distanceTransform(edge, cv2.DIST_L2, 3) / self.q

    def chamfer(self, m: np.ndarray, pts: np.ndarray) -> float:
        x = affine_apply(m, pts)
        p = np.round((x - self.lo) * self.q).astype(int)
        h, w = self.dt.shape
        ok = (p[:, 0] >= 0) & (p[:, 0] < w) & (p[:, 1] >= 0) & (p[:, 1] < h)
        d = np.full(len(p), 1e3)
        d[ok] = self.dt[p[ok, 1], p[ok, 0]]
        cap = 0.05 * float(max(self.target.max(axis=0) - self.target.min(axis=0)))
        return float(np.minimum(d, cap).mean())

    def icp(self, m0: np.ndarray, mirrored: bool, iters: int = 60, sub: int = 1) -> tuple[np.ndarray, dict[str, float]]:
        pre = _mirror_m(mirrored)
        src = affine_apply(pre, self.src[::max(1, sub)])
        m = _compose(m0, np.linalg.inv(np.vstack([pre, [0, 0, 1]]))[:2]) if mirrored else m0.copy()
        # m0 maps the original src; convert to a map of the mirrored src (mirror is its own inverse)
        prev = None
        r = np.zeros(len(src))
        w = np.ones(len(src))
        for it in range(iters):
            x = affine_apply(m, src)
            r, idx = self.tree.query(x, k=1)
            sigma = 1.4826 * float(np.median(r)) + 0.3
            c = max(3.0 * sigma, 1.5)
            w = np.where(r < c, (1.0 - (r / c) ** 2) ** 2, 0.0)
            if w.sum() < 10:
                break
            m_new = _similarity(src, self.target[idx], w, self.fixed)
            step = float(np.abs(affine_apply(m_new, src[:: max(1, len(src) // 50)]) -
                                affine_apply(m, src[:: max(1, len(src) // 50)])).max())
            m = m_new
            if prev is not None and step < 1e-3:
                break
            prev = step
        x = affine_apply(m, src)
        r, _ = self.tree.query(x, k=1)
        inl = r < max(2.0, 3.0 * (1.4826 * float(np.median(r)) + 0.3))
        cost = float(np.minimum(r, 6.0).mean())
        stats = {"cost": cost, "rms_px": float(np.sqrt(np.mean(r[inl] ** 2))) if inl.any() else float("inf"),
                 "median_px": float(np.median(r)), "inliers": float(inl.mean()), "iterations": it + 1}
        return _compose(m, pre), stats


def _loop_pts(lp: dict[str, Any]) -> np.ndarray:
    return np.asarray(lp["points"], np.float64).reshape(-1, 2)


def _poly_list(p: np.ndarray, nd: int = 1, cap: int = 400) -> list[list[float]]:
    p = np.asarray(p, np.float64)
    if len(p) > cap:
        p = p[np.linspace(0, len(p) - 1, cap).astype(int)]
    return np.round(p, nd).tolist()


def _interior_samples(poly_px: np.ndarray, shrink_px: float, cap: int = 1500) -> np.ndarray:
    lo = np.floor(poly_px.min(axis=0)).astype(int) - 1
    hi = np.ceil(poly_px.max(axis=0)).astype(int) + 2
    size = hi - lo
    if size[0] * size[1] > 4_000_000:
        f = math.sqrt(4_000_000 / float(size[0] * size[1]))
    else:
        f = 1.0
    w, h = max(2, int(size[0] * f)), max(2, int(size[1] * f))
    m = np.zeros((h, w), np.uint8)
    cv2.fillPoly(m, [np.round((poly_px - lo) * f * 16).astype(np.int32).reshape(-1, 1, 2)], 255, cv2.LINE_8, 4)
    full = m.copy()
    r = int(round(shrink_px * f))
    if r > 0:
        inr = cv2.distanceTransform(m, cv2.DIST_L2, 3).max()
        r = int(min(r, 0.4 * inr))
        if r > 0:
            m = cv2.erode(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
    if not m.any():
        m = full
    ys, xs = np.nonzero(m)
    if len(xs) > cap:
        sel = np.linspace(0, len(xs) - 1, cap).astype(int)
        xs, ys = xs[sel], ys[sel]
    return np.column_stack([xs / f + lo[0], ys / f + lo[1]]).astype(np.float64)


def compare(image: np.ndarray, drawing: dict[str, Any], *, region: Any = None, px_per_mm: float | None = None,
            partmap: dict[str, Any] | None = None, tolerance_mm: float = 1.0, mirror: str = "auto",
            progress: Progress | None = None, scale_source: str = "given") -> dict[str, Any]:
    prog = progress or _noop
    t0 = time.perf_counter()
    timings: dict[str, float] = {}
    warnings: list[str] = []
    tol_in = float(tolerance_mm)
    if not (tol_in > 0 and math.isfinite(tol_in)):
        raise DrawingError("The tolerance must be a positive number of millimetres.")
    mirror = (mirror or "auto").lower()
    # ------------------------------------------------------------------ part
    prog(0.05, "Finding the part")
    part: PartShape | None = None
    if partmap:
        part = from_partmap(partmap)
        if part is not None and px_per_mm is None and partmap.get("px_per_mm"):
            px_per_mm = float(partmap["px_per_mm"])
            scale_source = "part map"
        if region is None and partmap.get("region"):
            region = partmap["region"]
    if part is None:
        try:
            part = segment_part(image, region)
        except SegmentError as exc:
            raise DrawingError(str(exc), exc.action) from exc
    timings["part_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    # ------------------------------------------------------------------ drawing
    outline = main_outline(drawing)
    feats = inner_features(drawing)
    d_out = _loop_pts(outline)
    d_holes = [_loop_pts(f) for f in feats]
    units_d = drawing.get("units", "mm")
    fixed = None
    if px_per_mm is not None and units_d == "mm":
        fixed = float(px_per_mm)
    a_d, c_d, th_d, el_d = region_moments(d_out, d_holes)
    a_p, c_p, th_p, el_p = region_moments(part.outer, part.holes)
    if a_d <= 0 or a_p <= 0:
        raise DrawingError("The part or the drawing outline has no area.")
    s0 = fixed if fixed is not None else math.sqrt(a_p / a_d)
    if fixed is not None:
        ratio = math.sqrt(a_p / a_d) / fixed
        if not 0.6 < ratio < 1.6:
            warnings.append(f"The part looks {ratio:.2f} times the drawing's size at the given scale: check the scale "
                            "(px per mm) or that this is the right drawing.")
    # source points: outline + inner features, about one per image px (capped)
    per = float(np.hypot(*np.diff(np.vstack([d_out, d_out[:1]]), axis=0).T).sum())
    per += sum(float(np.hypot(*np.diff(np.vstack([h, h[:1]]), axis=0).T).sum()) for h in d_holes)
    step = max(per / 4000.0, 1.0 / s0)
    src = np.vstack([resample(d_out, step)[0]] + [resample(h, step)[0] for h in d_holes])
    coarse_pts = src[:: max(1, len(src) // 600)]
    al = _Aligner(part, src, fixed)
    prog(0.2, "Aligning the drawing with the part")
    t1 = time.perf_counter()
    cands: list[tuple[float, np.ndarray, bool, int]] = []
    mirrors = {"auto": (False, True), "no": (False,), "yes": (True,)}.get(mirror, (False, True))
    for mir in mirrors:
        pre = _mirror_m(mir)
        a2, c2, th2, _ = region_moments(affine_apply(pre, d_out), [affine_apply(pre, h) for h in d_holes])
        for k in range(4):
            ang = th_p - th2 + k * math.pi / 2
            ca, sa = math.cos(ang), math.sin(ang)
            r = s0 * np.array([[ca, -sa], [sa, ca]])
            t = c_p - r @ c2
            m = _compose(np.column_stack([r, t]), pre)
            cands.append((al.chamfer(m, coarse_pts), m, mir, k))
    cands.sort(key=lambda c: c[0])
    tried = []
    sub = max(1, len(src) // 700)
    for mir in mirrors:
        mine = [c for c in cands if c[2] == mir][:2]
        for score, m, _mir, k in mine:
            mf, st = al.icp(m, mir, iters=30, sub=sub)
            tried.append((st["cost"], mf, mir, k, st, score))
    tried.sort(key=lambda c: c[0])
    best = tried[0]
    if mirror == "auto" and best[2]:
        plain = [c for c in tried if not c[2]]
        if plain and plain[0][0] <= best[0] * 1.08 + 0.05:
            best = plain[0]
    _cost, m, mirrored, k, _st, _ = best
    m, st = al.icp(m, mirrored, iters=40)               # final fit on every point
    cost = st["cost"]
    timings["align_ms"] = round((time.perf_counter() - t1) * 1000.0, 1)
    ang, s, _mir = _angle_scale(m)
    # ------------------------------------------------------------------ units
    if px_per_mm is not None:
        mm_per_px = 1.0 / float(px_per_mm)
        unit = "mm"
        scale_note = (f"Scale {px_per_mm:.4g} px/mm ({scale_source}).")
    elif units_d == "mm":
        mm_per_px = 1.0 / s
        unit = "mm"
        scale_source = "alignment"
        scale_note = ("Scale taken from the alignment (the part was assumed to be the drawing's size): shape errors "
                      "are measured, a uniform size error is not. Calibrate the camera (px per mm) to measure size.")
        warnings.append(scale_note)
    else:
        mm_per_px = 1.0 / s
        unit = "px"
        scale_source = "none"
        scale_note = ("Neither the picture nor the drawing has a real scale: deviations are in drawing pixels and the "
                      "tolerance is used as drawing pixels.")
        warnings.append(scale_note)
    tol_px = tol_in / mm_per_px
    prog(0.55, "Measuring the outline")
    t2 = time.perf_counter()
    # ------------------------------------------------------------------ outline deviations
    outer_pts, outer_n = part.outer_with_normals(0.5)
    otree = cKDTree(outer_pts)
    segs_out = []
    all_dev = []
    loop_pts = d_out
    seg_step = max(0.5 / s, per / 20000.0)
    for sg in outline["segments"]:
        p = seg_points(loop_pts, sg)
        if len(p) < 2:
            continue
        ps = resample(p, seg_step, closed=False)[0]
        px = affine_apply(m, ps)
        d, j = otree.query(px, k=1)
        # inside the part (the part reaches beyond the drawing line) = +, outside = -
        sign = np.where(((px - outer_pts[j]) * outer_n[j]).sum(axis=1) > 0, -1.0, 1.0)
        dev = d * sign * mm_per_px
        all_dev.append(dev)
        ia = int(np.argmax(np.abs(dev)))
        mx = float(abs(dev[ia]))
        thin = np.linspace(0, len(px) - 1, min(len(px), 120)).astype(int)
        segs_out.append({"id": sg["id"], "kind": sg.get("kind"), "radius": sg.get("radius"),
                         "length": sg.get("length"), "max_dev": round(mx, 3), "signed_max": round(float(dev[ia]), 3),
                         "mean_dev": round(float(np.abs(dev).mean()), 3),
                         "status": "ok" if mx <= tol_in else "out",
                         "where_px": np.round(px[ia], 1).tolist(),
                         "points_px": np.round(px[thin], 1).tolist(), "dev": np.round(dev[thin], 3).tolist()})
    devs = np.concatenate(all_dev) if all_dev else np.zeros(1)
    outline_stats = {"max_dev": round(float(np.abs(devs).max()), 3), "mean_dev": round(float(np.abs(devs).mean()), 3),
                     "within_share": round(float((np.abs(devs) <= tol_in).mean()), 4),
                     "segments_out": sum(1 for x in segs_out if x["status"] == "out"), "segments": len(segs_out)}
    timings["outline_ms"] = round((time.perf_counter() - t2) * 1000.0, 1)
    prog(0.7, "Checking holes and slots")
    t3 = time.perf_counter()
    # ------------------------------------------------------------------ features
    features: list[dict[str, Any]] = []
    part_holes = [{"poly": h, "c": np.asarray(h, np.float64).mean(axis=0), "used": False,
                   "area": polygon_area(h)} for h in part.holes]
    hole_trees = [cKDTree(resample(h, 0.5)[0]) for h in part.holes]
    for f in feats:
        fp = affine_apply(m, _loop_pts(f))
        samples = _interior_samples(fp, tol_px)
        mat = float(part.contains_fast(samples).mean()) if len(samples) else 1.0
        open_share = 1.0 - mat
        shape = f.get("shape") or {}
        exp_c_px = affine_apply(m, np.array([shape.get("center") or _loop_pts(f).mean(axis=0)]))[0]
        entry: dict[str, Any] = {"id": f["id"], "type": f["role"], "open_share": round(open_share, 3),
                                 "center_px": np.round(exp_c_px, 1).tolist(), "polygon_px": _poly_list(fp),
                                 "drawing": {k: shape[k] for k in ("diameter", "length", "width", "angle", "center")
                                             if k in shape}}
        fa = polygon_area(fp)
        match = None
        best_d = float("inf")
        for j, ph in enumerate(part_holes):
            if ph["used"]:
                continue
            dc = float(np.hypot(*(ph["c"] - exp_c_px)))
            reach = math.sqrt(fa / math.pi) + tol_px * 2 + 2
            if dc < reach and 0.15 * fa < ph["area"] < 6 * fa + 50 and dc < best_d:
                match, best_d = j, dc
        if open_share < 0.5 and match is None:
            entry["status"] = "missing" if open_share < 0.15 else "partly blocked"
            entry["note"] = ("No hole in the part here." if open_share < 0.15 else
                             f"Only {open_share * 100:.0f} % of the hole is open.")
        elif match is None:
            entry["status"] = "found"
            entry["note"] = "Open (joined to the edge or another opening)."
        else:
            ph = part_holes[match]
            ph["used"] = True
            hp = ph["poly"]
            meas: dict[str, Any] = {}
            c_meas = np.asarray(hp, np.float64).mean(axis=0)
            if f["role"] == "hole":
                cx, cy, r, _rms = fit_circle(hp)
                if math.isfinite(r):
                    c_meas = np.array([cx, cy])
                    meas["diameter"] = round(2 * r * mm_per_px, 3)
            else:
                cl = classify_closed(hp, loose=True)
                meas["length"] = round(float(cl.get("length", 0.0)) * mm_per_px, 3) if "length" in cl else None
                meas["width"] = round(float(cl.get("width", 0.0)) * mm_per_px, 3) if "width" in cl else None
                c_meas = np.asarray(cl.get("center", c_meas), np.float64)
            offset = float(np.hypot(*(c_meas - exp_c_px))) * mm_per_px
            meas["offset"] = round(offset, 3)
            meas["center_px"] = np.round(c_meas, 1).tolist()
            # edge deviation of the drawing's hole outline from the part's hole edge
            d, _ = hole_trees[match].query(fp, k=1)
            meas["max_dev"] = round(float(d.max()) * mm_per_px, 3)
            entry["measured"] = meas
            size_err = 0.0
            exp_d = shape.get("diameter")
            if f["role"] == "hole" and exp_d and "diameter" in meas:
                exp_mm = float(exp_d) * (1.0 if units_d == "mm" else s * mm_per_px)
                size_err = meas["diameter"] - exp_mm
                meas["size_error"] = round(size_err, 3)
            if offset > tol_in:
                entry["status"] = "moved"
                entry["note"] = f"{offset:.2f} {unit} away from the drawing position."
            elif abs(size_err) > tol_in:
                entry["status"] = "wrong size"
                entry["note"] = f"Diameter {size_err:+.2f} {unit} against the drawing."
            else:
                entry["status"] = "found"
        features.append(entry)
    n_extra = 0
    for j, ph in enumerate(part_holes):
        if ph["used"]:
            continue
        eq_d = 2 * math.sqrt(ph["area"] / math.pi) * mm_per_px
        if eq_d < max(0.5 * tol_in, 3 * mm_per_px):
            continue
        n_extra += 1
        cl = classify_closed(ph["poly"], loose=True)
        kind = {"circle": "hole", "slot": "slot"}.get(cl["shape"], "cutout")
        meas = {"equivalent_diameter": round(eq_d, 3), "center_px": np.round(ph["c"], 1).tolist()}
        if kind == "hole":
            meas["diameter"] = round(float(cl["diameter"]) * mm_per_px, 3)
        features.append({"id": f"X{n_extra:02d}", "type": kind, "status": "extra", "measured": meas,
                         "center_px": np.round(ph["c"], 1).tolist(), "polygon_px": _poly_list(ph["poly"]),
                         "note": "Opening in the part that the drawing does not have."})
    timings["features_ms"] = round((time.perf_counter() - t3) * 1000.0, 1)
    prog(0.85, "Looking for missing or extra material")
    t4 = time.perf_counter()
    material = _material(part, m, d_out, d_holes, feats, features, tol_px, mm_per_px)
    timings["material_ms"] = round((time.perf_counter() - t4) * 1000.0, 1)
    # ------------------------------------------------------------------ verdict
    reasons = []
    out_segs = [x for x in segs_out if x["status"] == "out"]
    if out_segs:
        worst = max(out_segs, key=lambda x: x["max_dev"])
        reasons.append(f"Outline: {len(out_segs)} of {len(segs_out)} edges outside \u00b1{tol_in:g} {unit} "
                       f"(worst {worst['id']}: {worst['signed_max']:+.2f} {unit}).")
    counts = {}
    for f in features:
        counts[f["status"]] = counts.get(f["status"], 0) + 1
    for st_name, word in (("missing", "missing"), ("partly blocked", "partly blocked"), ("moved", "moved"),
                          ("wrong size", "the wrong size"), ("extra", "extra (not in the drawing)")):
        if counts.get(st_name):
            # QA2 #25: at most 3 ids in one reason line ("X01, X02, X03 and 28 more")
            ids = short_list([f["id"] for f in features if f["status"] == st_name])
            n = counts[st_name]
            reasons.append(f"{n} {'opening' if n == 1 else 'openings'} {word}: {ids}.")
    if material["missing"]:
        reasons.append(f"{len(material['missing'])} area(s) of missing material "
                       f"(largest {material['missing'][0]['area']:.1f} {unit}\u00b2).")
    if material["extra"]:
        reasons.append(f"{len(material['extra'])} area(s) of extra material "
                       f"(largest {material['extra'][0]['area']:.1f} {unit}\u00b2).")
    verdict = "NG" if reasons else "OK"
    hw = np.array(image.shape[1::-1], np.float64)
    placed = affine_apply(m, d_out)
    off = (placed[:, 0] < -0.5) | (placed[:, 1] < -0.5) | (placed[:, 0] > hw[0] - 0.5) | (placed[:, 1] > hw[1] - 0.5)
    if off.mean() > 0.01:
        warnings.append(f"About {off.mean() * 100:.0f} % of the drawing's outline falls outside the picture: the part "
                        "is partly out of view, so those edges show as missing.")
    if off.mean() > OUT_OF_VIEW_SHARE:
        # lane CADFIX: edges cut off by the picture border are not defects - no OK/NG on part of a part
        verdict = CANNOT_JUDGE
        reasons = [f"Cannot judge: move the part fully into view (about {off.mean() * 100:.0f} % of the drawing's "
                   "outline falls outside the picture)."]
    if st["inliers"] < 0.5:
        warnings.append("The drawing fits the part poorly (less than half of its edges line up): check that this is "
                        "the right drawing and that the whole part is in the area.")
    if not reasons:
        reasons.append(f"Everything within \u00b1{tol_in:g} {unit}.")
    timings["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    prog(1.0, "Done")
    return {
        "version": 1, "verdict": verdict, "reasons": reasons, "tolerance": tol_in, "unit": unit,
        "scale": {"px_per_mm": round(1.0 / mm_per_px, 6) if unit == "mm" else None, "source": scale_source,
                  "note": scale_note, "drawing_units": units_d},
        "transform": {"matrix": np.round(m, 8).tolist(), "angle_deg": round(ang, 4),
                      "scale_px_per_unit": round(s, 6), "mirrored": bool(mirrored),
                      "fit_rms_px": round(st["rms_px"], 3), "fit_median_px": round(st["median_px"], 3),
                      "inlier_share": round(st["inliers"], 4), "iterations": st["iterations"],
                      "candidates": [{"mirrored": bool(c[2]), "rotation_k": c[3], "cost": round(c[0], 3)}
                                     for c in tried]},
        "part": {"source": part.source, "outline_px": _poly_list(part.outer, 1, 800),
                 "holes_px": [_poly_list(h, 1, 200) for h in part.holes[:200]],
                 "area": round(part.area * mm_per_px * mm_per_px, 2), "info": part.info,
                 "markings_ignored": len(part.markings)},
        "outline": {**outline_stats, "id": outline["id"], "segments_list": segs_out},
        "features": features, "material": material,
        "summary": {"edges": len(segs_out), "edges_out": len(out_segs), "features": len(feats),
                    "found": counts.get("found", 0), "missing": counts.get("missing", 0) + counts.get("partly blocked", 0),
                    "moved": counts.get("moved", 0), "wrong_size": counts.get("wrong size", 0),
                    "extra": counts.get("extra", 0), "max_dev": outline_stats["max_dev"],
                    "mean_dev": outline_stats["mean_dev"]},
        "warnings": warnings, "timings_ms": timings,
        "image_size": [int(image.shape[1]), int(image.shape[0])],
    }


def short_list(items: list[str], keep: int = 3) -> str:
    """'A, B, C and 28 more' - reason lines stay one line (QA2 #25)."""
    items = [str(x) for x in items]
    if len(items) <= keep + 1:
        return ", ".join(items)
    return ", ".join(items[:keep]) + f" and {len(items) - keep} more"


def _in_picture(pt: Any, w: int, h: int) -> bool:
    try:
        x, y = float(pt[0]), float(pt[1])
    except (TypeError, ValueError, IndexError):
        return False
    return math.isfinite(x) and math.isfinite(y) and 0 <= x < w and 0 <= y < h


def _material(part: PartShape, m: np.ndarray, d_out: np.ndarray, d_holes: list[np.ndarray],
              feats: list[dict[str, Any]], features: list[dict[str, Any]], tol_px: float,
              mm_per_px: float) -> dict[str, list[dict[str, Any]]]:
    """Areas where the part has material the drawing does not (extra) or lacks material it should have (missing)."""
    out_px = affine_apply(m, d_out)
    lo = np.minimum(out_px.min(axis=0), part.outer.min(axis=0)) - tol_px - 4
    hi = np.maximum(out_px.max(axis=0), part.outer.max(axis=0)) + tol_px + 4
    q = min(1.0, 1200.0 / float(max(hi - lo)))
    size = (int(math.ceil((hi[1] - lo[1]) * q)) + 1, int(math.ceil((hi[0] - lo[0]) * q)) + 1)

    def poly(p: np.ndarray) -> np.ndarray:
        return np.round((p - lo) * q * 16).astype(np.int32).reshape(-1, 1, 2)

    draw = np.zeros(size, np.uint8)
    cv2.fillPoly(draw, [poly(out_px)], 255, cv2.LINE_8, 4)
    for h in d_holes:
        cv2.fillPoly(draw, [poly(affine_apply(m, h))], 0, cv2.LINE_8, 4)
    pm = part.mask(size, q, (lo[0], lo[1]))
    edge = cv2.Canny(draw, 50, 150)
    dist = cv2.distanceTransform(255 - (edge > 0).astype(np.uint8) * 255, cv2.DIST_L2, 3)
    far = dist > tol_px * q
    skip_missing = np.zeros(size, np.uint8)
    skip_extra = np.zeros(size, np.uint8)
    for f in features:
        if f["status"] == "extra":
            cv2.fillPoly(skip_missing, [poly(np.asarray(f["polygon_px"]))], 255, cv2.LINE_8, 4)
        if f["status"] in ("missing", "partly blocked"):
            cv2.fillPoly(skip_extra, [poly(np.asarray(f["polygon_px"]))], 255, cv2.LINE_8, 4)
    k3 = np.ones((3, 3), np.uint8)
    skip_missing = cv2.dilate(skip_missing, k3, iterations=2)
    skip_extra = cv2.dilate(skip_extra, k3, iterations=2)
    missing = ((draw > 0) & (pm == 0) & far & (skip_missing == 0)).astype(np.uint8)
    extra = ((pm > 0) & (draw == 0) & far & (skip_extra == 0)).astype(np.uint8)
    unit_area = (mm_per_px / q) ** 2
    min_area = max(6.0, (tol_px * q) ** 2)

    def regions(mask: np.ndarray, kind: str) -> list[dict[str, Any]]:
        # join the pieces of one thin strip (a moved edge) before counting; specks go by the minimum area
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        n, lab, st, cen = cv2.connectedComponentsWithStats(mask, connectivity=8)
        found = []
        for i in range(1, n):
            a = st[i, cv2.CC_STAT_AREA]
            if a < min_area:
                continue
            comp = (lab == i).astype(np.uint8)
            cs = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
            c = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
            pts = (c + 0.5) / q + lo
            found.append({"kind": kind, "area": round(float(a) * unit_area, 3),
                          "center_px": np.round(cen[i] / q + lo, 1).tolist(), "polygon_px": _poly_list(pts, 1, 200),
                          "depth": round(float(dist[lab == i].max()) / q * mm_per_px, 3)})
        found.sort(key=lambda r: -r["area"])
        return found[:30]

    return {"missing": regions(missing, "missing"), "extra": regions(extra, "extra")}


# ------------------------------------------------------------------------------------------------ overlay picture
GREEN = (60, 200, 60)
RED = (40, 40, 235)
AMBER = (0, 170, 255)
CYAN = (230, 200, 40)


def render_overlay(image: np.ndarray, report: dict[str, Any], max_side: int = 2400) -> np.ndarray:
    """The picture with the drawing on it: green within tolerance, red outside; missing openings marked red, extra
    ones amber, missing / extra material outlined."""
    img = to_bgr(image)
    h, w = img.shape[:2]
    f = min(1.0, max_side / float(max(h, w)))
    if f < 1.0:
        img = cv2.resize(img, (round(w * f), round(h * f)), interpolation=cv2.INTER_AREA)
    else:
        img = img.copy()
    img = cv2.addWeighted(img, 0.75, np.full_like(img, 0), 0.25, 0)
    th = max(1, int(round(max(img.shape[:2]) / 600)))
    tol = float(report.get("tolerance", 1.0))

    def P(pts: Any) -> np.ndarray:
        return np.round(np.asarray(pts, np.float64) * f * 16).astype(np.int32).reshape(-1, 1, 2)

    for reg in report.get("material", {}).get("missing", []):
        cv2.polylines(img, [P(reg["polygon_px"])], True, RED, th, cv2.LINE_AA, 4)
    for reg in report.get("material", {}).get("extra", []):
        cv2.polylines(img, [P(reg["polygon_px"])], True, AMBER, th, cv2.LINE_AA, 4)
    for sg in report.get("outline", {}).get("segments_list", []):
        pts = np.asarray(sg["points_px"], np.float64)
        dev = np.asarray(sg["dev"], np.float64)
        for i in range(len(pts) - 1):
            bad = max(abs(dev[i]), abs(dev[i + 1])) > tol
            cv2.line(img, tuple(np.round(pts[i] * f * 16).astype(int)), tuple(np.round(pts[i + 1] * f * 16).astype(int)),
                     RED if bad else GREEN, th + (1 if bad else 0), cv2.LINE_AA, 4)
        if sg["status"] == "out":
            x, y = (np.asarray(sg["where_px"]) * f).astype(int)
            cv2.putText(img, f"{sg['id']} {sg['signed_max']:+.2f}", (x + 6, y - 6), cv2.FONT_HERSHEY_SIMPLEX,
                        0.45 * th, RED, th, cv2.LINE_AA)
    for ft in report.get("features", []):
        stt = ft["status"]
        # QA2 #24: features outside the picture have no place on it (they piled up at the top-left); plain names
        if stt in ("out of view", "not visible") or not _in_picture(ft.get("center_px"), w, h):
            continue
        ok = stt in ("found", "located")
        col = GREEN if ok else (AMBER if stt in ("extra", "not seen") else RED)
        poly_px = ft.get("polygon_px") or []
        if len(poly_px) >= 2:
            cv2.polylines(img, [P(poly_px)], True, col, th + (0 if ok else 1), cv2.LINE_AA, 4)
        if not ok:
            x, y = (np.asarray(ft["center_px"], np.float64) * f).astype(int)
            area_px = polygon_area(np.asarray(poly_px, np.float64) * f) if len(poly_px) >= 3 else 1.0
            r = int(max(10, 0.6 * math.sqrt(max(1.0, area_px))))
            cv2.circle(img, (x, y), r, col, th, cv2.LINE_AA)
            cv2.putText(img, f"{ft.get('name') or ft['id']} {stt}", (x + r + 4, y), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5 * th, col, th, cv2.LINE_AA)
    verdict = report.get("verdict", "")
    col = GREEN if verdict == "OK" else RED
    cv2.rectangle(img, (8, 8), (8 + 90 * th, 8 + 34 * th), col, -1)
    cv2.putText(img, verdict, (14, 8 + 27 * th), cv2.FONT_HERSHEY_SIMPLEX, 1.0 * th, (255, 255, 255), 2 * th,
                cv2.LINE_AA)
    return img
