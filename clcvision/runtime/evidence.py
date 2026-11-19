"""Evidence files: lossless PNG per camera role plus an overlay JPEG thumbnail.

Layout: <data_dir>/evidence/YYYY-MM-DD/<inspection id>_<role>.png and <inspection id>_<role>_ovl.jpg (local date,
because technicians look for "today's" images). The PNG is the record (lane 08 section 2.4.1: no lossy evidence);
the JPEG is only for the browser. Files are written to a temporary name and renamed, so a crash can never leave
a truncated PNG that looks like evidence. A failed PNG write raises: no evidence means no pass (fault 5002).
"""
from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path
from typing import Any

import cv2
import numpy as np

_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe(name: str) -> str:
    return _SAFE.sub("_", name).strip("._") or "cam"


def overlay_path(evidence_png: str | Path) -> Path:
    """Thumbnail path that belongs to an evidence PNG (naming convention shared with the web layer)."""
    p = Path(evidence_png)
    return p.with_name(p.stem + "_ovl.jpg")


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class EvidenceWriter:
    """Writes evidence for one station data directory."""

    def __init__(self, data_dir: str | Path, *, thumb_max_px: int = 640, jpeg_quality: int = 85,
                 png_compression: int = 1) -> None:
        self.root = Path(data_dir) / "evidence"
        self.thumb_max_px = int(thumb_max_px)
        self.jpeg_quality = int(jpeg_quality)
        self.png_compression = int(png_compression)

    def png_path(self, inspection_id: int, role: str, day: date) -> Path:
        return self.root / day.isoformat() / f"{int(inspection_id)}_{_safe(role)}.png"

    def save_image(self, inspection_id: int, role: str, image: np.ndarray, day: date) -> Path:
        """Lossless PNG; raises OSError / ValueError when it cannot be written."""
        if image is None or not isinstance(image, np.ndarray) or image.size == 0:
            raise ValueError("no image data to save")
        path = self.png_path(inspection_id, role, day)
        path.parent.mkdir(parents=True, exist_ok=True)
        ok, buf = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, self.png_compression])
        if not ok:
            raise ValueError(f"PNG encoding failed for image {image.shape} {image.dtype}")
        _write_atomic(path, buf.tobytes())
        return path

    def save_overlay(self, png: Path, rendered: Any) -> Path | None:
        """Downscaled JPEG of an overlay rendering; returns None when there is nothing usable to write."""
        if rendered is None or not isinstance(rendered, np.ndarray) or rendered.size == 0:
            return None
        img = rendered
        if img.dtype != np.uint8:
            img = cv2.normalize(img, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
        h, w = img.shape[:2]
        scale = min(1.0, self.thumb_max_px / float(max(h, w)))
        if scale < 1.0:
            img = cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
        if not ok:
            return None
        path = overlay_path(png)
        _write_atomic(path, buf.tobytes())
        return path
