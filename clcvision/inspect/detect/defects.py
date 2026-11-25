"""Surface defects (scratches, spots, dents, stains) through lane DEFECT's clcvision.inspect.defects.find_defects,
inside the part's outline without its labels and codes. Import-guarded: a build without that module reports the
surface check as not available instead of failing the map."""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from .base import Scene, feature

try:                                     # lane DEFECT (merged separately)
    from ..defects import find_defects  # type: ignore[attr-defined]
except ImportError:                      # pragma: no cover - depends on the build
    find_defects = None

KINDS = ("scratch", "spot", "dent", "stain")
MIN_DARK_STAIN_DE = 12.0
MAX_PIXELS = 1_000_000    # the surface search runs on the mask's box, reduced to about 1 MP (1080p: ~0.6 s -> ~0.2 s)


def available() -> bool:
    return find_defects is not None


def detect_defects(scene: Scene) -> list[dict[str, Any]]:
    if find_defects is None:            # partmap.summarize says so in its hints
        return []
    if scene.polygon and scene.part_mask is None:
        # QA2: with an area drawn but no outline found, marks were counted on the sheet behind the part
        scene.notes.append("Surface marks are looked for only on the part: its outline was not found in the drawn "
                           "area - draw the area closer round the part.")
        return []
    crop = scene.crop_bgr
    h, w = crop.shape[:2]
    # (lane SPEED3: the same mask with OpenCV mask operations instead of numpy boolean arrays - every mask here is
    # 0 / 255 - the grey crop the scene already has, and the box from cv2.boundingRect; 15 MP mosaic ~0.8 s -> less)
    part = cv2.resize(scene.part_or_region(), (w, h), interpolation=cv2.INTER_NEAREST)
    excl = cv2.resize(scene.exclusion_work(grow=0.35), (w, h), interpolation=cv2.INTER_NEAREST)
    mask = cv2.bitwise_and(cv2.compare(part, 0, cv2.CMP_GT), cv2.compare(scene.region_mask, 0, cv2.CMP_GT))
    # real pictures of glossy parts: glints (and the halo round them) read as spots, and the outline's own shading as
    # scratches - keep the search off saturated pixels and a band along the outline (1 % of the part's size)
    glint = cv2.dilate(cv2.compare(scene.crop_gray, 245, cv2.CMP_GE), np.ones((13, 13), np.uint8))
    mask = cv2.bitwise_and(mask, cv2.bitwise_not(cv2.bitwise_or(glint, cv2.compare(excl, 0, cv2.CMP_GT))))
    band = int(np.clip(0.01 * max(h, w), 2, 12))
    mask = cv2.erode(mask, np.ones((2 * band + 1, 2 * band + 1), np.uint8))
    kinds = tuple(k for k in (scene.options.get("defect_kinds") or KINDS) if k in KINDS) or KINDS
    if cv2.countNonZero(mask) < 400:
        return []
    bx0, by0, bw_, bh_ = cv2.boundingRect(mask)
    bx1, by1 = bx0 + bw_, by0 + bh_
    sub, sub_mask = crop[by0:by1, bx0:bx1], mask[by0:by1, bx0:bx1]
    k = min(1.0, (MAX_PIXELS / float(sub.shape[0] * sub.shape[1])) ** 0.5)
    if k < 1.0:
        size = (max(8, int(round(sub.shape[1] * k))), max(8, int(round(sub.shape[0] * k))))
        sub = cv2.resize(sub, size, interpolation=cv2.INTER_AREA)
        sub_mask = cv2.resize(sub_mask, size, interpolation=cv2.INTER_NEAREST)
    ppm = scene.px_per_mm * k if scene.px_per_mm else None
    found = find_defects(sub, sub_mask, px_per_mm=ppm, sensitivity=scene.sensitivity, kinds=kinds)
    out = []
    off = np.array(scene.box[:2], np.float64) + np.array([bx0, by0], np.float64)
    lab_l = None
    for d in found or []:
        kind = str(d.get("type") or "other")
        if kind not in KINDS:
            kind = "other"
        if kind == "stain":
            if lab_l is None:              # on a dark part a colour difference of a few dE is sensor noise, not a stain
                # (every mask pixel lies in the box: the same pixels converted, the same median)
                box_mask = mask[by0:by1, bx0:bx1]
                lab_l = float(np.median(cv2.cvtColor(crop[by0:by1, bx0:bx1], cv2.COLOR_BGR2LAB)[..., 0][box_mask > 0])) \
                    * 100.0 / 255.0
            if lab_l < 30.0 and abs(float(d.get("contrast") or 0.0)) < MIN_DARK_STAIN_DE:
                continue
        poly = np.asarray(d.get("polygon") or [], np.float64).reshape(-1, 2)
        if poly.shape[0] < 2:
            x, y, bw, bh = (float(v) for v in d.get("bbox") or (0, 0, 1, 1))
            poly = np.array([[x, y], [x + bw, y], [x + bw, y + bh], [x, y + bh]], np.float64)
        poly = (poly + 0.5) / k - 0.5
        size = (float(d.get("length_px") or 0.0) / k, float(d.get("width_px") or 0.0) / k)
        details = {key: d.get(key) for key in ("length_mm", "contrast") if key in d}
        details.update({key: round(float(d[key]) / k, 1) for key in ("length_px", "width_px") if d.get(key) is not None})
        if d.get("area_px") is not None:
            details["area_px"] = round(float(d["area_px"]) / (k * k), 1)
        if k < 1.0:
            details["searched_at"] = round(k, 3)
        out.append(feature(scene, kind, poly + off, subtype=kind, confidence=float(d.get("score") or 0.5),
                           size=size if size[0] > 0 else None, details=details))
    return out
