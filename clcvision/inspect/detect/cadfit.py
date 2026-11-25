"""Part number, hand and 3D pose of a drawn part from its CAD drawing (lane MAP2, 2026-11-25).

identify() uses this for CAD candidates: the part map's outline is lined up with the drawing in 3D
(clcvision.cad.register: view search + silhouette/edge refinement - the station's own locate.cad teach method), the
5 mounting holes and the clip towers are projected into the picture, and the hand is decided from evidence a
silhouette cannot give:

* A left-hand and a right-hand part are mirror images. Seen from the other side, the mirror twin has (almost) the
  same outline - so the outline alone cannot tell the hands apart (both fit at 0.84-0.92 on the reference photo).
* What differs is the SIDE the camera sees: the clip towers stand on one face of the panel. For the twin we use the
  pose that shows the same outline (R_twin = R . H . D: D = the drawing's mirror axis, H = the reflection through the
  panel's thin axis - two reflections make a rotation), refine it, and ask for both hands: are the clip sites on the
  side facing the camera (depth test against a z-buffer of the drawing), and are clips seen there?
  Facing + clip seen = for that hand; clip seen where that hand's towers would face away = against it.
* A part number read on the label (e.g. "PT01356769|7") decides it outright.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

SITE_TOL_MM = 10.0         # a site this much behind the nearest surface at its pixel is hidden by the panel


def _outline_mask(pm: dict[str, Any], size: tuple[int, int]) -> tuple[np.ndarray, tuple[int, int, int, int]] | None:
    if not pm.get("outline") or len(pm["outline"]) < 3:
        return None
    w, h = size
    m = np.zeros((h, w), np.uint8)
    poly = np.round(np.asarray(pm["outline"], np.float64)).astype(np.int32)
    cv2.fillPoly(m, [poly], 255)
    x0, y0 = poly.min(axis=0)
    x1, y1 = poly.max(axis=0)
    pad = 10
    return m, (max(0, int(x0) - pad), max(0, int(y0) - pad), min(w, int(x1) + pad), min(h, int(y1) + pad))


def thin_axis(model: Any) -> np.ndarray:
    v = model.vertices[:: max(1, len(model.vertices) // 6000)]
    _u, _s, vt = np.linalg.svd(v - v.mean(axis=0), full_matrices=False)
    return vt[2] / np.linalg.norm(vt[2])


def twin_pose(pose: Any, model: Any, mirror_axis: int) -> Any:
    """The twin's pose that shows (nearly) the same outline as 'pose' shows of 'model' (see the module notes)."""
    from ...cad.render import CameraPose
    n = thin_axis(model)
    H = np.eye(3) - 2.0 * np.outer(n, n)
    D = np.eye(3)
    D[mirror_axis, mirror_axis] = -1.0
    R = pose.rotation() @ H @ D
    rv = cv2.Rodrigues(R)[0].ravel()
    return CameraPose((float(rv[0]), float(rv[1]), float(rv[2])), tuple(float(v) for v in pose.tvec), float(pose.f))


def depth_buffer(model: Any, pose: Any, size: tuple[int, int], scale: float = 0.25) -> np.ndarray:
    """Nearest surface depth (mm) per pixel at 'scale' (vertex splatting, gaps closed by a 5 x 5 min filter)."""
    from ...cad.render import camera_points, project
    w, h = int(size[0] * scale), int(size[1] * scale)
    z = camera_points(model.vertices, pose)[:, 2]
    uv = project(model.vertices, pose, size, scale)
    ok = np.isfinite(uv).all(axis=1) & (z > 0)
    u = np.round(uv[ok, 0]).astype(int)
    v = np.round(uv[ok, 1]).astype(int)
    zz = z[ok]
    inside = (u >= 0) & (v >= 0) & (u < w) & (v < h)
    zb = np.full((h, w), np.inf, np.float32)
    np.minimum.at(zb, (v[inside], u[inside]), zz[inside].astype(np.float32))
    zb[~np.isfinite(zb)] = 1e9
    return cv2.erode(zb, np.ones((5, 5), np.uint8))


