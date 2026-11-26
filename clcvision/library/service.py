"""File-backed image library implementing runtime.services.ImageLibrary.

Layout (all under <data_dir>/library):
    <collection>/                  image files (png, jpg, jpeg, bmp, tif, tiff)
    <collection>/_collection.json  {"label", "kind", "description"}  (optional)
    <collection>/_meta.json        {filename: {"label": "ok"|"ng"|"", "note", "source", "legacy": {...}, ...}}

Image ids are stable: the first 12 hex digits of SHA-1 over "<collection>/<filename>", so ids survive restarts
and re-scans without a database. Labels are the engineer's truth for regression sets ("ok"/"ng"); legacy
verdicts are kept separately in meta["legacy"] because the old system's verdicts are not trusted as ground truth.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..runtime.services import ServiceError

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
LABELS = {"ok", "ng", ""}
READ_ONLY_KINDS = {"legacy", "evidence", "challenge"}   # imports and station records: never deleted from the Library
DELETED_DIR = "_deleted"     # deleted pictures are moved here (not scanned: the name starts with "_"), so IT can restore one
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def image_id(collection: str, filename: str) -> str:
    return hashlib.sha1(f"{collection}/{filename}".encode("utf-8")).hexdigest()[:12]


def read_image(path: Path) -> np.ndarray:
    """cv2.imread that works with any Windows path (imdecode over raw bytes)."""
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ServiceError("image-unreadable", f"Cannot decode image {path.name}.", "Re-export the image as PNG or JPEG.")
    if img.ndim == 3 and img.shape[2] == 4:
        img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    return img


def _atomic_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


class ImageLibraryImpl:
    """Thread-safe; the directory scan is cached and refreshed when a collection's mtime changes."""

    def __init__(self, root: Path, audit: Any = None) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.audit = audit
        self._lock = threading.RLock()
        self._index: dict[str, dict[str, Any]] = {}      # id -> meta
        self._by_collection: dict[str, list[str]] = {}
        self._stamp: dict[str, float] = {}

    # ----------------------------------------------------------------- scanning
    def _collection_dirs(self) -> list[Path]:
        return sorted(p for p in self.root.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))

    def _scan(self, force: bool = False) -> None:
        with self._lock:
            dirs = self._collection_dirs()
            names = {d.name for d in dirs}
            for gone in set(self._by_collection) - names:
                for iid in self._by_collection.pop(gone):
                    self._index.pop(iid, None)
                self._stamp.pop(gone, None)
            for d in dirs:
                meta_file = d / "_meta.json"
                stamp = max(d.stat().st_mtime, meta_file.stat().st_mtime if meta_file.exists() else 0.0)
                if not force and self._stamp.get(d.name) == stamp:
                    continue
                for iid in self._by_collection.get(d.name, []):
                    self._index.pop(iid, None)
                metas = self._read_meta(d)
                ids: list[str] = []
                for f in sorted(d.iterdir()):
                    if f.suffix.lower() not in IMAGE_EXTS or not f.is_file():
                        continue
                    iid = image_id(d.name, f.name)
                    m = dict(metas.get(f.name, {}))
                    m.update({"id": iid, "collection": d.name, "filename": f.name, "path": str(f),
                              "bytes": f.stat().st_size, "mtime": f.stat().st_mtime})
                    m.setdefault("label", "")
                    self._index[iid] = m
                    ids.append(iid)
                self._by_collection[d.name] = ids
                self._stamp[d.name] = stamp

    @staticmethod
    def _read_meta(d: Path) -> dict[str, Any]:
        f = d / "_meta.json"
        if not f.exists():
            return {}
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _read_collection_info(d: Path) -> dict[str, Any]:
        f = d / "_collection.json"
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return {}

    # ----------------------------------------------------------------- Protocol
    def collections(self) -> list[dict[str, Any]]:
        self._scan()
        out = []
        with self._lock:
            for d in self._collection_dirs():
                info = self._read_collection_info(d)
                ids = self._by_collection.get(d.name, [])
                labels = [self._index[i].get("label", "") for i in ids]
                out.append({"id": d.name, "label": info.get("label", d.name), "kind": info.get("kind", "upload"),
                            "description": info.get("description", ""), "count": len(ids),
                            "ok": labels.count("ok"), "ng": labels.count("ng")})
        return out

    def list(self, collection: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        self._scan()
        with self._lock:
            if collection:
                if collection not in self._by_collection:
                    raise ServiceError("unknown-collection", f"No image collection '{collection}'.",
                                       "Pick a collection from the Library page.")
                ids = self._by_collection[collection]
            else:
                ids = [i for c in sorted(self._by_collection) for i in self._by_collection[c]]
            return [self._public(self._index[i]) for i in ids[: max(0, int(limit))]]

    def get(self, image_id: str) -> dict[str, Any]:
        self._scan()
        with self._lock:
            m = self._index.get(image_id)
            if m is None:
                self._scan(force=True)
                m = self._index.get(image_id)
            if m is None:
                raise ServiceError("unknown-image", f"Image {image_id} is not in the library.",
                                   "Refresh the Library page; the file may have been removed.")
            if "width" not in m:
                img = read_image(Path(m["path"]))
                m["height"], m["width"] = int(img.shape[0]), int(img.shape[1])
                m["channels"] = 1 if img.ndim == 2 else int(img.shape[2])
            return self._public(m)

    def path(self, image_id: str) -> Path:
        return Path(self.get(image_id)["path"])

    def load(self, image_id: str) -> np.ndarray:
        return read_image(self.path(image_id))

    def add(self, data: bytes, filename: str, collection: str, label: str = "", user: str = "") -> dict[str, Any]:
        if label not in LABELS:
            raise ServiceError("bad-label", f"Label must be ok, ng or empty, not '{label}'.")
        arr = np.frombuffer(data, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED) if arr.size else None
        if img is None:
            raise ServiceError("not-an-image", f"{filename} is not a readable image.", "Upload PNG, JPEG, BMP or TIFF.")
        coll = _SAFE.sub("-", collection.strip()) or "uploads"
        d = self.root / coll
        d.mkdir(parents=True, exist_ok=True)
        stem = _SAFE.sub("-", Path(filename).stem)[:60] or "image"
        ext = Path(filename).suffix.lower()
        if ext not in IMAGE_EXTS:
            ext = ".png"
        name = time.strftime("%Y%m%d_%H%M%S_") + stem + ext
        n = 1
        while (d / name).exists():
            n += 1
            name = time.strftime("%Y%m%d_%H%M%S_") + f"{stem}_{n}{ext}"
        (d / name).write_bytes(data)
        with self._lock:
            metas = self._read_meta(d)
            metas[name] = {"label": label, "source": "upload", "added_by": user,
                           "added_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
            _atomic_json(d / "_meta.json", metas)
            if not (d / "_collection.json").exists():
                _atomic_json(d / "_collection.json", {"label": coll, "kind": "upload", "description": "Uploaded images"})
        if self.audit:
            self.audit.log("library.add", user or "unknown", {"collection": coll, "file": name, "label": label})
        self._scan(force=True)
        return self.get(image_id(coll, name))

    def set_label(self, image_id: str, label: str, user: str) -> dict[str, Any]:
        if label not in LABELS:
            raise ServiceError("bad-label", f"Label must be ok, ng or empty, not '{label}'.")
        m = self.get(image_id)
        d = self.root / m["collection"]
        with self._lock:
            metas = self._read_meta(d)
            entry = metas.setdefault(m["filename"], {})
            old = entry.get("label", "")
            entry["label"] = label
            entry["labelled_by"] = user
            entry["labelled_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            _atomic_json(d / "_meta.json", metas)
        if self.audit:
            self.audit.log("library.label", user or "unknown", {"image": image_id, "from": old, "to": label})
        self._scan(force=True)
        return self.get(image_id)

    def delete(self, image_id: str, user: str) -> dict[str, Any]:
        """Remove one picture from the Library (lane TIDYA, QA3-A #7): the file is moved to <library>/_deleted/<collection>/
        with its label and notes, the entry leaves _meta.json, and the audit trail records library.delete. Pictures of
        read-only collections (legacy import, evidence, challenge) are refused. Whether a program still uses the
        picture is checked by the caller (the web route knows the programs)."""
        m = self.get(image_id)
        d = self.root / m["collection"]
        info = self._read_collection_info(d)
        if info.get("kind", "upload") in READ_ONLY_KINDS:
            raise ServiceError("read-only", f"'{info.get('label') or m['collection']}' is a read-only collection: "
                               "its pictures cannot be deleted.",
                               "Leave the picture as it is; clear its label if it should not be used.")
        src = Path(m["path"])
        dest_dir = self.root / DELETED_DIR / m["collection"]
        with self._lock:
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / src.name
            if dest.exists():
                dest = dest_dir / (time.strftime("%Y%m%d_%H%M%S_") + src.name)
            try:
                os.replace(src, dest)
            except OSError as exc:
                raise ServiceError("delete-failed", f"{src.name} could not be deleted: {exc.strerror or exc}.",
                                   "Close any program that has the picture open, then try again.") from exc
            metas = self._read_meta(d)
            entry = metas.pop(m["filename"], {})
            _atomic_json(d / "_meta.json", metas)
            kept = self._read_meta(dest_dir)
            kept[dest.name] = {**entry, "deleted_by": user, "deleted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                               "collection": m["collection"], "filename": m["filename"]}
            _atomic_json(dest_dir / "_meta.json", kept)
        if self.audit:
            self.audit.log("library.delete", user or "unknown", {"image": image_id, "collection": m["collection"],
                                                                 "file": m["filename"], "label": m.get("label", ""),
                                                                 "kept_at": str(dest)})
        self._scan(force=True)
        return {"id": image_id, "collection": m["collection"], "filename": m["filename"], "kept_at": str(dest)}

    # ----------------------------------------------------------------- helpers
    def ensure_collection(self, name: str, label: str, kind: str, description: str = "") -> Path:
        d = self.root / name
        d.mkdir(parents=True, exist_ok=True)
        _atomic_json(d / "_collection.json", {"label": label, "kind": kind, "description": description})
        return d

    def write_meta(self, collection: str, entries: dict[str, dict[str, Any]]) -> None:
        d = self.root / collection
        with self._lock:
            metas = self._read_meta(d)
            for k, v in entries.items():
                metas.setdefault(k, {}).update(v)
            _atomic_json(d / "_meta.json", metas)
        self._scan(force=True)

    def ids(self, collection: str, label: str | None = None) -> list[str]:
        return [m["id"] for m in self.list(collection, limit=100000) if label is None or m.get("label") == label]

    @staticmethod
    def _public(m: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in m.items()}
