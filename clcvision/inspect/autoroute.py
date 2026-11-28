"""One-click full inspection program - the planner (lane AUTO, 2026-11-25).

From one overview picture of a part (a PTZ camera at its wide view, or a fixed camera), work out everything a full
program needs, the way the original app's hand-made PTZ route did for one part - but automatically for any part with
a drawing:

1. identify(): which drawing (part number), which hand (LH / RH) and which side faces the camera (A show face / B back
   with the clip towers), and the 3D pose - the station's own CAD registration (clcvision.cad.register) with the
   camera's known focal length, the mirror twin turned over as the competing hypothesis, and auto_cad.side_and_hand to
   decide between them (label text first, then the inside structure; the outline alone only gives an unsure guess,
   because mirror twins have mirror outlines);
2. plan_sites(): every clip tower and mounting hole of the drawing that the camera can see (projected with the pose,
   self-occlusion from a shaded render), the label (from the part map, find_label, or a click: label_at, a bare
   {x, y} counts as clicked), each with the picture scale
   it gets in the overview (px per mm = focal / depth) and the scale its check needs;
3. plan_route(): for a PTZ camera the zoom each site needs (calibrated zoom -> focal length table), sites that fit in
   one zoomed picture grouped into one shot, the pan / tilt of each shot, the order with the least travel (nearest
   neighbour + 2-opt on the camera's own settle-time model) and a time estimate (moves + settle + focus + grab).
   For a fixed camera: whether the overview is sharp enough for each check, and what lens or distance would be.

Shots are aimed exactly the way the station's runtime aims (runtime/aim.py aim_angles: linear in overview pixels,
rounded to whole camera units), so the close-ups taught now are the close-ups the program gets at run time; when that
linear aim would push a site out of the zoomed picture, the shot zooms out until it fits (reported as aim_note).
"""
from __future__ import annotations

import itertools
import math
import time
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from ..cad.model import CadLibrary, CadModel, CadModelError, mirror_axis
from ..cad.register import hypotheses, segment_part
from ..cad.render import CameraPose, project
from ..runtime.aim import model_aim, model_problem
from . import auto_cad, hand

RAD = math.pi / 180.0
# picture scale each check needs (px per mm at the part), "normal" detail
NEED_PX_PER_MM = {"clip": 4.0, "hole": 3.0, "label": 6.0}
DETAIL = {"quick": 0.6, "normal": 1.0, "fine": 1.5}
CHECK = {"clip": "Clip present and seated", "hole": "Hole open", "label": "Label present and readable"}
# lane LABEL (2026-11-28): the label close-up is planned so its PRINT can be read, not just found. Live HD Camera label
# close-ups at 7 zooms: letters 15 px tall read part number, hand and colour name 3/3, 20 px every field 3/3, 10-12 px
# misread, 6-8 px nothing. Plan 18 px letters. The letter height is not visible on the overview (2-3 px): it is taken
# as LETTER_SHARE of the label's short side (live label: 1.28 mm letters on a 26.5 mm label), else LETTER_MM.
LETTER_PX = 18.0
LETTER_SHARE = 0.048
LETTER_MM = 1.3


def label_need(size_px: Any, px_per_mm: float, factor: float = 1.0) -> tuple[float, float]:
    """(need px/mm, letter mm) of a label close-up whose print must be read: LETTER_PX letters, the letter height from
    the label's size on the overview (size_px [w, h] at px_per_mm) or LETTER_MM. Detail 'quick' does not lower it
    (smaller print is not readable); 'fine' raises it."""
    letter = LETTER_MM
    try:
        short = min(float(size_px[0]), float(size_px[1])) / max(float(px_per_mm), 1e-6)
        if short > 0:
            letter = float(min(max(LETTER_SHARE * short, 0.9), 4.0))
    except (TypeError, ValueError, IndexError):
        pass
    return max(NEED_PX_PER_MM["label"], LETTER_PX / letter) * max(1.0, factor), letter
FIT_FRACTION = 0.70          # sites of one shot must lie inside this central part of the zoomed picture
FOCUS_MS = {"auto": 900.0, "bracket": 1800.0, "none": 150.0}
GRAB_MS = 120.0


class AutoRouteError(ValueError):
    """Nothing to plan (no drawing fits, no sites visible)."""


def _say(progress: Callable[[float, str], None] | None, f: float, text: str) -> None:
    if progress is not None:
        progress(f, text)


# ------------------------------------------------------------------------------------------------ identify
def part_box(image: np.ndarray, region: list[list[float]] | None = None, margin: float = 0.03) -> tuple[int, int, int, int]:
    """Box round the part: the drawn region, else the largest blob that differs from the frame border's colour
    (the background is what touches the border), else the whole picture less a margin."""
    h, w = image.shape[:2]
    if region:
        p = np.asarray(region, np.float64).reshape(-1, 2)
        x0, y0 = p.min(axis=0)
        x1, y1 = p.max(axis=0)
        return (int(max(0, x0)), int(max(0, y0)), int(min(w, x1)), int(min(h, y1)))
    auto = _blob_box(image)
    if auto is not None:
        return auto
    return (int(w * margin), int(h * margin), int(w * (1 - margin)), int(h * (1 - margin)))


ASK_AREA = "Draw the area round the part"
# lane CADFIX: a part region found without a drawn area must look like one object in front of the background
REGION_MAX_COVER = 0.85         # box share of the picture (a fixed camera close to the part: about 0.6)
REGION_MIN_COVER = 0.06         # an overview shows the whole part; a smaller blob is a detail (a label, a lamp, a clip)
REGION_MAX_SIDES = 2            # picture sides the object may touch (a part can stand on the lower edge and one side)
# ... and the answer must be sure, else the wizard asks for the area instead of naming a part
NO_AREA_MIN_IOU = 0.8