def project_sites(model: Any, pose: Any, size: tuple[int, int], radius_px: float) -> list[dict[str, Any]]:
    """Clip sites in the picture: centre, search radius, visible (on the face towards the camera), in view."""
    from ...cad.render import camera_points, project
    if not model.sites:
        return []
    names = sorted(model.sites)
    pts = np.array([model.sites[k] for k in names], np.float64)
    uv = project(pts, pose, size)
    z = camera_points(pts, pose)[:, 2]
    scale = 0.25
    zb = depth_buffer(model, pose, size, scale)
    out = []
    for name, (u, v), zs in zip(names, uv, z, strict=True):
        in_view = bool(np.isfinite([u, v]).all() and 0 <= u < size[0] and 0 <= v < size[1])
        visible, gap = False, 0.0
        if in_view:
            uu, vv = int(u * scale), int(v * scale)
            near = zb[max(0, vv - 2):vv + 3, max(0, uu - 2):uu + 3]
            gap = float(zs - near.min()) if near.size else 0.0
            visible = bool(near.size and gap <= SITE_TOL_MM)
        out.append({"id": name, "center": [round(float(u), 1), round(float(v), 1)], "radius": round(radius_px, 1),
                    "visible": visible, "in_view": in_view, "depth_mm": round(float(zs), 1),
                    "behind_mm": round(gap, 1) if in_view else None})
    return out


def project_holes(model: Any, pose: Any, size: tuple[int, int]) -> list[dict[str, Any]]:
    from ...cad.render import camera_points, project
    if not len(model.holes):
        return []
    uv = project(model.hole_centers, pose, size)
    z = camera_points(model.hole_centers, pose)[:, 2]
    return [{"id": hole.id, "center": [round(float(p[0]), 1), round(float(p[1]), 1)],
             "radius_px": round(float(hole.radius * pose.f / max(1e-6, zz)), 1)}
            for hole, p, zz in zip(model.holes, uv, z, strict=True) if np.isfinite(p).all()]


def hand_word(text: str) -> str | None:
    """'RH' / 'LH' when the label text names one hand (RH, LH, RIGHT HAND, LEFT HAND), else None."""
    import re
    t = text.upper()
    rh = bool(re.search(r"\bRH\b|RIGHT[ -]?HAND", t))
    lh = bool(re.search(r"\bLH\b|LEFT[ -]?HAND", t))
    return "RH" if rh and not lh else ("LH" if lh and not rh else None)


def _near(features: list[dict[str, Any]], types: tuple[str, ...], xy: list[float], r: float) -> dict[str, Any] | None:
    best, bd = None, None
    for f in features:
        if f["type"] not in types:
            continue
        d = math.hypot(f["center"][0] - xy[0], f["center"][1] - xy[1])
        if d <= r and (bd is None or d < bd):
            best, bd = f, d
    return best


