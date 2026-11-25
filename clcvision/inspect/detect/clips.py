"""Clips, clip towers and fasteners on the part map (lane MAP2, 2026-11-25): robust on real, cluttered pictures.

What counts as a clip: a compact bright structure ON the part (inside its outline, or inside the drawn area when
no outline was found) that comes in a set - clips, clip towers, retainers and studs are repeated features of one
size and look. Real pictures (PTZ close-ups of a black fascia on carpet) showed what must NOT count:
  * specular highlights - small, partly saturated, ragged spots on glossy edges;
  * texture (carpet, wood grain) - high fine detail inside the blob compared with its contrast;
  * small repeated details (teeth, ribs) - far weaker than the main set (a set's strength is
    contrast x sqrt(area) x solidity; sets under REL_GROUP of the strongest set are dropped);
  * duplicates - non-maximum suppression keeps the strongest of overlapping candidates.

Candidate map: brightness above the part's own surface, measured with a LARGE opening (a quarter of the part's short
side), so a 200 px clip tower on a zoomed picture is one blob, not a ring of edges (the old small top-hat cut big
towers into pieces and missed them).

Grouping: two candidates are look-alikes when their sizes (0.5-2x) and brightness (0.77-1.3x) agree and either their
24 x 24 copies correlate (also turned 180 degrees) or their descriptors (solidity, rectangularity, aspect, texture)
are close - a tower cut by the picture edge still pairs with its whole twin.

Drawing clip sites (CAD): options["clip_sites"] = [{"id", "center": [x, y] image px, "radius": px, "visible":
bool}] - the expected clip positions projected from the registered drawing (identify does this). A candidate at a
site is a clip (subtype "site", details.site) even without a twin; clips away from every site become "possible" (not
on the drawing); site_report() says found / missing / hidden per site.
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

from .base import Scene, contour_polygon, feature, noise_sigma, odd

PATCH = 24
MAX_CANDIDATES = 40
REL_GROUP = 0.28          # a set weaker than this share of the strongest set is detail, not clips
REL_SINGLE = 0.45         # a lone structure must be this strong (share of the strongest candidate) to be "possible"
MAX_POSSIBLE = 2


def _surface_tophat(gray: np.ndarray, k: int) -> np.ndarray:
    """Brightness above the local surface (opening with an ellipse of size k), computed at half size for big k."""
    if k >= 31 and min(gray.shape) >= 64:
        small = cv2.resize(gray, (gray.shape[1] // 2, gray.shape[0] // 2), interpolation=cv2.INTER_AREA)
        se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (odd(k / 2), odd(k / 2)))
        base = cv2.morphologyEx(small, cv2.MORPH_OPEN, se)
        base = cv2.resize(base, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR)
    else:
        se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        base = cv2.morphologyEx(gray, cv2.MORPH_OPEN, se)
    return cv2.subtract(gray, base)


def _patch(gray: np.ndarray, bbox: tuple[int, int, int, int]) -> np.ndarray:
    x, y, w, h = bbox
    pad = round(0.2 * max(w, h)) + 1
    H, W = gray.shape
    p = gray[max(0, y - pad):min(H, y + h + pad), max(0, x - pad):min(W, x + w + pad)].astype(np.float32)
    p = cv2.resize(p, (PATCH, PATCH), interpolation=cv2.INTER_AREA)
    p -= p.mean()
    n = float(np.linalg.norm(p))
    return p / n if n > 1e-6 else p


def candidates(scene: Scene) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Bright compact structures on the part (work px), each with its shape, strength and appearance."""
    part = scene.part_or_region()
    ys, xs = np.nonzero(part)
    if xs.size < 100:
        return [], {}
    short = float(min(np.ptp(xs) + 1, np.ptp(ys) + 1))
    part_area = float(xs.size)
    gray = scene.work_gray
    s = scene.sensitivity
    k = odd(np.clip(0.25 * short, 15, 181))
    th = _surface_tophat(gray, k)
    inner = cv2.erode(part, np.ones((3, 3), np.uint8)) & scene.work_mask
    noise = noise_sigma(gray, inner)
    thr = max(26.0 - 12.0 * s, (7.0 - 4.0 * s) * noise)
    if scene.part_mask is not None and inner.any():   # a mottled part surface (a PTZ mosaic at full detail) lifts
        # the bar above its own texture (only on a real outline: a drawn area full of carpet would lift it too far)
        thr = max(thr, (2.0 - 0.8 * s) * float(np.percentile(th[inner > 0], 90)))
    excl = _codes_mask(scene)
    cand = ((th >= thr) & (inner > 0) & (excl == 0)).astype(np.uint8) * 255
    cand = cv2.morphologyEx(cand, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    cand = cv2.morphologyEx(cand, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    a_min = max(16.0, (0.03 * short) ** 2)
    a_max = 0.06 * part_area
    lap = np.abs(cv2.Laplacian(cv2.GaussianBlur(gray, (3, 3), 0), cv2.CV_32F))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(cand, connectivity=8)
    out: list[dict[str, Any]] = []
    for i in range(1, n):
        area = float(stats[i, cv2.CC_STAT_AREA])
        if not a_min <= area <= a_max:
            continue
        x, y, w, h = (int(v) for v in stats[i, :4])
        sub = (labels[y:y + h, x:x + w] == i).astype(np.uint8)
        contours, _ = cv2.findContours(sub, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        cont = max(contours, key=cv2.contourArea) + np.array([[[x, y]]])
        hull = float(cv2.contourArea(cv2.convexHull(cont)))
        solidity = area / max(1.0, hull)
        (cx, cy), (rw, rh), _ang = cv2.minAreaRect(cont)
        long_, short_ = max(rw, rh), max(1.0, min(rw, rh))
        peri = float(cv2.arcLength(cont, True))
        circ = 4 * math.pi * area / max(1e-6, peri * peri)
        vals = gray[y:y + h, x:x + w][sub > 0].astype(np.float32)
        tvals = th[y:y + h, x:x + w][sub > 0].astype(np.float32)
        contrast = float(np.median(tvals))
        core = cv2.erode(sub, np.ones((3, 3), np.uint8))
        lv = lap[y:y + h, x:x + w][core > 0] if core.any() else lap[y:y + h, x:x + w][sub > 0]
        texture = float(np.mean(lv)) / max(4.0, contrast)
        saturated = float(np.mean(vals >= 240.0))
        c = {"cont": cont, "bbox": (x, y, w, h), "area": area, "solidity": solidity, "circ": circ,
             "aspect": long_ / short_, "fill": area / max(1.0, rw * rh), "contrast": contrast,
             "mean": float(np.mean(vals)), "texture": texture, "saturated": saturated,
             "center": (float(cx), float(cy)), "size": (long_, short_)}
        c["reject"] = _reject(c, a_min)
        if not c["reject"] and scene.through is not None and \
                np.mean(scene.through[y:y + h, x:x + w][sub > 0] > 0) > 0.5:
            c["reject"] = "opening"                       # background seen through a hole in the part
        c["score"] = contrast * math.sqrt(area) * min(1.0, solidity / 0.85)
        out.append(c)
    out.sort(key=lambda c: -c["score"])
    out = _nms([c for c in out if not c["reject"]])[:MAX_CANDIDATES] + [c for c in out if c["reject"]][:40]
    for c in out:
        c["patch"] = _patch(gray, c["bbox"])
    return out, {"threshold": thr, "noise": noise, "short": short, "k": float(k), "a_min": a_min}


def _reject(c: dict[str, Any], a_min: float) -> str:
    """Why a candidate is not a clip (empty: it may be)."""
    if c["solidity"] < 0.7 or c["fill"] < 0.4:
        return "ragged"                                   # a highlight along an edge, a crease, a cable
    if c["aspect"] > 3.0:
        return "line"                                     # a lit edge or rib
    if c["saturated"] > 0.3 and (c["area"] < 6.0 * a_min or c["solidity"] < 0.8):
        return "highlight"                                # specular glint on a glossy surface
    if c["texture"] > 0.9:
        return "texture"                                  # carpet, wood grain, fabric
    return ""


def _nms(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for c in cands:
        cx, cy = c["center"]
        if any(_in_box(cx, cy, k["bbox"], 0.15) or _in_box(k["center"][0], k["center"][1], c["bbox"], 0.0)
               for k in kept):
            continue
        kept.append(c)
    return kept


def _in_box(x: float, y: float, bbox: tuple[int, int, int, int], grow: float) -> bool:
    bx, by, bw, bh = bbox
    gx, gy = grow * bw, grow * bh
    return bx - gx <= x <= bx + bw + gx and by - gy <= y <= by + bh + gy


def _codes_mask(scene: Scene) -> np.ndarray:
    """Decoded codes and labels (grown): not clips. Unread code-like spots are NOT excluded - a silver retainer's
    texture looks like an unread code."""
    m = np.zeros(scene.work_gray.shape[:2], np.uint8)
    for feat in list(scene.codes) + list(scene.labels):
        if feat["type"] == "code" and not feat.get("content"):
            continue
        poly = np.asarray(feat["polygon"], np.float64)
        if poly.shape[0] < 3:
            continue
        if feat["type"] == "label" and not _paper(scene, feat):
            continue                                      # a grey 'label' may be a clip tower's lit face
        c = poly.mean(axis=0)
        poly = c + (poly - c) * 1.3
        cv2.fillPoly(m, [np.round(scene.to_work(poly)).astype(np.int32)], 255)
    return m


def _paper(scene: Scene, label: dict[str, Any]) -> bool:
    """A real label: it holds a code, or it is bright paper (median grey >= 150)."""
    if (label.get("details") or {}).get("codes"):
        return True
    x, y = np.round(scene.to_work([label["center"]])[0]).astype(int)
    H, W = scene.work_gray.shape
    r = max(2, int(0.15 * min(label["size_px"]) * scene.f))
    patch = scene.work_gray[max(0, y - r):min(H, y + r + 1), max(0, x - r):min(W, x + r + 1)]
    return bool(patch.size and float(np.median(patch)) >= 150.0)


def _alike(a: dict[str, Any], b: dict[str, Any], need: float) -> float:
    """Similarity 0..1 of two candidates (0 = not look-alikes)."""
    size = math.sqrt(a["area"] / b["area"])
    if not 0.5 <= size <= 2.0:
        return 0.0
    bright = (a["mean"] + 1.0) / (b["mean"] + 1.0)
    if not 1 / 1.3 <= bright <= 1.3:
        return 0.0
    p, q = a["patch"], b["patch"]
    ncc = max(float((p * q).sum()), float((p * q[::-1, ::-1]).sum()))
    desc = (abs(a["solidity"] - b["solidity"]) / 0.15 + abs(a["fill"] - b["fill"]) / 0.2
            + abs(math.log(a["aspect"] / b["aspect"])) / 0.5 + abs(a["texture"] - b["texture"]) / 0.3
            + abs(math.log(size)) / 0.5)
    dsim = math.exp(-desc / 3.0)
    sim = max(ncc, dsim)
    return sim if sim >= need else 0.0


def detect_clips(scene: Scene) -> list[dict[str, Any]]:
    cands, _info = candidates(scene)
    good = [c for c in cands if not c["reject"]]
    sites = [s for s in (scene.options.get("clip_sites") or []) if isinstance(s, dict) and s.get("center")]
    n = len(good)
    parent = list(range(n))
    sims = np.zeros((n, n), np.float32)

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    need = 0.62 - 0.15 * scene.sensitivity
    for i in range(n):
        for j in range(i + 1, n):
            s = _alike(good[i], good[j], need)
            sims[i, j] = sims[j, i] = s
            if s > 0:
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    sets = [g for g in groups.values() if len(g) >= 2]
    strength = {id(g): float(np.median([good[i]["score"] for i in g])) for g in sets}
    best_set = max(strength.values(), default=0.0)
    best_any = max((c["score"] for c in good), default=0.0)
    site_of = _match_sites(scene, good, sites)
    out: list[dict[str, Any]] = []
    gnum = 0
    taken: set[int] = set()
    for g in sorted(sets, key=lambda g: -strength[id(g)]):
        on_site = any(i in site_of for i in g)
        if (strength[id(g)] < REL_GROUP * best_set or len(g) > 12) and not on_site:
            continue                                      # weak detail, or a dense pattern (ribs, knurl)
        gnum += 1
        for i in g:
            taken.add(i)
            sim = float(max((sims[i, j] for j in g if j != i), default=0.0))
            out.append(_feature(scene, good[i], "repeated", 0.5 + 0.45 * min(1.0, sim),
                                {"group": f"G{gnum}", "group_size": len(g), "similarity": round(sim, 3)},
                                site_of.get(i)))
    possible = 0
    for i, c in enumerate(good):
        if i in taken:
            continue
        if i in site_of:
            out.append(_feature(scene, c, "site", 0.75, {"group": None, "group_size": 1,
                                                         "note": "At a clip site of the drawing."}, site_of[i]))
            continue
        if possible >= MAX_POSSIBLE or c["score"] < REL_SINGLE * best_any or c["solidity"] < 0.75:
            continue
        possible += 1
        out.append(_feature(scene, c, "possible", 0.35, {
            "group": None, "group_size": 1,
            "note": "A bright structure without a look-alike: a single clip, stud or pad?"}, None))
    if sites and any(s.get("visible", True) for s in sites):
        for f in out:                                     # the drawing says where clips are: others are not clips
            if f["type"] == "clip" and f["subtype"] == "repeated" and not f["details"].get("site"):
                f["subtype"] = "possible"
                f["confidence"] = min(f["confidence"], 0.35)
                f["details"]["note"] = "Looks like a clip but is not at a clip site of the drawing."
    return out


def _match_sites(scene: Scene, good: list[dict[str, Any]], sites: list[dict[str, Any]]) -> dict[int, str]:
    """Candidate index -> site id: the nearest candidate within each site's radius."""
    found: dict[int, str] = {}
    for s in sites:
        if not s.get("visible", True):
            continue
        cx, cy = scene.to_work([s["center"]])[0]
        r = float(s.get("radius") or 40.0) * scene.f
        best, bd = None, None
        for i, c in enumerate(good):
            if i in found:
                continue
            d = math.hypot(c["center"][0] - cx, c["center"][1] - cy)
            if d <= r + 0.5 * max(c["size"]) and (bd is None or d < bd):
                best, bd = i, d
        if best is not None:
            found[best] = str(s.get("id"))
    return found


def _feature(scene: Scene, c: dict[str, Any], subtype: str, conf: float, details: dict[str, Any],
             site: str | None) -> dict[str, Any]:
    poly = scene.to_image(contour_polygon(c["cont"], max_points=40, eps_frac=0.01))
    d = dict(details)
    d.update({"contrast": round(c["contrast"], 1), "circularity": round(c["circ"], 3),
              "solidity": round(c["solidity"], 3), "texture": round(c["texture"], 3),
              "brightness": round(c["mean"], 1)})
    if site:
        d["site"] = site
        conf = max(conf, 0.8)
        subtype = "site"                                  # at a drawing clip site (its look-alike group stays in details)
    if c["circ"] >= 0.82 and c["aspect"] <= 1.25 and not site:
        dia = 2.0 * math.sqrt(c["area"] / math.pi) / scene.f
        d["diameter_px"] = round(dia, 2)
        return feature(scene, "fastener", poly, subtype="round head", confidence=conf, size=(dia, dia), angle=0.0,
                       details=d)
    return feature(scene, "clip", poly, subtype=subtype, confidence=conf, details=d)


def site_report(features: list[dict[str, Any]], sites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Found / missing / hidden / not in view per drawing clip site (sites as in options["clip_sites"])."""
    out = []
    for s in sites:
        hit = next((f for f in features if f["type"] in ("clip", "fastener")
                    and f.get("details", {}).get("site") == s.get("id")), None)
        if hit is not None:
            status = "found"
        elif not s.get("in_view", True):
            status = "not in view"
        elif not s.get("visible", True):
            status = "hidden"
        else:
            status = "missing"
        out.append({"id": s.get("id"), "center": s.get("center"), "status": status,
                    "feature": hit.get("id") if hit is not None else None})
    return out