def part_region(image: np.ndarray) -> dict[str, Any]:
    """The part's box on a whole picture (no area drawn) and whether it can be trusted.

    The part is the largest object that differs from the picture's border colour. It is not trusted when that object
    fills nearly all of the picture (85 %) or touches three or four picture sides: then it is the background furniture
    (a cabinet, a bench, a wall) rather than a part placed in front of it. Returns {box, ok, why, cover, sides}."""
    h, w = image.shape[:2]
    blob = _blob_box(image, with_raw=True)
    if blob is None:
        return {"box": None, "ok": False, "cover": None, "sides": None,
                "why": "nothing in the picture stands out from the background"}
    box, raw = blob
    x0, y0, x1, y1 = raw
    m = 0.02
    sides = int(x0 <= m * w) + int(y0 <= m * h) + int(x1 >= (1 - m) * w) + int(y1 >= (1 - m) * h)
    cover = (x1 - x0) * (y1 - y0) / float(w * h)
    ok = REGION_MIN_COVER <= cover <= REGION_MAX_COVER and sides <= REGION_MAX_SIDES
    if ok:
        why = ""
    elif cover < REGION_MIN_COVER:
        why = (f"the only object that stands out from the background is small ({100 * cover:.0f} % of the picture) - "
               "it is probably a detail, not the whole part (aim the camera wide at the whole part)")
    else:
        why = ("the largest object that stands out from the background fills most of the picture or runs off its "
               "sides - it is probably the furniture behind the part, not the part")
    return {"box": box, "ok": bool(ok), "why": why, "cover": round(cover, 3), "sides": sides}


def apply_moves(sites: list[dict[str, Any]], moves: dict[str, Any], size: tuple[int, int]) -> list[dict[str, Any]]:
    """Sites placed by hand in the wizard (step 3 'Move', lane CADFIX): site id -> [x, y] on the overview. A moved
    site is shown and planned where it was put (its close-up and check go there); ids not in the plan are ignored."""
    w, h = size
    for s in sites:
        mv = moves.get(s["id"]) if moves else None
        if mv is None:
            continue
        try:
            x, y = float(mv[0]), float(mv[1])
        except (TypeError, ValueError, IndexError) as exc:
            raise AutoRouteError(f"{s['name']}: the new place needs x and y.") from exc
        if not (0 <= x < w and 0 <= y < h):
            raise AutoRouteError(f"{s['name']}: the new place is outside the picture.")
        s.update(x=round(x, 2), y=round(y, 2), moved=True, visible=True, enabled=True, why_off="")
    return sites


def _blob_box(image: np.ndarray, pad: float = 0.08, with_raw: bool = False) -> Any:
    h, w = image.shape[:2]
    s = 480.0 / max(w, h)
    small = cv2.resize(image, (max(8, int(w * s)), max(8, int(h * s))), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), 2.0)
    lab = cv2.cvtColor(small if small.ndim == 3 else cv2.cvtColor(small, cv2.COLOR_GRAY2BGR), cv2.COLOR_BGR2LAB)
    lab = lab.astype(np.float32)
    k = max(3, int(0.04 * min(lab.shape[:2])))
    border = np.concatenate([lab[:k].reshape(-1, 3), lab[-k:].reshape(-1, 3), lab[:, :k].reshape(-1, 3),
                             lab[:, -k:].reshape(-1, 3)])
    ref = np.median(border, axis=0)
    spread = np.percentile(np.linalg.norm(border - ref, axis=1), 90)
    dist = np.linalg.norm(lab - ref, axis=2)
    fg = (dist > max(12.0, 2.0 * spread)).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _labels, stats, _ = cv2.connectedComponentsWithStats(fg)
    if n <= 1:
        return None
    i = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    x, y, bw, bh, area = (int(v) for v in stats[i])
    if area < 0.005 * fg.size or (area > 0.85 * fg.size and not with_raw):
        return None              # (part_region sees the very large object too: it is the furniture, not the part)
    px, py = pad * bw, pad * bh
    box = (int(max(0, (x - px) / s)), int(max(0, (y - py) / s)), int(min(w, (x + bw + px) / s)),
           int(min(h, (y + bh + py) / s)))
    if with_raw:
        return box, (x / s, y / s, (x + bw) / s, (y + bh) / s)
    return box


def families(lib: CadLibrary, parts: list[str] | None = None) -> list[list[CadModel]]:
    """Drawings grouped into mirror-twin pairs ([RH, LH] or a single drawing)."""
    models = []
    for pn in parts or lib.part_numbers():
        try:
            models.append(lib.get(pn))
        except CadModelError:
            continue
    out: list[list[CadModel]] = []
    used: set[str] = set()
    for i, a in enumerate(models):
        if a.part_number in used:
            continue
        fam = [a]
        used.add(a.part_number)
        for b in models[i + 1:]:
            if b.part_number in used or abs(a.extent_mm - b.extent_mm) > 0.02 * a.extent_mm:
                continue
            if mirror_axis(a, b) is not None:
                fam.append(b)
                used.add(b.part_number)
        out.append(fam)
    return out


