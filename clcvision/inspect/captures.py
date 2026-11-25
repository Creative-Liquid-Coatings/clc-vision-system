"""Captures: pictures kept for analysis on the Inspect workspace (2026-11-25).

A capture is one image - a camera frame, a stitched PTZ mosaic, a panorama of everything a PTZ camera can reach, an
uploaded picture or the evidence picture of a stored inspection - with its metadata and the artifacts that analyses add
to it (part map, drawing comparison, overlays, defect maps). Layout under <data_dir>/captures/<id>/:

    image.png       the picture, lossless (PNG compression level 1: big mosaics are written quickly)
    preview.jpg     at most PREVIEW_SIDE px on the long side, for the UI
    meta.json       see CaptureStore.create()
    <name>.json     artifacts written with save_json()   (name: lower-case letters, digits, "-" and "_")
    <name>.png      artifacts written with save_image()

Ids sort by creation time: c20261125-104501-1a2b3c. Unpinned captures beyond KEEP are removed oldest first.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ID_RE = re.compile(r"^c\d{8}-\d{6}-[0-9a-f]{6}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,39}$")
KIND_RE = re.compile(r"^[a-z][a-z0-9_\-]{0,23}$")
KINDS_HINT = ("frame", "mosaic", "panorama", "upload", "result", "render")
PREVIEW_SIDE = 1600
MAX_PIXELS = 400_000_000          # refuse bigger pictures (memory)
CACHE_PIXELS = 60_000_000         # pictures up to this size stay in the small in-memory cache
CACHE_IMAGES = 3
CACHE_PREVIEWS = 64
KEEP = 400                        # unpinned captures kept


class CaptureError(ValueError):
    """Bad capture id, artifact name, kind or picture."""


class CaptureNotFound(KeyError):
    """No capture (or artifact) with this id."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _jsonable(o: Any) -> Any:
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (set, tuple)):
        return list(o)
    if isinstance(o, Path):
        return str(o)
    return str(o)