def register_hands(image: np.ndarray, pm: dict[str, Any], lib: Any, parts: list[str], *, focal: float | None = None,
                   progress: Callable[[float, str], None] | None = None, fast: bool = False) -> dict[str, Any] | None:
    """3D registration of the part map's outline with the drawings 'parts' (a mirror pair is checked by hand).

    Returns {"ok", "message", "candidates": {part: {hand, iou, edge_fit_px, pose, sites, holes, hand_score,
    evidence [..], against [..]}}, "best", "timings_ms"} or None when there is no outline / no drawing.
    Lane SPEED3: cad.register fits the candidate views side by side in worker processes (identical results);
    fast=True would refine the twin with the approximate fast path."""
    from ...cad.model import mirror_axis
    from ...cad.register import RegistrationError, hypotheses, register
    prog = progress or (lambda f, t: None)
    h, w = image.shape[:2]
    got = _outline_mask(pm, (w, h))
    if got is None or lib is None or not parts:
        return None
    mask, box = got
    t0 = time.perf_counter()
    models = {}
    for pn in parts:
        try:
            models[pn] = lib.get(pn)
        except Exception:  # noqa: BLE001, S112 - a broken drawing is skipped
            continue
    if not models:
        return None
    f = float(focal or 0.615 * w)
    prog(0.1, "Comparing the outline with the drawings")
    coarse = {}
    for pn, m in models.items():
        try:
            hy = hypotheses(m, mask, f, (w, h), keep=1)
        except Exception:  # noqa: BLE001
            hy = []
        coarse[pn] = float(hy[0]["coarse_iou"]) if hy else 0.0
    first = max(coarse, key=lambda k: coarse[k])
    prog(0.2, f"Lining up drawing {first} in 3D")
    timings = {"coarse_ms": round((time.perf_counter() - t0) * 1000.0, 1)}
    t1 = time.perf_counter()
    try:
        reg = register(image, models[first], box, focal=f, mask=mask, fast=fast)
    except RegistrationError as exc:
        return {"ok": False, "message": f"The drawing could not be lined up with the outline: {exc}",
                "candidates": {}, "best": None, "coarse": coarse, "timings_ms": timings}
    timings["register_ms"] = round((time.perf_counter() - t1) * 1000.0, 1)
    regs = {first: reg}
    for pn, m in models.items():
        if pn == first:
            continue
        axis = mirror_axis(models[first], m)
        prog(0.6, f"Checking the other hand ({pn})")
        t2 = time.perf_counter()
        try:
            hint = twin_pose(reg.pose, models[first], axis) if axis is not None else reg.pose
            regs[pn] = register(image, m, box, focal=f, hint=hint, mask=mask, fast=fast)
        except RegistrationError:
            pass
        timings[f"twin_{pn}_ms"] = round((time.perf_counter() - t2) * 1000.0, 1)
    feats = pm.get("features") or []
    part_size = float(max(np.ptp(np.asarray(pm["outline"])[:, 0]), np.ptp(np.asarray(pm["outline"])[:, 1])))
    radius = max(25.0, 0.05 * part_size)
    texts = " ".join([str(x) for x in (pm.get("summary") or {}).get("part_numbers") or []]
                     + [str(c) for c in (pm.get("summary") or {}).get("codes") or []]
                     + [str(t) for t in (pm.get("summary") or {}).get("texts") or []]).upper()
    cands = {}
    for pn, r in regs.items():
        m = models[pn]
        sites = project_sites(m, r.pose, (w, h), radius)
        holes = project_holes(m, r.pose, (w, h))
        ev, ag = [], []
        score = 0.0
        for s in sites:
            clip = _near(feats, ("clip", "fastener"), s["center"], s["radius"])
            s["clip_seen"] = clip is not None
            if not s["in_view"]:
                continue
            if s["visible"] and clip is not None:
                score += 1.0
                ev.append(f"Clip site {s['id']} faces the camera and a clip is there.")
            elif s["visible"]:
                score -= 0.3
                ag.append(f"Clip site {s['id']} faces the camera but no clip was found there.")
            elif clip is not None:
                score -= 1.0
                ag.append(f"A clip is seen where {pn}'s clip site {s['id']} would face away from the camera.")
        seen_holes = sum(1 for hh in holes if _near(feats, ("hole", "slot"), hh["center"], max(15.0, 2.5 * hh["radius_px"])))
        if holes:
            (ev if seen_holes >= max(2, len(holes) // 2) else ag).append(
                f"{seen_holes} of {len(holes)} mounting holes are at their drawing positions.")
        label = pn.upper() in texts.replace(" ", "")
        if label:
            score += 3.0
            ev.insert(0, f"The label reads part number {pn}.")
        said = hand_word(texts)
        if said and m.hand:                       # a label printed "RH MIDNIGHT ..." (lane PTZREAL)
            if said == m.hand.upper():
                score += 2.0
                ev.insert(0, f"The label says {said}.")
            else:
                score -= 2.0
                ag.insert(0, f"The label says {said}, not {m.hand}.")
        cands[pn] = {"part_number": pn, "hand": m.hand, "iou": round(float(r.iou), 4),
                     "edge_fit_px": None if not math.isfinite(r.edge_fit_px) else round(float(r.edge_fit_px), 2),
                     "pose": r.pose.to_dict(), "sites": sites, "holes": holes, "holes_seen": seen_holes,
                     "hand_score": round(score, 3), "label": label, "evidence": ev, "against": ag}
    best = max(cands.values(), key=lambda c: (c["hand_score"], c["iou"]))
    others = [c for c in cands.values() if c is not best]
    margin = best["hand_score"] - max((c["hand_score"] for c in others), default=0.0)
    decided = bool(others) and margin >= 1.0
    if decided:
        msg = (f"{best['part_number']} {best['hand']}: the drawing lines up in 3D (overlap {best['iou']:.2f}) and "
               f"the clip towers are on the side the camera sees.")
    elif others:
        msg = (f"The outline fits {', '.join(sorted(cands))} equally; the hand is not decided "
               "(read the part number on the label, or show the clip side).")
    else:
        msg = f"The drawing {best['part_number']} lines up in 3D (overlap {best['iou']:.2f})."
    timings["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return {"ok": True, "message": msg, "candidates": cands, "best": best["part_number"], "decided": decided,
            "margin": round(margin, 3), "coarse": coarse, "timings_ms": timings, "radius_px": round(radius, 1)}