def identify(image: np.ndarray, lib: CadLibrary, *, part_number: str | None = None, focal: float | None = None,
             region: list[list[float]] | None = None, texts: list[str] | None = None,
             mask: np.ndarray | None = None,
             progress: Callable[[float, str], None] | None = None, fast: bool = False,
             picked_by: str | None = None) -> dict[str, Any]:
    """Part number, hand, visible side and 3D pose of the part in 'image' (see the module text).

    Lane SPEED3: the view search's candidate fits and the two twins' renders run side by side in the CAD worker
    processes (identical results). fast=True also takes cad.register's / auto_cad's approximate fast paths
    (shade_fast) - measured, not used by default: on poorly segmented pictures the hand can change."""
    t0 = time.perf_counter()
    h, w = image.shape[:2]
    bgr = image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    focal = float(focal or 0.615 * w)
    timings: dict[str, float] = {}
    _say(progress, 0.05, "Finding the part in the picture")
    # lane CADFIX: without a drawn area, find the part first and never name a part from something else in the
    # picture (LIVE2: the whole overview gave the drawer cabinet behind the part -> "LH side A", 42 %)
    guess = not region and mask is None
    found_region = part_region(bgr) if guess else None
    if found_region is not None and found_region["box"] is not None and not found_region["ok"]:
        raise AutoRouteError(f"{ASK_AREA}: {found_region['why']}.")
    box = part_box(bgr, region)
    mask_info: dict[str, Any] | None = None
    if mask is not None:
        seg = mask
    elif region:
        # lane HAND: GrabCut seeded by the drawn polygon with a wide background ring (the old 8 % ring took the dark
        # cabinet behind the live RH panel's concave edge for part); an area far wider than the part is said plainly
        seg, mask_info = hand.part_mask(bgr, region)
        if mask_info["loose"]:
            raise AutoRouteError(f"{ASK_AREA} more closely: {mask_info['why']}.")
    else:
        seg = segment_part(bgr, box)
    area = float((seg > 0).sum()) / float(w * h)
    timings["segment"] = round((time.perf_counter() - t0) * 1000.0, 1)
    if area < 0.004 or area > 0.9:
        raise AutoRouteError("The part could not be told from the background in this picture. Draw the area round "
                             "the part and try again.")
    if part_number:
        fams = [f for f in families(lib) if any(m.part_number == part_number for m in f)]
        if not fams:
            raise AutoRouteError(f"There is no drawing {part_number} in the CAD library.")
        fam = fams[0]
        fam.sort(key=lambda m: m.part_number != part_number)
        ranked = [(1.0, fam)]
    else:
        fams = families(lib)
        if not fams:
            raise AutoRouteError("The CAD library is empty: add the part's drawing (Drawings > From CAD library).")
        ranked = []
        for i, fam in enumerate(fams):
            _say(progress, 0.1 + 0.25 * i / max(1, len(fams)), f"Comparing with {fam[0].part_number}")
            hy = hypotheses(fam[0], seg, focal, (w, h), keep=1)
            ranked.append((float(hy[0]["coarse_iou"]) if hy else 0.0, fam))
        ranked.sort(key=lambda r: -r[0])
    timings["rank"] = round((time.perf_counter() - t0) * 1000.0 - sum(timings.values()), 1)
    coarse, fam = ranked[0]
    # lane HAND: both sides of both hands are lined up (each twin on its own and turned over from the other), then
    # one decision shared with Inspect > Identify and Drawing compare (inspect/hand.py); a pick is always used
    reg_box = hand.mask_box(seg) if region else box
    try:
        cands = hand.hypotheses(bgr, seg, reg_box, fam, focal=focal, fast=fast,
                                progress=lambda f, t: _say(progress, 0.4 + 0.4 * f, t))
    except hand.HandError as exc:
        what = f"Drawing {part_number}" if part_number else f"Drawing {fam[0].part_number}"
        raise AutoRouteError(f"{what} does not line up with the part ({exc}). Draw the area round the part, or pick "
                             "the part by hand.") from exc
    timings["register"] = round((time.perf_counter() - t0) * 1000.0 - sum(timings.values()), 1)
    _say(progress, 0.85, "Deciding the side and the hand")
    try:
        decision = hand.decide(bgr, cands, texts=texts, pick=part_number, picked_by=picked_by, fast=fast)
    except hand.HandError as exc:
        raise AutoRouteError(str(exc)) from exc
    timings["side_hand"] = round((time.perf_counter() - t0) * 1000.0 - sum(timings.values()), 1)
    chosen = decision["chosen"]
    conf = max(0.0, min(1.0, (chosen["iou"] - 0.6) / 0.35)) * (1.0 if decision["confident"] else 0.55)
    whole = guess and not (found_region and found_region["ok"])      # no object found: the whole picture was used
    twin_missing = len({c["part_number"] for c in cands}) < len(fam)  # the other hand could not even be lined up
    if guess and not part_number and (not decision["confident"] or twin_missing
                                      or chosen["iou"] < (NO_AREA_MIN_IOU + (0.05 if whole else 0.0))):
        # found without an area and not sure: the outline may have been fitted to something that is not the part
        unsure = ", hand and side not sure" if (not decision["confident"] or twin_missing) else ""
        raise AutoRouteError(f"{ASK_AREA}: on the whole picture the drawing fits only loosely (overlap "
                             f"{chosen['iou']:.2f}{unsure}) - the part could not be told from what is round it.")
    outline = auto_cad.outline_of(auto_cad.shade(chosen["model"], chosen["pose"], (w, h), min(1.0, 640.0 / w),
                                                 fast=fast))
    evidence = [f"The drawing's outline covers the part (overlap {chosen['iou']:.2f}).", *decision["evidence"]]
    if len(ranked) > 1:
        evidence.append(f"Next best drawing: {ranked[1][1][0].part_number} (outline {ranked[1][0]:.2f} against "
                        f"{coarse:.2f}).")
    # one alternative per drawing: the chosen hypothesis, and for the twin the one whose outline is closest to it
    # (auto_build hands it to the locator as the twin's pose hint)
    alts = [chosen] + [max((c for c in cands if c["part_number"] == pn), key=lambda c: c["iou"])
                       for pn in dict.fromkeys(c["part_number"] for c in cands) if pn != chosen["part_number"]]
    timings["total"] = round((time.perf_counter() - t0) * 1000.0, 1)
    _say(progress, 1.0, "Identified")
    return {"part_number": chosen["part_number"], "hand": chosen["hand"] or "", "side": chosen["side"],
            "confident": bool(decision["confident"]), "confidence": round(conf, 3), "decided_by": decision["decided_by"],
            "iou": round(float(chosen["iou"]), 4), "edge_fit_px": round(float(chosen.get("edge_fit_px") or 0), 2),
            "pose": chosen["pose"].to_dict(), "focal_px": round(focal, 2), "image_size": [w, h],
            "outline": outline, "box": list(box), "evidence": evidence,
            "region_from": "drawn area" if region else ("found" if found_region and found_region["ok"] else "picture"),
            "alternatives": [{"part_number": c["part_number"], "hand": c["hand"], "iou": round(float(c["iou"]), 4),
                              "pose": c["pose"].to_dict(), "structure": round(float(c.get("structure", 0.0)), 4),
                              "side": c["side"]} for c in alts],
            "hypotheses": decision["scores"], "station": decision["station"], "picked": bool(decision["picked"]),
            "picked_by": decision.get("picked_by"), "mask": mask_info,
            "other_drawings": [{"part_number": f[0].part_number, "outline_match": round(s, 3)} for s, f in ranked[1:6]],
            "timings_ms": timings}