def _write_json(path: Path, obj: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, default=_jsonable, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _write_png(path: Path, img: np.ndarray) -> None:
    ok, buf = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise CaptureError("the picture could not be encoded as PNG")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(buf.tobytes())
    os.replace(tmp, path)


def check_image(image: Any) -> np.ndarray:
    """A picture the store accepts: 2-D grey or 3/4-channel colour, uint8 or uint16, at most MAX_PIXELS."""
    if not isinstance(image, np.ndarray) or image.ndim not in (2, 3) or image.size == 0:
        raise CaptureError("not a picture (expected a grey or colour image array)")
    if image.ndim == 3 and image.shape[2] not in (1, 3, 4):
        raise CaptureError(f"unsupported channel count {image.shape[2]}")
    if image.dtype not in (np.uint8, np.uint16):
        raise CaptureError(f"unsupported pixel type {image.dtype} (8 or 16 bit only)")
    if image.shape[0] * image.shape[1] > MAX_PIXELS:
        raise CaptureError(f"picture too large ({image.shape[1]} x {image.shape[0]} px)")
    if image.ndim == 3 and image.shape[2] == 1:
        image = image[:, :, 0]
    return np.ascontiguousarray(image)


def to_bgr8(img: np.ndarray) -> np.ndarray:
    """8-bit BGR copy for previews and overlays."""
    out = img
    if out.dtype == np.uint16:
        out = (out >> 8).astype(np.uint8)
    if out.ndim == 2:
        out = cv2.cvtColor(out, cv2.COLOR_GRAY2BGR)
    elif out.shape[2] == 4:
        out = cv2.cvtColor(out, cv2.COLOR_BGRA2BGR)
    return out


def shrink(img: np.ndarray, max_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    s = max(h, w)
    if s <= max_side:
        return img
    f = max_side / float(s)
    return cv2.resize(img, (max(1, round(w * f)), max(1, round(h * f))), interpolation=cv2.INTER_AREA)


class CaptureStore:
    """Thread-safe store of captures under one root folder."""

    def __init__(self, root: Path | str, *, keep: int = KEEP) -> None:
        self.root = Path(root)
        self.keep = int(keep)
        self._lock = threading.RLock()
        self._images: OrderedDict[str, np.ndarray] = OrderedDict()
        self._previews: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self._last_prefix: str | None = None

    # ------------------------------------------------------------------ ids and paths
    def _new_id(self) -> str:
        """c<date>-<time>-<ms as 3 hex digits><3 random hex digits>: names sort in creation order (strictly, within
        this process: two captures never share a millisecond)."""
        while True:
            t = time.time()
            prefix = "c" + time.strftime("%Y%m%d-%H%M%S", time.localtime(t)) + "-" + format(int((t % 1.0) * 1000), "03x")
            if self._last_prefix is None or prefix > self._last_prefix:
                self._last_prefix = prefix
                return prefix + secrets.token_hex(2)[:3]
            time.sleep(0.001)
    def _dir(self, cid: str) -> Path:
        if not isinstance(cid, str) or not ID_RE.match(cid):
            raise CaptureError(f"not a capture id: {cid!r}")
        return self.root / cid

    def _existing(self, cid: str) -> Path:
        d = self._dir(cid)
        if not (d / "meta.json").is_file():
            raise CaptureNotFound(cid)
        return d

    def exists(self, cid: str) -> bool:
        try:
            self._existing(cid)
            return True
        except (CaptureError, CaptureNotFound):
            return False

    # ------------------------------------------------------------------ create
    def create(self, image: np.ndarray, *, kind: str = "frame", user: str = "", source: dict[str, Any] | None = None,
               px_per_mm: float | None = None, parent: str | None = None, title: str = "",
               extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """Store a picture; returns its metadata (id, kind, created, user, width, height, channels, dtype, source,
        px_per_mm, parent, title, pinned, extra, artifacts)."""
        img = check_image(image)
        kind = str(kind or "").strip().lower()
        if not KIND_RE.match(kind):
            raise CaptureError(f"bad capture kind {kind!r}")
        if parent is not None and not (isinstance(parent, str) and ID_RE.match(parent)):
            raise CaptureError(f"bad parent capture id {parent!r}")
        if px_per_mm is not None:
            px_per_mm = float(px_per_mm)
            if not (px_per_mm > 0 and np.isfinite(px_per_mm)):
                raise CaptureError("px_per_mm must be a positive number")
        self.root.mkdir(parents=True, exist_ok=True)
        with self._lock:
            cid = self._new_id()
            d = self.root / cid
            d.mkdir(parents=True)
        _write_png(d / "image.png", img)
        prev = shrink(to_bgr8(img), PREVIEW_SIDE)
        ok, buf = cv2.imencode(".jpg", prev, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if ok:
            (d / "preview.jpg").write_bytes(buf.tobytes())
        h, w = img.shape[:2]
        meta = {"id": cid, "kind": kind, "title": str(title or "")[:120], "created": _now(), "user": str(user or ""),
                "width": int(w), "height": int(h), "channels": 1 if img.ndim == 2 else int(img.shape[2]),
                "dtype": str(img.dtype), "source": dict(source or {}), "px_per_mm": px_per_mm, "parent": parent,
                "pinned": False, "extra": dict(extra or {}), "artifacts": []}
        _write_json(d / "meta.json", meta)
        with self._lock:
            self._cache_image(cid, img)
        self.prune()
        return meta

    # ------------------------------------------------------------------ read
    def meta(self, cid: str) -> dict[str, Any]:
        d = self._existing(cid)
        return json.loads((d / "meta.json").read_text(encoding="utf-8"))

    def image(self, cid: str) -> np.ndarray:
        """The stored picture (cached; do not modify the returned array in place)."""
        with self._lock:
            img = self._images.get(cid)
            if img is not None:
                self._images.move_to_end(cid)
                return img
        d = self._existing(cid)
        img = cv2.imread(str(d / "image.png"), cv2.IMREAD_UNCHANGED)
        if img is None:
            raise CaptureNotFound(f"{cid}: picture missing or unreadable")
        with self._lock:
            self._cache_image(cid, img)
        return img

    def preview_jpeg(self, cid: str, max_side: int = PREVIEW_SIDE) -> bytes:
        max_side = int(max(32, min(int(max_side), 8192)))
        key = (cid, max_side)
        with self._lock:
            data = self._previews.get(key)
            if data is not None:
                self._previews.move_to_end(key)
                return data
        d = self._existing(cid)
        base = None
        if max_side <= PREVIEW_SIDE and (d / "preview.jpg").is_file():
            base = cv2.imread(str(d / "preview.jpg"), cv2.IMREAD_COLOR)
        if base is None:
            base = to_bgr8(self.image(cid))
        ok, buf = cv2.imencode(".jpg", shrink(base, max_side), [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            raise CaptureError("preview could not be encoded")
        data = buf.tobytes()
        with self._lock:
            self._previews[key] = data
            while len(self._previews) > CACHE_PREVIEWS:
                self._previews.popitem(last=False)
        return data

    def list(self, limit: int = 50, kind: str | None = None) -> list[dict[str, Any]]:
        """Newest first."""
        if not self.root.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for name in sorted((p.name for p in self.root.iterdir() if ID_RE.match(p.name)), reverse=True):
            try:
                m = self.meta(name)
            except (CaptureNotFound, ValueError, OSError):
                continue
            if kind and m.get("kind") != kind:
                continue
            out.append(m)
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------------ artifacts
    def _artifact_file(self, cid: str, name: str, suffix: str) -> Path:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise CaptureError(f"bad artifact name {name!r}")
        return self._existing(cid) / f"{name}{suffix}"

    def save_json(self, cid: str, name: str, obj: Any) -> None:
        path = self._artifact_file(cid, name, ".json")
        _write_json(path, obj)
        self._add_artifact(cid, path.name)

    def load_json(self, cid: str, name: str) -> Any | None:
        path = self._artifact_file(cid, name, ".json")
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def save_image(self, cid: str, name: str, img: np.ndarray) -> None:
        path = self._artifact_file(cid, name, ".png")
        _write_png(path, check_image(img))
        self._add_artifact(cid, path.name)

    def load_image(self, cid: str, name: str) -> np.ndarray | None:
        path = self._artifact_file(cid, name, ".png")
        return cv2.imread(str(path), cv2.IMREAD_UNCHANGED) if path.is_file() else None

    def artifact_path(self, cid: str, filename: str) -> Path:
        """Path of an existing artifact file '<name>.json' or '<name>.png' (for serving)."""
        stem, dot, suffix = str(filename).rpartition(".")
        if not dot or suffix not in ("json", "png"):
            raise CaptureError(f"bad artifact file {filename!r}")
        path = self._artifact_file(cid, stem, "." + suffix)
        if not path.is_file():
            raise CaptureNotFound(f"{cid}/{filename}")
        return path

    def _add_artifact(self, cid: str, filename: str) -> None:
        with self._lock:
            m = self.meta(cid)
            m["artifacts"] = [a for a in m.get("artifacts", []) if a != filename] + [filename]
            _write_json(self._existing(cid) / "meta.json", m)

    # ------------------------------------------------------------------ update / delete
    def update(self, cid: str, *, title: str | None = None, px_per_mm: float | None = None,
               pinned: bool | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            m = self.meta(cid)
            if title is not None:
                m["title"] = str(title)[:120]
            if px_per_mm is not None:
                v = float(px_per_mm)
                if not (v > 0 and np.isfinite(v)):
                    raise CaptureError("px_per_mm must be a positive number")
                m["px_per_mm"] = v
            if pinned is not None:
                m["pinned"] = bool(pinned)
            if extra:
                m.setdefault("extra", {}).update(extra)
            _write_json(self._existing(cid) / "meta.json", m)
            return m

    def delete(self, cid: str) -> None:
        d = self._existing(cid)
        with self._lock:
            self._images.pop(cid, None)
            for key in [k for k in self._previews if k[0] == cid]:
                self._previews.pop(key, None)
        shutil.rmtree(d, ignore_errors=True)

    def prune(self) -> int:
        """Remove the oldest unpinned captures beyond keep; returns how many were removed."""
        if self.keep <= 0 or not self.root.is_dir():
            return 0
        names = sorted(p.name for p in self.root.iterdir() if ID_RE.match(p.name))
        excess = len(names) - self.keep
        if excess <= 0:
            return 0
        removed = 0
        for n in names:
            if removed >= excess:
                break
            try:
                if self.meta(n).get("pinned"):
                    continue
                self.delete(n)
                removed += 1
            except (CaptureNotFound, ValueError, OSError):
                continue
        return removed

    # ------------------------------------------------------------------ cache
    def _cache_image(self, cid: str, img: np.ndarray) -> None:
        if img.shape[0] * img.shape[1] > CACHE_PIXELS:
            return
        self._images[cid] = img
        self._images.move_to_end(cid)
        while len(self._images) > CACHE_IMAGES:
            self._images.popitem(last=False)
