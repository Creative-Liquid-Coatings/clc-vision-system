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


def available() -> bool:
    return find_defects is not None


def detect_defects(scene: Scene) -> list[dict[str, Any]]:
    if find_defects is None:            # partmap.summarize says so in its hints
        return []
    crop = scene.crop_bgr
    h, w = crop.shape[:2]
    part = cv2.resize(scene.part_or_region(), (w, h), interpolation=cv2.INTER_NEAREST)
    excl = cv2.resize(scene.exclusion_work(grow=0.35), (w, h), interpolation=cv2.INTER_NEAREST)
    mask = ((part > 0) & (excl == 0) & (scene.region_mask > 0)).astype(np.uint8) * 255
    mask = cv2.erode(mask, np.ones((5, 5), np.uint8))
    kinds = tuple(k for k in (scene.options.get("defect_kinds") or KINDS) if k in KINDS) or KINDS
    found = find_defects(crop, mask, px_per_mm=scene.px_per_mm, sensitivity=scene.sensitivity, kinds=kinds)
    out = []
    off = np.array(scene.box[:2], np.float64)
    for d in found or []:
        kind = str(d.get("type") or "other")
        if kind not in KINDS:
            kind = "other"
        poly = np.asarray(d.get("polygon") or [], np.float64).reshape(-1, 2)
        if poly.shape[0] < 2:
            x, y, bw, bh = (float(v) for v in d.get("bbox") or (0, 0, 1, 1))
            poly = np.array([[x, y], [x + bw, y], [x + bw, y + bh], [x, y + bh]], np.float64)
        size = (float(d.get("length_px") or 0.0), float(d.get("width_px") or 0.0))
        details = {k: d.get(k) for k in ("area_px", "length_mm", "contrast", "length_px", "width_px") if k in d}
        out.append(feature(scene, kind, poly + off, subtype=kind, confidence=float(d.get("score") or 0.5),
                           size=size if size[0] > 0 else None, details=details))
    return out