# ------------------------------------------------------------------------------------------------ sites
def plan_sites(ident: dict[str, Any], model: CadModel, *, label: dict[str, Any] | None = None,
               detail: str | float = "normal") -> list[dict[str, Any]]:
    """Inspection sites of the identified part in overview px (see the module text)."""
    w, h = ident["image_size"]
    pose = CameraPose.from_dict(ident["pose"])
    factor = DETAIL.get(detail, 1.0) if isinstance(detail, str) else float(detail)
    r = auto_cad.shade(model, pose, (w, h), min(1.0, 960.0 / w))
    pts = auto_cad.site_points(model)
    out: list[dict[str, Any]] = []
    if pts:
        xyz = np.array([p["point"] for p in pts.values()])
        uv = project(xyz, pose, (w, h))
        depth = auto_cad.depth_of(pose, xyz)
        vis = auto_cad.visible(r, uv, depth)
        n_clip = n_hole = 0
        for (sid, p), (x, y), z, seen in zip(pts.items(), uv, depth, vis, strict=True):
            kind = p["kind"]
            if kind == "clip":
                n_clip += 1
                name = f"Clip {sid.split('_')[-1] if sid.split('_')[-1].isdigit() else n_clip}"
            else:
                n_hole += 1
                name = f"Mounting hole {sid.split('_')[-1] if sid.split('_')[-1].isdigit() else n_hole}"
            inside = bool(np.isfinite(x) and 0 <= x < w and 0 <= y < h)
            out.append({"id": sid, "kind": kind, "name": name, "check": CHECK[kind], "x": round(float(x), 2),
                        "y": round(float(y), 2), "depth_mm": round(float(z), 1), "radius_mm": round(p["radius_mm"], 2),
                        "point_mm": [round(float(v), 3) for v in p["point"]],
                        "px_per_mm": round(float(pose.f / max(z, 1e-6)), 3),
                        "need_px_per_mm": round(NEED_PX_PER_MM[kind] * factor, 2),
                        "visible": bool(seen and inside), "enabled": bool(seen and inside),
                        "why_off": "" if (seen and inside) else ("outside the picture" if not inside
                                                                 else "hidden behind the part")})
    if label and label.get("x") is not None:
        x, y = float(label["x"]), float(label["y"])
        sx, sy = int(x * r.scale), int(y * r.scale)
        z = float(r.depth[min(max(sy, 0), r.depth.shape[0] - 1), min(max(sx, 0), r.depth.shape[1] - 1)])
        if z <= 0:
            z = float(np.median(r.depth[r.depth > 0])) if (r.depth > 0).any() else float(pose.tvec[2])
        ppm = pose.f / max(z, 1e-6)
        read, letter = label_need(label.get("size_px"), ppm, factor)
        # need_px_per_mm: what the label check needs at all (found, its code read) - a fixed camera keeps the label
        # check when it has this much; read_px_per_mm: what reading the PRINT needs - a PTZ camera zooms for it
        out.append({"id": "label", "kind": "label", "name": "Label", "check": CHECK["label"], "x": round(x, 2),
                    "y": round(y, 2), "depth_mm": round(z, 1), "radius_mm": float(label.get("radius_mm") or 35.0),
                    "point_mm": None, "px_per_mm": round(ppm, 3),
                    "need_px_per_mm": round(NEED_PX_PER_MM["label"] * factor, 2), "read_px_per_mm": round(read, 2),
                    "letter_mm": round(letter, 2), "visible": True, "enabled": True,
                    "why_off": "", "source": label.get("source") or "clicked"})
    return out


