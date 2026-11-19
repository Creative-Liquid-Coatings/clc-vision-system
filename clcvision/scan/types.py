"""Auto-detect data types: options, regions, candidates and the scan result.

Geometry in this package is in IMAGE PIXELS (x right, y down, pixel-centred like model.geometry's image frame);
proposals convert it to program millimetres (scan.propose).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

KINDS: tuple[str, ...] = ("locator", "bright_blob", "dark_blob", "slot_group", "circle", "edge", "edge_pair",
                          "code", "label", "colour")
"""Candidate kinds in overlay legend order."""

KIND_LABELS: dict[str, str] = {
    "locator": "Locator", "bright_blob": "Bright feature", "dark_blob": "Dark feature", "slot_group": "Vent / grille",
    "circle": "Circle", "edge": "Straight edge", "edge_pair": "Width", "code": "Code", "label": "Label",
    "colour": "Colour region",
}

KIND_COLOURS: dict[str, tuple[int, int, int]] = {         # BGR, overlay and UI legend
    "locator": (60, 60, 255), "bright_blob": (255, 230, 40), "dark_blob": (255, 80, 220),
    "slot_group": (0, 150, 255), "circle": (40, 230, 255), "edge": (80, 230, 80), "edge_pair": (170, 255, 120),
    "code": (255, 140, 40), "label": (245, 245, 245), "colour": (160, 120, 255),
}


def kind_hex(kind: str) -> str:
    b, g, r = KIND_COLOURS.get(kind, (200, 200, 200))
    return f"#{r:02x}{g:02x}{b:02x}"


@dataclass
class ScanOptions:
    """Tuning knobs (defaults suit 0.3 - 5 MP images; every field is optional in the API)."""
    max_candidates: int = 60
    min_snr: float = 6.0             # feature contrast / single-frame noise needed to report a feature
    min_contrast: float = 10.0       # grey levels, absolute floor next to the SNR test
    use_part_mask: bool = True       # restrict features to the segmented part inside the region
    feature_px: float | None = None  # override the automatic morphology scale (typical feature size, px)
    kinds: tuple[str, ...] = KINDS   # kinds to look for
    max_frames: int = 16             # extra frames are ignored (memory / time)

    @classmethod
    def from_any(cls, raw: Any) -> "ScanOptions":
        if isinstance(raw, ScanOptions):
            return raw
        opts = cls()
        if not isinstance(raw, dict):
            return opts
        for key in ("max_candidates", "max_frames"):
            if raw.get(key) is not None:
                setattr(opts, key, max(1, min(500, int(raw[key]))))
        for key in ("min_snr", "min_contrast"):
            if raw.get(key) is not None:
                setattr(opts, key, max(0.5, min(1000.0, float(raw[key]))))
        if raw.get("feature_px") is not None:
            opts.feature_px = max(4.0, min(400.0, float(raw["feature_px"])))
        if raw.get("use_part_mask") is not None:
            opts.use_part_mask = bool(raw["use_part_mask"])
        if raw.get("kinds"):
            kinds = tuple(k for k in raw["kinds"] if k in KINDS)
            opts.kinds = kinds or KINDS
        return opts


# ------------------------------------------------------------------------------------------------- regions
@dataclass
class Region:
    """User region in image px: a rectangle or a polygon, clipped to the image."""
    kind: str                                   # "image" | "rect" | "polygon"
    box: tuple[int, int, int, int]              # x0, y0, x1, y1 (exclusive), clipped
    points: list[tuple[float, float]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        x0, y0, x1, y1 = self.box
        out: dict[str, Any] = {"kind": self.kind, "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}
        if self.kind == "polygon":
            out["points"] = [[round(x, 1), round(y, 1)] for x, y in self.points]
        return out

    def mask(self, width: int, height: int) -> np.ndarray:
        m = np.zeros((height, width), np.uint8)
        if self.kind == "polygon":
            cv2.fillPoly(m, [np.round(np.asarray(self.points)).astype(np.int32)], 255)
        else:
            x0, y0, x1, y1 = self.box
            m[y0:y1, x0:x1] = 255
        return m


def parse_region(raw: Any, width: int, height: int) -> Region:
    """None -> whole image; {x,y,w,h}; [x,y,w,h]; {points:[[x,y],...]}; [[x,y],...] (>= 3 points)."""
    if raw is None or raw == {} or raw == []:
        return Region("image", (0, 0, width, height))
    pts = None
    if isinstance(raw, dict) and raw.get("points") is not None:
        pts = raw["points"]
    elif isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], (list, tuple)):
        pts = raw
    if pts is not None:
        arr = np.asarray(pts, np.float64).reshape(-1, 2)
        if arr.shape[0] < 3 or not np.all(np.isfinite(arr)):
            raise ValueError("a polygon region needs at least 3 finite points")
        arr[:, 0] = np.clip(arr[:, 0], 0, width - 1)
        arr[:, 1] = np.clip(arr[:, 1], 0, height - 1)
        x0, y0 = np.floor(arr.min(axis=0)).astype(int)
        x1, y1 = np.ceil(arr.max(axis=0)).astype(int) + 1
        region = Region("polygon", (int(x0), int(y0), int(min(width, x1)), int(min(height, y1))),
                        [(float(x), float(y)) for x, y in arr])
    else:
        if isinstance(raw, dict):
            vals = [raw.get(k) for k in ("x", "y", "w", "h")]
        elif isinstance(raw, (list, tuple)) and len(raw) == 4:
            vals = list(raw)
        else:
            raise ValueError("region must be {x,y,w,h} or a polygon {points:[[x,y],...]}")
        try:
            x, y, w, h = (float(v) for v in vals)
        except (TypeError, ValueError) as exc:
            raise ValueError("region needs numeric x, y, w, h") from exc
        if not all(math.isfinite(v) for v in (x, y, w, h)):
            raise ValueError("region needs finite x, y, w, h")
        if w < 0:
            x, w = x + w, -w
        if h < 0:
            y, h = y + h, -h
        x0, y0 = max(0, int(math.floor(x))), max(0, int(math.floor(y)))
        x1, y1 = min(width, int(math.ceil(x + w))), min(height, int(math.ceil(y + h)))
        region = Region("rect", (x0, y0, x1, y1))
    x0, y0, x1, y1 = region.box
    if x1 - x0 < 24 or y1 - y0 < 24:
        raise ValueError("the region is smaller than 24 x 24 px inside the image")
    if region.kind == "rect" and region.box == (0, 0, width, height):
        region.kind = "image"
    return region


# ------------------------------------------------------------------------------------------------- results
@dataclass
class Candidate:
    """One proposed inspection feature. shape is pixel geometry: {"shape": "rect", cx, cy, w, h, angle_deg},
    {"shape": "circle", cx, cy, r} or {"shape": "polygon", points}; bbox is (x, y, w, h) px."""
    id: str
    kind: str
    name: str
    shape: dict[str, Any]
    bbox: tuple[int, int, int, int]
    score: float = 0.0
    snr: float = 0.0
    contrast: float = 0.0
    noise: float = 0.0
    area_px: float = 0.0
    stability: float = 1.0
    distinct: float = 1.0
    detect_rate: float = 1.0
    polarity: str = "none"
    metrics: dict[str, Any] = field(default_factory=dict)
    proposal: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        def r(v: float, d: int = 3) -> float:
            return round(float(v), d)
        return {
            "id": self.id, "kind": self.kind, "kind_label": KIND_LABELS.get(self.kind, self.kind),
            "colour": kind_hex(self.kind), "name": self.name,
            "shape": {k: (r(v, 2) if isinstance(v, float) else v) for k, v in self.shape.items()},
            "bbox": [int(v) for v in self.bbox], "score": r(self.score), "snr": r(self.snr, 2),
            "contrast": r(self.contrast, 2), "noise": r(self.noise, 3), "area_px": r(self.area_px, 1),
            "stability": r(self.stability), "distinct": r(self.distinct), "detect_rate": r(self.detect_rate),
            "polarity": self.polarity, "metrics": _jsonable(self.metrics),
        }


@dataclass
class ScanResult:
    """Everything one scan produced. Images are BGR uint8 at full image size."""
    image_size: tuple[int, int]                 # (w, h)
    region: Region
    frames: int
    noise: dict[str, float]
    candidates: list[Candidate]
    base: np.ndarray                            # mean image (BGR)
    heat: np.ndarray                            # feature-strength heat map (BGR)
    overlay: np.ndarray                         # numbered, colour-coded candidates (BGR)
    strength: np.ndarray                        # float32 0..1 feature strength, full size
    part_mask: np.ndarray                       # uint8 0/255, full size
    timing_ms: dict[str, float]
    scales: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def candidate(self, cid: str) -> Candidate | None:
        return next((c for c in self.candidates if c.id == cid), None)

    def to_dict(self) -> dict[str, Any]:
        w, h = self.image_size
        return {"image_size": {"w": w, "h": h}, "region": self.region.to_dict(), "frames": self.frames,
                "noise": {k: round(float(v), 3) for k, v in self.noise.items()},
                "scales": dict(self.scales), "candidates": [c.to_dict() for c in self.candidates],
                "timing_ms": {k: round(float(v), 1) for k, v in self.timing_ms.items()},
                "warnings": list(self.warnings)}


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return round(v, 4) if math.isfinite(v) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, np.ndarray):
        return _jsonable(obj.tolist())
    return obj
