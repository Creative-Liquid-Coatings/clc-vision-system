"""Scans kept on disk for the web API: data_dir/scans/<scan_id>/ with meta.json (result, candidates, proposals,
source), base.png (mean image), overlay.png, heat.png and the frames (lossless PNG, needed to prove / teach the
proposals later). Only the newest few scans are kept (cap)."""
from __future__ import annotations

import json
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .types import Candidate, Region, ScanResult

SCAN_ID = re.compile(r"^s\d{8}-\d{6}-[0-9a-f]{6}$")
_CAND_FIELDS = {"id", "kind", "name", "shape", "bbox", "score", "snr", "contrast", "noise", "area_px", "stability",
                "distinct", "detect_rate", "polarity", "metrics"}


def candidate_from_dict(d: dict[str, Any]) -> Candidate:
    c = Candidate(**{k: v for k, v in d.items() if k in _CAND_FIELDS})
    c.bbox = tuple(int(v) for v in c.bbox)   # type: ignore[assignment]
    return c


def _png(path: Path, img: np.ndarray) -> None:
    ok, buf = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise OSError(f"could not encode {path.name}")
    path.write_bytes(buf.tobytes())


class ScanStore:
    def __init__(self, root: Path | str, cap: int = 8, max_frames: int = 6):
        self.root = Path(root)
        self.cap = max(1, int(cap))
        self.max_frames = max(1, int(max_frames))
        self._lock = threading.Lock()

    def _dir(self, scan_id: str) -> Path:
        if not isinstance(scan_id, str) or not SCAN_ID.match(scan_id):
            raise KeyError(f"unknown scan {scan_id!r}")
        d = self.root / scan_id
        if not (d / "meta.json").is_file():
            raise KeyError(f"unknown scan {scan_id!r}")
        return d

    def save(self, scan: ScanResult, frames: list[np.ndarray], proposals: list[dict[str, Any]],
             meta: dict[str, Any]) -> str:
        scan_id = time.strftime("s%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        d = self.root / scan_id
        d.mkdir(parents=True, exist_ok=True)
        _png(d / "base.png", scan.base)
        _png(d / "overlay.png", scan.overlay)
        _png(d / "heat.png", scan.heat)
        kept = frames[:self.max_frames]
        for i, f in enumerate(kept):
            _png(d / f"frame_{i:02d}.png", f)
        doc = {"scan_id": scan_id, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), **scan.to_dict(),
               "region_raw": {"kind": scan.region.kind, "box": list(scan.region.box),
                              "points": [list(p) for p in scan.region.points]},
               "proposals": proposals, "stored_frames": len(kept), **meta}
        tmp = d / "meta.json.tmp"
        tmp.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
        tmp.replace(d / "meta.json")
        self.prune()
        return scan_id

    def prune(self) -> None:
        with self._lock:
            if not self.root.is_dir():
                return
            dirs = sorted((p for p in self.root.iterdir() if p.is_dir() and SCAN_ID.match(p.name)),
                          key=lambda p: p.name)
            for old in dirs[:-self.cap]:
                shutil.rmtree(old, ignore_errors=True)

    def meta(self, scan_id: str) -> dict[str, Any]:
        return json.loads((self._dir(scan_id) / "meta.json").read_text(encoding="utf-8"))

    def image_path(self, scan_id: str, name: str) -> Path:
        if name not in ("overlay.png", "heat.png", "base.png"):
            raise KeyError(name)
        p = self._dir(scan_id) / name
        if not p.is_file():
            raise KeyError(name)
        return p

    def frames(self, scan_id: str) -> list[np.ndarray]:
        d = self._dir(scan_id)
        out = []
        for p in sorted(d.glob("frame_*.png")):
            img = cv2.imread(str(p), cv2.IMREAD_COLOR)
            if img is not None:
                out.append(img)
        if not out:
            base = cv2.imread(str(d / "base.png"), cv2.IMREAD_COLOR)
            if base is not None:
                out.append(base)
        return out

    def result(self, scan_id: str) -> ScanResult:
        """The stored scan as a ScanResult (candidates, region, base image) for proposals / programs."""
        m = self.meta(scan_id)
        d = self._dir(scan_id)
        base = cv2.imread(str(d / "base.png"), cv2.IMREAD_COLOR)
        w, h = int(m["image_size"]["w"]), int(m["image_size"]["h"])
        if base is None:
            base = np.zeros((h, w, 3), np.uint8)
        rr = m.get("region_raw") or {}
        region = Region(rr.get("kind", "image"), tuple(rr.get("box", (0, 0, w, h))),
                        [tuple(p) for p in rr.get("points", [])])
        empty = np.zeros((1, 1), np.float32)
        return ScanResult(image_size=(w, h), region=region, frames=int(m.get("frames", 1)),
                          noise=dict(m.get("noise", {})),
                          candidates=[candidate_from_dict(c) for c in m.get("candidates", [])], base=base,
                          heat=base, overlay=base, strength=empty, part_mask=empty.astype(np.uint8),
                          timing_ms=dict(m.get("timing_ms", {})), scales=dict(m.get("scales", {})),
                          warnings=list(m.get("warnings", [])))