def overview_checks(ident: dict[str, Any], model: CadModel, surface_types: list[str]) -> list[dict[str, Any]]:
    """Checks that run on the overview picture itself (no camera move)."""
    rows = [{"id": "locator", "name": "Part located by its drawing", "tool": "locate.cad",
             "check": f"{ident['part_number']} {ident.get('hand') or ''} found, pose from the drawing"},
            {"id": "silhouette", "name": "Outline vs drawing", "tool": "inspect.silhouette",
             "check": "Short shot / flash against the drawing's outline"},
            {"id": "paint", "name": "Paint colour", "tool": "color.id", "check": "Colour of the part as taught"}]
    for t in surface_types:
        rows.append({"id": t.replace(".", "_"), "name": {"surface.scratch": "Scratches", "surface.spots": "Spots"}.get(
            t, t), "tool": t, "check": "On the visible face"})
    return rows


# ------------------------------------------------------------------------------------------------ route
def runtime_aim(home: dict[str, float], ppd_pan: float, ppd_tilt: float, x: float, y: float, w: int, h: int,
                model: Any | None = None, zoom: float | None = None) -> tuple[int, int]:
    """Pan / tilt exactly as runtime/aim.py aim_angles computes them (whole units): with the camera's calibrated PTZ
    model (the one the station loads at run time) the exact pinhole aim, else linear in overview px."""
    if model is not None and zoom is not None and not model_problem(model):
        pan, tilt = model_aim(model, home, (x, y), (h, w), zoom)
        return round(pan), round(tilt)
    dx, dy = float(x) - (w - 1) / 2.0, float(y) - (h - 1) / 2.0
    return round(float(home["pan"]) + dx / ppd_pan), round(float(home["tilt"]) + dy / ppd_tilt)


RETURN_WEIGHT = 0.5         # the share of the return home that counts when the shot order is chosen (see plan_route)


def _tour_cost(order: list[int], cost: np.ndarray, return_weight: float = 1.0) -> float:
    path = [0, *order, 0]
    legs = [float(cost[a, b]) for a, b in zip(path, path[1:], strict=False)]
    return float(sum(legs[:-1]) + return_weight * legs[-1])


def order_route(cost: np.ndarray) -> list[int]:
    """Visiting order of nodes 1..n from node 0 (home) and back: nearest neighbour, then 2-opt."""
    n = cost.shape[0] - 1
    if n <= 0:
        return []
    left = set(range(1, n + 1))
    order: list[int] = []
    cur = 0
    while left:
        nxt = min(left, key=lambda j: cost[cur, j])
        order.append(nxt)
        left.discard(nxt)
        cur = nxt
    best = _tour_cost(order, cost)
    improved = True
    while improved:
        improved = False
        for i in range(len(order) - 1):
            for k in range(i + 1, len(order)):
                cand = order[:i] + order[i:k + 1][::-1] + order[k + 1:]
                c = _tour_cost(cand, cost)
                if c < best - 1e-6:
                    order, best, improved = cand, c, True
    return order


