"""Program-resource codecs and a small thread-safe cache for prepared tool models.

Program.resources is JSON (it is hashed into the program signature), so binary assets such as pattern
templates and golden-template references are stored as base64 PNG / NPZ. Decoding and preparing them
(pyramids, rotated templates) is expensive, so prepared objects are cached by content digest: a changed
resource can never reuse a stale model.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import threading
from collections import OrderedDict
from typing import Any, Callable, TypeVar

import cv2
import numpy as np

T = TypeVar("T")


def png_b64_encode(image: np.ndarray) -> str:
    ok, buf = cv2.imencode(".png", np.ascontiguousarray(image))
    if not ok:
        raise ValueError("PNG encoding failed")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def png_b64_decode(text: str, flags: int = cv2.IMREAD_UNCHANGED) -> np.ndarray:
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise ValueError(f"invalid base64: {exc}") from exc
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), flags)
    if image is None:
        raise ValueError("not a PNG image")
    return image


def npz_b64_encode(**arrays: np.ndarray) -> str:
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def npz_b64_decode(text: str) -> dict[str, np.ndarray]:
    try:
        raw = base64.b64decode(text, validate=True)
        with np.load(io.BytesIO(raw), allow_pickle=False) as data:
            return {k: data[k] for k in data.files}
    except Exception as exc:          # corrupt resource of any kind -> caller reports "not taught"
        raise ValueError(f"invalid NPZ resource: {exc}") from exc


def digest(*parts: Any) -> str:
    h = hashlib.sha1()
    for part in parts:
        h.update(repr(part).encode("utf-8") if not isinstance(part, str) else part.encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


class LruCache:
    """Bounded LRU with a lock: one camera worker per thread may run the same program concurrently."""

    def __init__(self, size: int = 32) -> None:
        self._size = size
        self._data: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()

    def get_or_create(self, key: str, factory: Callable[[], T]) -> T:
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
                return self._data[key]
        value = factory()                      # built outside the lock (may take tens of ms)
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._size:
                self._data.popitem(last=False)
        return value
