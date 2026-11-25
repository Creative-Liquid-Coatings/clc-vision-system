"""Evidence files: lossless PNG per camera role plus an overlay JPEG thumbnail.

Layout: <data_dir>/evidence/YYYY-MM-DD/<inspection id>_<role>.png and <inspection id>_<role>_ovl.jpg (local date,
because technicians look for "today's" images). The PNG is the record (lane 08 section 2.4.1: no lossy evidence);
the JPEG is only for the browser. Files are written to a temporary name and renamed, so a crash can never leave
a truncated PNG that looks like evidence. A failed PNG write raises: no evidence means no pass (fault 5002).
"""
from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

import cv2
import numpy as np

_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")
log = logging.getLogger(__name__)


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


class BackgroundEvidence:
    """Pictures written after the result is published (station setting "Save pictures after the result", lane SPEED2).

    The station publishes the verdict first and hands the pictures to this writer: one worker thread, a bounded queue
    (max_pending results waiting; a station whose disk falls behind waits at the next part instead of piling up
    pictures in memory), the PNGs of one result written side by side. A PNG that cannot be written calls
    on_failure(inspection_id, role, error) - the station raises the "picture not saved" fault - and never changes the
    published verdict. The overlay thumbnail stays a convenience (a failure is only logged), as in the direct mode.
    """

    def __init__(self, writer: EvidenceWriter, on_failure: Callable[[int, str, str], None], *,
                 max_pending: int = 4) -> None:
        self.writer = writer
        self.on_failure = on_failure
        self._queue: queue.Queue[tuple[int, date, dict[str, Any], Callable[[str, Any], Any] | None] | None] = \
            queue.Queue(maxsize=max(1, int(max_pending)))
        self._lock = threading.Lock()
        self._pending: dict[int, threading.Event] = {}
        self._thread: threading.Thread | None = None
        self._closed = False

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="evidence-after", daemon=True)
                self._thread.start()

    def submit(self, inspection_id: int, day: date, images: dict[str, Any],
               overlay: Callable[[str, Any], Any] | None = None, timeout_s: float | None = None) -> Path | None:
        """Queue the pictures of one result; waits while max_pending results are still being written.
        overlay(role, image) -> rendered overlay picture (or None). Returns None; raises queue.Full after timeout_s."""
        if self._closed:
            raise RuntimeError("the picture writer is closed")
        done = threading.Event()
        with self._lock:
            self._pending[int(inspection_id)] = done
        self._ensure_thread()
        try:
            self._queue.put((int(inspection_id), day, dict(images), overlay), timeout=timeout_s)
        except queue.Full:
            with self._lock:
                self._pending.pop(int(inspection_id), None)
            done.set()
            raise
        return None

    def pending(self) -> int:
        with self._lock:
            return sum(1 for e in self._pending.values() if not e.is_set())

    def wait_for(self, inspection_id: int, timeout_s: float = 5.0) -> bool:
        """True when the pictures of this result are written (or were never queued here)."""
        with self._lock:
            ev = self._pending.get(int(inspection_id))
        return True if ev is None else ev.wait(max(0.0, timeout_s))

    def flush(self, timeout_s: float = 30.0) -> bool:
        """Wait until every queued picture is written; False on timeout."""
        end = time.monotonic() + max(0.0, timeout_s)
        while True:
            with self._lock:
                waiting = [e for e in self._pending.values() if not e.is_set()]
            if not waiting:
                return True
            left = end - time.monotonic()
            if left <= 0:
                return False
            waiting[0].wait(min(left, 0.5))

    def close(self, timeout_s: float = 30.0) -> bool:
        ok = self.flush(timeout_s)
        self._closed = True
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            self._queue.put(None)
        return ok

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            iid, day, images, overlay = job
            try:
                self._write(iid, day, images, overlay)
            except Exception:  # noqa: BLE001 - the worker must survive anything
                log.exception("picture writer failed on inspection %s", iid)
            finally:
                with self._lock:
                    ev = self._pending.pop(iid, None)
                if ev is not None:
                    ev.set()

    def _write(self, iid: int, day: date, images: dict[str, Any], overlay: Callable[[str, Any], Any] | None) -> None:
        def save(role: str) -> Any:
            try:
                return self.writer.save_image(iid, role, images[role], day)
            except Exception as exc:  # noqa: BLE001 - reported per role below
                return exc
        roles = list(images)
        if len(roles) < 2:
            pngs = {role: save(role) for role in roles}
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(roles)), thread_name_prefix="evidence-after") as pool:
                pngs = dict(zip(roles, pool.map(save, roles)))
        for role in roles:
            png = pngs[role]
            if isinstance(png, BaseException):
                log.error("picture not saved for %s/%s: %s", iid, role, png)
                try:
                    self.on_failure(iid, role, f"{type(png).__name__}: {png}")
                except Exception:  # noqa: BLE001
                    log.exception("picture-not-saved report failed for %s/%s", iid, role)
                continue
            if overlay is not None:
                try:
                    self.writer.save_overlay(png, overlay(role, images[role]))
                except Exception:  # noqa: BLE001 - the thumbnail is a convenience, the PNG is the record
                    log.warning("overlay thumbnail failed for %s/%s", iid, role, exc_info=True)