def plan_route(sites: list[dict[str, Any]], *, model: Any | None, home: dict[str, Any] | None,
               image_size: tuple[int, int], focus: str = "auto", merge: bool = True) -> dict[str, Any]:
    """Shots, their order and the time estimate. model = the camera's PtzModel (None: fixed camera)."""
    w, h = int(image_size[0]), int(image_size[1])
    on = [s for s in sites if s.get("enabled")]
    if not on:
        raise AutoRouteError("No site is switched on: switch at least one site on.")
    if model is None or home is None:
        rows = []
        for s in on:
            ok = s["px_per_mm"] >= s["need_px_per_mm"]
            k = s["need_px_per_mm"] / max(s["px_per_mm"], 1e-9)
            rows.append({**s, "detail_ok": ok, "gets_px_per_mm": s["px_per_mm"],
                         "advice": "" if ok else (f"needs {k:.1f}x more detail: a lens with {k:.1f}x the focal length "
                                                  f"or the camera {1 / k * 100:.0f} % of today's distance from the part")})
        return {"camera": "fixed", "shots": [], "order": [], "sites": rows, "estimate_s": 0.0,
                "note": "Fixed camera: every check runs on the overview picture."}
    m = model.scaled_to(w, h) if (model.width, model.height) != (w, h) else model
    zlo, zhi = m.zrange()
    hz = float(home.get("zoom") or zlo)
    ppd_over = m.ppd(hz)
    ppd_pan = ppd_over / (m.pan_deg_per_unit or 1.0)
    ppd_tilt = -ppd_over / (m.tilt_deg_per_unit or 1.0)        # +tilt looks up: the picture content moves down
    over_view = m.view(float(home["pan"]), float(home["tilt"]), hz)
    native = model                                              # close-ups are taken at the camera's own size
    # angles of every site, and the zoom each one needs (focal length = px/mm x depth)
    for s in on:
        az, el = over_view.to_angles(s["x"], s["y"])
        s["_ae"] = (float(az), float(el))
        need_f = max(s["need_px_per_mm"], s.get("read_px_per_mm") or 0.0) * s["depth_mm"]
        z = native.zoom_for_ppd(need_f * RAD)
        s["_zoom"] = float(min(max(z, zlo), zhi))
    groups: list[list[dict[str, Any]]] = []
    for s in sorted(on, key=lambda d: -d["_zoom"]):
        placed = False
        if merge:
            for g in groups:
                if g[0]["kind"] == "label" or s["kind"] == "label":
                    continue
                if _fits(native, [*g, s], max(x["_zoom"] for x in [*g, s])):
                    g.append(s)
                    placed = True
                    break
        if not placed:
            groups.append([s])
    # lane LABEL (2026-11-28): whole close-ups that do not fit together at their own zoom share a zoomed-out one when
    # every site keeps MERGE_DETAIL of its detail (_merge_zoom) - one close-up fewer (live: 1.0-1.4 s each)
    gzoom: list[float | None] = [None] * len(groups)
    while merge:
        best_pair: tuple[float, int, int] | None = None
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                if "label" in {groups[i][0]["kind"], groups[j][0]["kind"]}:
                    continue
                both = groups[i] + groups[j]
                z = _merge_zoom(native, both, max(x["_zoom"] for x in both), zlo, zhi)
                if z is not None and (best_pair is None or z > best_pair[0]):
                    best_pair = (z, i, j)
        if best_pair is None:
            break
        z, i, j = best_pair
        groups[i] = groups[i] + groups[j]
        gzoom[i] = z
        del groups[j], gzoom[j]
    shots = []
    for i, g in enumerate(groups):
        zoom = gzoom[i] if gzoom[i] is not None else max(x["_zoom"] for x in g)
        merged = gzoom[i] is not None
        cx = float(np.mean([x["x"] for x in g]))
        cy = float(np.mean([x["y"] for x in g]))
        note = ""
        for _ in range(40):
            pan, tilt = runtime_aim(home, ppd_pan, ppd_tilt, cx, cy, w, h, model=native, zoom=zoom)
            v = native.view(pan, tilt, zoom)
            ok = True
            pos = []
            for x in g:
                px, py, front = v.to_pixels(*x["_ae"])
                pos.append((float(px), float(py)))
                fx, fy = abs(px - v.cx) / (v.width / 2.0), abs(py - v.cy) / (v.height / 2.0)
                ok &= bool(front) and fx <= 0.85 and fy <= 0.85
            if ok or zoom <= zlo:
                break
            zoom = max(zlo, zoom - 0.06 * (zhi - zlo))
            note = "zoomed out so the run-time aim keeps the site in the picture"
        zoom = float(round(zoom))
        gets = [native.f(zoom) / x["depth_mm"] for x in g]
        read_need = max((x.get("read_px_per_mm") or 0.0) for x in g)
        if g[0]["kind"] == "label" and read_need and min(gets) < 0.95 * read_need:
            note = (note + "; " if note else "") + (
                f"the lens reaches {min(gets):.1f} px/mm, reading the print needs {read_need:.1f}: the label's "
                "code is checked, its print only if readable")
        exact = native.units(*_mean_ae(g), zoom)
        shots.append({"id": f"shot_{i + 1:02d}", "sites": [x["id"] for x in g], "names": [x["name"] for x in g],
                      "kind": g[0]["kind"] if len({x["kind"] for x in g}) == 1 else "mixed",
                      "x": round(cx, 2), "y": round(cy, 2), "pan": int(pan), "tilt": int(tilt), "zoom": int(zoom),
                      "pan_exact": round(float(exact[0]), 3), "tilt_exact": round(float(exact[1]), 3),
                      "site_px": {x["id"]: [round(p[0], 1), round(p[1], 1)] for x, p in zip(g, pos, strict=True)},
                      "px_per_mm": round(float(min(gets)), 3), "hfov_deg": round(native.hfov(zoom), 2),
                      "need_px_per_mm": max(x["need_px_per_mm"] for x in g),
                      "read_px_per_mm": max((x.get("read_px_per_mm") or 0.0) for x in g) or None,
                      "detail_ok": bool(all(gt >= MERGE_DETAIL * x["need_px_per_mm"] for gt, x in zip(gets, g, strict=True))
                                        if merged else min(gets) >= 0.95 * max(x["need_px_per_mm"] for x in g)),
                      "merged": merged,
                      "aim_note": note})
    for s in on:
        s.pop("_ae", None)
        s.pop("_zoom", None)
    # order: cost = the camera's settle model between poses (degrees + zoom units)
    nodes = [{"pan": float(home["pan"]), "tilt": float(home["tilt"]), "zoom": hz}] + shots
    n = len(nodes)
    cost = np.zeros((n, n))
    for a in range(n):
        for b in range(n):
            if a != b:
                d_deg = math.hypot((nodes[a]["pan"] - nodes[b]["pan"]) * m.pan_deg_per_unit,
                                   (nodes[a]["tilt"] - nodes[b]["tilt"]) * m.tilt_deg_per_unit)
                cost[a, b] = m.settle_estimate_ms(d_deg, abs(nodes[a]["zoom"] - nodes[b]["zoom"]))
    order = order_route(cost)
    order_rule = "shortest moves"
    # lane LABEL (2026-11-28): the camera goes home after the last close-up while the pictures are judged (and the next
    # part is put in), so that leg costs the cycle only part of its time: the tour is chosen with the return leg weighted
    # RETURN_WEIGHT. Live HD Camera: a label close-up last made the next trigger wait 1.8 s (cycle 9292 vs 8812 with it in
    # the middle); with one clips+holes close-up, holes-first then label was 5.5 s of aim + 1.7 s home wait against 7.9 s
    # of aim the other way round.
    if 2 <= len(order) <= 6:
        best_o, best_c = order, _tour_cost(order, cost, RETURN_WEIGHT)
        for perm in itertools.permutations(order):
            c = _tour_cost(list(perm), cost, RETURN_WEIGHT)
            if c < best_c - 1e-6:
                best_o, best_c = list(perm), c
        if best_o != order:
            order, order_rule = best_o, "shortest moves (the return home overlaps the judging)"
    naive = _tour_cost(list(range(1, n)), cost)
    path = [0, *order, 0]
    per_focus = FOCUS_MS.get(focus, FOCUS_MS["auto"])
    legs = []
    for a, b in zip(path, path[1:], strict=False):
        legs.append({"from": "home" if a == 0 else shots[a - 1]["id"], "to": "home" if b == 0 else shots[b - 1]["id"],
                     "move_ms": round(float(cost[a, b]), 1)})
    moves = float(sum(lg["move_ms"] for lg in legs))
    work = len(shots) * (per_focus + GRAB_MS)
    ordered = [shots[i - 1] for i in order]
    for k, s in enumerate(ordered):
        s["order"] = k + 1
    return {"camera": "ptz", "home": {"pan": float(home["pan"]), "tilt": float(home["tilt"]), "zoom": hz},
            "shots": ordered, "order": [s["id"] for s in ordered], "legs": legs, "sites": on,
            "estimate_s": round((moves + work) / 1000.0, 2), "moves_s": round(moves / 1000.0, 2),
            "focus_s": round(work / 1000.0, 2), "naive_order_s": round((naive + work) / 1000.0, 2),
            "order_rule": order_rule,
            "overview_px_per_deg": [round(ppd_pan, 4), round(ppd_tilt, 4)], "focus": focus,
            "aim": "linear" if model_problem(native) else "model",
            "model": {"calibrated": bool(getattr(m, "calibrated", None)), "source": getattr(m, "source", "")}}


