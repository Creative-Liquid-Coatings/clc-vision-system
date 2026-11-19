"""Helpers shared by the acquisition drivers and the camera fleet.

Why a shared module: every driver must fail closed in the same way (an empty image plus a non-OK status
instead of an exception escaping a production loop), hash read-back settings identically, compare
read-back values with the same tolerance rules, load image files safely on Windows, and run potentially
hanging vendor calls (DirectShow probes, GenTL enumeration) under a hard wall-clock limit.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

import cv2
import numpy as np

from .base import Frame, FrameStatus

T = TypeVar("T")

IMAGE_SUFFIXES: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".bmp")
"""File types the replay driver serves (lossless PNG/BMP preferred; JPEG accepted for legacy images)."""

REL_TOLERANCE = 0.005
"""Default relative tolerance (0.5 %) for numeric read-back checks; cameras round to their own increments."""


class CameraNotFoundError(LookupError):
    """The requested serial is not present on this driver right now (unplugged, swapped or never seen)."""


class CameraUnavailableError(RuntimeError):
    """The camera is present but cannot be used (opened by another process, driver not ready...)."""


def settings_digest(values: Mapping[str, Any]) -> str:
    """SHA-256 of a canonical JSON form of read-back settings.

    Sorted keys and compact separators make the hash independent of dict order, so the same camera
    state always yields the same digest (lane 14 section 2.6.4: settings checksum and diff).
    """
    blob = json.dumps(dict(values), sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def empty_image() -> np.ndarray:
    """The zero-size image carried by failed frames (tools treat it as 'no image', never as a dark part)."""
    return np.zeros((0, 0), np.uint8)


def failed_frame(serial: str, status: FrameStatus, error: str, *, frame_id: int = -1, code: str = "",
                 action: str = "", settings_hash: str | None = None, **meta: Any) -> Frame:
    """A fail-closed frame: zero-size image, non-OK status and the reason in meta.

    Used instead of raising inside acquisition loops so a single camera problem becomes an explicit,
    reportable NOT_EVALUATED/NG result rather than a crashed trigger handler.
    """
    if status in (FrameStatus.OK, FrameStatus.NON_PRODUCTION):
        raise ValueError("a failed frame needs a failure status")
    details: dict[str, Any] = {"error": error}
    if code:
        details["code"] = code
    if action:
        details["action"] = action
    details.update(meta)
    return Frame(image=empty_image(), frame_id=frame_id, timestamp_ns=time.time_ns(), camera_serial=serial,
                 status=status, settings_hash=settings_hash, meta=details)


def normalise_image(img: np.ndarray) -> np.ndarray:
    """Coerce a decoded image into the frame contract: BGR uint8, mono uint8 or mono uint16.

    BGRA loses its alpha channel, 16-bit colour is reduced to 8-bit (tools only accept 8-bit colour),
    single-channel 3-D arrays are squeezed. Anything else (float, 32-bit) is rejected rather than guessed.
    """
    if img.ndim == 3 and img.shape[2] == 1:
        img = img[:, :, 0]
    if img.ndim == 2:
        if img.dtype in (np.uint8, np.uint16):
            return np.ascontiguousarray(img)
        raise ValueError(f"unsupported mono image dtype {img.dtype}")
    if img.ndim == 3 and img.shape[2] in (3, 4):
        if img.dtype == np.uint16:
            img = (img >> 8).astype(np.uint8)
        if img.dtype != np.uint8:
            raise ValueError(f"unsupported colour image dtype {img.dtype}")
        if img.shape[2] == 4:
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
        return np.ascontiguousarray(img)
    raise ValueError(f"unsupported image shape {img.shape}")


def read_image_file(path: Path) -> np.ndarray:
    """Load an image file (Unicode-safe on Windows, where cv2.imread fails on non-ASCII paths)."""
    data = np.fromfile(str(path), dtype=np.uint8)
    if data.size == 0:
        raise ValueError(f"empty image file: {path}")
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"cannot decode image file: {path}")
    return normalise_image(img)


def list_image_files(folder: Path) -> list[Path]:
    """Image files of a folder in case-insensitive name order (deterministic replay order)."""
    if not folder.is_dir():
        return []
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES]
    return sorted(files, key=lambda p: p.name.lower())


def values_match(requested: Any, actual: Any, *, rel_tol: float = REL_TOLERANCE, abs_tol: float = 0.0) -> bool:
    """Compare a requested setting with its read-back.

    Numbers match within max(rel_tol * |requested|, abs_tol) (abs_tol is the node increment, because a
    camera may legally round 1281 px to 1280 px). Booleans, strings and enum symbols must match exactly;
    mappings are compared key by key.
    """
    if actual is None:
        return requested is None
    if isinstance(requested, bool) or isinstance(actual, bool):
        return isinstance(requested, bool) and isinstance(actual, bool) and requested == actual
    if isinstance(requested, (int, float)) and isinstance(actual, (int, float)):
        if not (math.isfinite(float(requested)) and math.isfinite(float(actual))):
            return False
        tol = max(abs(float(requested)) * rel_tol, abs(abs_tol))
        return abs(float(actual) - float(requested)) <= tol + 1e-9
    if isinstance(requested, Mapping) and isinstance(actual, Mapping):
        return set(requested) <= set(actual) and all(
            values_match(v, actual[k], rel_tol=rel_tol, abs_tol=abs_tol) for k, v in requested.items())
    return requested == actual


class TimedCall:
    """Run a callable on a daemon thread and stop waiting after a deadline.

    Why: vendor enumerations (DirectShow, GenTL producers) can block for many seconds or hang outright.
    Python cannot kill a thread, so a late call keeps running in the background; the busy flag lets callers
    avoid piling a second probe up behind a stuck one, and late results are simply discarded.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def run(self, fn: Callable[[], T], timeout_s: float) -> T:
        """Return fn() or raise TimeoutError after timeout_s; exceptions raised by fn propagate."""
        box: dict[str, Any] = {}

        def target() -> None:
            try:
                box["value"] = fn()
            except BaseException as exc:  # noqa: BLE001 - re-raised in the caller's thread
                box["error"] = exc

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise TimeoutError(f"{self._name}: previous call is still running")
            thread = threading.Thread(target=target, name=f"clcv-{self._name}", daemon=True)
            self._thread = thread
            thread.start()
        thread.join(max(0.0, timeout_s))
        if thread.is_alive():
            raise TimeoutError(f"{self._name}: no answer within {timeout_s:.1f} s")
        if "error" in box:
            raise box["error"]
        return box["value"]