def _mean_ae(g: list[dict[str, Any]]) -> tuple[float, float]:
    return float(np.mean([x["_ae"][0] for x in g])), float(np.mean([x["_ae"][1] for x in g]))


# sites share a zoomed-out close-up when each keeps at least this share of its detail. lane LABEL (2026-11-28): live arch
# panel, clips (4 px/mm planned) and 5 mounting holes in ONE close-up at 2.18 px/mm (clips 55 %, holes 73 %): offline on
# 5 live rounds good 5/5 OK, clip missing / covered / half missing 30/30 NG (defect area 1216-2528 px against a limit of
# ~187, good 0), hole blocked 25/25 NG; one close-up fewer saves ~1.5 s of aim.
MERGE_DETAIL = 0.55


def _merge_zoom(model: Any, group: list[dict[str, Any]], zmax: float, zlo: float, zhi: float) -> float | None:
    """lane LABEL (2026-11-28): the zoom at which a group that does not fit at its own zoom still fits, when every site
    keeps MERGE_DETAIL of the detail it needs - one close-up fewer. Live HD Camera: a close-up costs 1.0-1.4 s (move,
    settle, lens, grab); clips (4 px/mm) and mounting holes (3 px/mm) of the arch panel share one at ~2.9 px/mm."""
    z = float(zmax)
    step = 0.02 * (zhi - zlo)
    while z > zlo:
        z = max(zlo, z - step)
        if _fits(model, group, z):
            ok = all(model.f(z) / max(x["depth_mm"], 1e-6) >= MERGE_DETAIL * x["need_px_per_mm"] for x in group)
            return float(z) if ok else None
    return None


def _fits(model: Any, group: list[dict[str, Any]], zoom: float) -> bool:
    az = [x["_ae"][0] for x in group]
    el = [x["_ae"][1] for x in group]
    return (max(az) - min(az)) <= FIT_FRACTION * model.hfov(zoom) and (max(el) - min(el)) <= FIT_FRACTION * model.vfov(zoom)


def find_label(image: np.ndarray, ident: dict[str, Any], model: CadModel | None = None) -> dict[str, Any] | None:
    """A paper label on the part when no part map found one: the largest bright, low-colour, rectangular blob inside
    the drawing's silhouette (a label is far brighter than the moulding round it), 15-150 mm long."""
    h, w = image.shape[:2]
    if model is None:
        return None
    pose = CameraPose.from_dict(ident["pose"])
    r = auto_cad.shade(model, pose, (w, h), 1.0)
    inside = cv2.erode(r.mask, np.ones((5, 5), np.uint8)) > 0
    if not inside.any():
        return None
    ppm = float(pose.f / max(float(np.median(r.depth[r.depth > 0])), 1e-6))
    bgr = image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    v, s = hsv[..., 2].astype(np.float32), hsv[..., 1].astype(np.float32)
    part_v = float(np.median(v[inside]))
    thr = max(150.0, part_v + 0.5 * (255.0 - part_v))
    cand = ((v >= thr) & (s <= 60) & inside).astype(np.uint8)
    cand = cv2.morphologyEx(cand, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, _, stats, cents = cv2.connectedComponentsWithStats(cand)
    best = None
    for i in range(1, n):
        x, y, bw, bh, area = (int(q) for q in stats[i])
        length_mm = max(bw, bh) / ppm
        if area < 30 or not 15.0 <= length_mm <= 150.0:
            continue
        fill = area / float(bw * bh)
        if fill < 0.55:
            continue
        if best is None or area > best[0]:
            best = (area, float(cents[i][0]), float(cents[i][1]), bw, bh)
    if best is None:
        return None
    return {"x": round(best[1], 1), "y": round(best[2], 1), "source": "bright label on the part",
            "size_px": [best[3], best[4]], "radius_mm": round(0.5 * max(best[3], best[4]) / ppm, 1)}


LABEL_GUESS_MM = (70.0, 35.0)       # a plausible part label when the click cannot be grown into one


def _part_scale(ident: dict[str, Any], model: CadModel | None, x: float, y: float,
                size: tuple[int, int]) -> tuple[float, np.ndarray | None]:
    """px per mm at overview px (x, y) and the drawing's silhouette (None without a drawing)."""
    pose = CameraPose.from_dict(ident["pose"])
    if model is None:
        return float(pose.f / max(float(pose.tvec[2]), 1e-6)), None
    r = auto_cad.shade(model, pose, size, 1.0)
    on = r.depth[r.depth > 0]
    xi, yi = int(min(max(x, 0), size[0] - 1)), int(min(max(y, 0), size[1] - 1))
    z = float(r.depth[yi, xi]) if r.depth[yi, xi] > 0 else (float(np.median(on)) if on.size else float(pose.tvec[2]))
    return float(pose.f / max(z, 1e-6)), r.mask


def label_at(image: np.ndarray, x: float, y: float, ident: dict[str, Any],
             model: CadModel | None = None) -> dict[str, Any]:
    """The label the user clicked (wizard step 3, when no label was found automatically).

    The click is grown into the label's rectangle: the bright, low-colour blob round the click (a paper label is far
    brighter and greyer than the moulding round it), 8-200 mm long and at least 45 % rectangular. When the click is not
    on such a blob (a dark label, glare, a click beside it) a box of a plausible label size (70 x 35 mm at the part's
    scale) is centred on the click. Same shape as find_label / label_from_partmap, source "clicked"; 'found' says
    whether the blob was found."""
    h, w = image.shape[:2]
    x, y = float(min(max(x, 0.0), w - 1.0)), float(min(max(y, 0.0), h - 1.0))
    ppm, sil = _part_scale(ident, model, x, y, (w, h))
    ppm = max(ppm, 1e-3)
    out = {"x": round(x, 1), "y": round(y, 1), "source": "clicked", "clicked": [round(x, 1), round(y, 1)],
           "size_px": [round(LABEL_GUESS_MM[0] * ppm), round(LABEL_GUESS_MM[1] * ppm)],
           "radius_mm": round(0.5 * LABEL_GUESS_MM[0], 1), "found": False}
    half = int(max(16, 120.0 * ppm))                      # look within 120 mm of the click
    x0, y0, x1, y1 = max(0, int(x) - half), max(0, int(y) - half), min(w, int(x) + half + 1), min(h, int(y) + half + 1)
    bgr = image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    hsv = cv2.cvtColor(np.ascontiguousarray(bgr[y0:y1, x0:x1]), cv2.COLOR_BGR2HSV)
    v, s = hsv[..., 2].astype(np.float32), hsv[..., 1].astype(np.float32)
    cx, cy = int(x) - x0, int(y) - y0
    k = max(2, round(1.5 * ppm))
    v0 = float(np.median(v[max(0, cy - k):cy + k + 1, max(0, cx - k):cx + k + 1]))
    if sil is not None and (sil[y0:y1, x0:x1] > 0).any():
        around = float(np.median(v[sil[y0:y1, x0:x1] > 0]))
    else:
        around = float(np.percentile(v, 30))
    if v0 < around + 25.0:                                # the click is not on something brighter than the part
        return out
    thr = 0.5 * (v0 + around)
    cand = ((v >= thr) & (s <= 70)).astype(np.uint8)
    cand = cv2.morphologyEx(cand, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    _n, lab, stats, cents = cv2.connectedComponentsWithStats(cand)
    near = lab[max(0, cy - k):cy + k + 1, max(0, cx - k):cx + k + 1]
    ids = [int(i) for i in np.unique(near) if i > 0]
    if not ids:
        return out
    i = max(ids, key=lambda j: int(stats[j, cv2.CC_STAT_AREA]))
    bx, by, bw, bh, area = (int(q) for q in stats[i])
    length_mm = max(bw, bh) / ppm
    if not 8.0 <= length_mm <= 200.0 or area / float(max(1, bw * bh)) < 0.45:
        return out
    if bx == 0 or by == 0 or bx + bw >= x1 - x0 or by + bh >= y1 - y0:
        return out                                        # runs out of the search window: background, not a label
    out.update(x=round(float(cents[i][0]) + x0, 1), y=round(float(cents[i][1]) + y0, 1), size_px=[bw, bh],
               radius_mm=round(0.5 * length_mm, 1), found=True, box=[bx + x0, by + y0, bx + x0 + bw, by + y0 + bh])
    return out


def _inside(outline: np.ndarray | None, x: float, y: float) -> bool:
    return outline is None or cv2.pointPolygonTest(outline, (float(x), float(y)), False) >= 0


def label_from_partmap(pm: dict[str, Any] | None, outline: list[list[float]] | None = None) -> dict[str, Any] | None:
    """The most likely part label of a part map as a site seed.

    With the identified part's outline (overview px) only labels and codes ON the part count: the part map runs on the
    box round the part, and a bright strip beside the part (the edge of the filter the part stands on, live station
    2026-11-25) is the largest "label" in that box. A label that carries a code beats a bare one, then the largest
    confident label, else a code."""
    if not isinstance(pm, dict):
        return None
    poly = np.asarray(outline, np.float32).reshape(-1, 1, 2) if outline is not None and len(outline) >= 3 else None
    feats = [f for f in pm.get("features") or [] if f.get("type") in ("label", "code") and f.get("center")
             and _inside(poly, *f["center"][:2])]
    if not feats:
        return None
    codes = [f["center"] for f in feats if f.get("type") == "code"]

    def has_code(f: dict[str, Any]) -> bool:
        if f.get("type") != "label" or not f.get("size_px"):
            return False
        (cx, cy), (w, h) = f["center"][:2], f["size_px"][:2]
        return any(abs(x - cx) <= 0.5 * w + 2 and abs(y - cy) <= 0.5 * h + 2 for x, y in (c[:2] for c in codes))

    f = max(feats, key=lambda f: (f.get("type") == "label", has_code(f), f.get("confidence", 0),
                                  f["size_px"][0] * f["size_px"][1]))
    return {"x": f["center"][0], "y": f["center"][1], "source": f"part map {f['id']}",
            "content": f.get("content"), "size_px": f.get("size_px") if f.get("type") == "label" else None}
