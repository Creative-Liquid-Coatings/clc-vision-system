"""Automatic trigger for Test mode (night of 2026-11-23): the station watches its camera between inspections and
inspects once when a part has been put in the holder and is still; the next part is inspected after this one has been
taken away. A picture of the empty holder, taught once per camera, tells "part" from "no part".

Keyence calls this an internal trigger with presence detection. Rules:
* Test mode only: results are TEST and never release a part. In Production the PLC triggers; switching to Production
  stops it.
* Off after every restart of the station software (an operator switches it on).
* Never two inspections at once: a look is skipped while an inspection runs, and the inspection itself goes through the
  station's normal trigger (busy lock, readiness, evidence).
* Pictures are compared after normalising brightness and contrast, so a program change that writes another exposure
  (white and black parts) does not look like a part arriving.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from .services import ServiceError

log = logging.getLogger(__name__)

SMALL_W = 160            # the watched picture is reduced to this width
DIFF_LEVEL = 28          # normalised grey levels: a pixel counts as changed above this difference
PRESENT_SHARE = 0.04     # share of changed pixels against the empty holder: a part is there
REMOVED_SHARE = 0.02     # ... at most this share: the holder is empty again
STILL_SHARE = 0.006      # share of pixels changed between two looks: still
SETTLE_S = 0.6           # still for this long before the inspection
REMOVED_S = 0.3          # empty for this long before the next part counts
PERIOD_S = 0.2           # one look every 200 ms between inspections
USER = "auto-trigger"
REFERENCE_FILE = "empty-holder.png"


def small_view(image: np.ndarray) -> np.ndarray:
    """A reduced grey picture with normalised brightness and contrast (mean 128, spread 40)."""
    g = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if g.dtype != np.uint8:
        g = cv2.convertScaleAbs(g, alpha=255.0 / max(1.0, float(g.max())))
    h, w = g.shape[:2]
    s = cv2.resize(g, (SMALL_W, max(1, int(round(SMALL_W * h / w)))), interpolation=cv2.INTER_AREA)
    s = cv2.GaussianBlur(s, (3, 3), 0).astype(np.float32)
    s = (s - float(s.mean())) / (float(s.std()) + 1.0) * 40.0 + 128.0
    return np.clip(s, 0, 255).astype(np.uint8)


def changed_share(a: np.ndarray, b: np.ndarray) -> float:
    """Share of pixels that differ by more than DIFF_LEVEL (1.0 when the pictures do not match in size)."""
    if a.shape != b.shape:
        return 1.0
    return float((cv2.absdiff(a, b) > DIFF_LEVEL).mean())


class Watcher:
    """The decision without threads or cameras: step() takes one reduced picture and its time (seconds) and answers
    True exactly once per part, when it has been still for SETTLE_S. States: no_reference, empty, settling,
    waiting_removal."""

    def __init__(self, reference: np.ndarray | None = None) -> None:
        self.reference = reference
        self.state = "no_reference" if reference is None else "empty"
        self.last_share: float | None = None
        self._prev: np.ndarray | None = None
        self._since: float | None = None

    def step(self, small: np.ndarray, now: float) -> bool:
        if self.reference is None:
            self.state = "no_reference"
            return False
        share = changed_share(small, self.reference)
        self.last_share = share
        prev, self._prev = self._prev, small
        if self.state == "empty":
            if share > PRESENT_SHARE:
                self.state, self._since = "settling", None
            return False
        if self.state == "settling":
            if share <= REMOVED_SHARE:                 # taken away again before it was still
                self.state, self._since = "empty", None
                return False
            if prev is None or changed_share(small, prev) > STILL_SHARE:
                self._since = None                     # still moving (hands, the part sliding into place)
                return False
            if self._since is None:
                self._since = now
                return False
            if now - self._since >= SETTLE_S:
                self.state, self._since = "waiting_removal", None
                return True
            return False
        if self.state == "waiting_removal":
            if share <= REMOVED_SHARE:
                if self._since is None:
                    self._since = now
                elif now - self._since >= REMOVED_S:
                    self.state, self._since = "empty", None
            else:
                self._since = None
            return False
        return False


class AutoTrigger:
    """The watching thread around a Watcher, wired to the station (see the module notes)."""

    def __init__(self, station: Any, data_dir: Path | None = None, *, clock: Callable[[], float] = time.monotonic,
                 period_s: float = PERIOD_S) -> None:
        self._station = station
        self._dir = Path(data_dir) / "auto_trigger" if data_dir is not None else None
        self._clock = clock
        self._period = period_s
        self._lock = threading.Lock()
        self._enabled = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._override: str | None = None             # inspecting / error, shown instead of the watcher's state
        self._message = ""
        self._inspections = 0
        self._meta: dict[str, Any] = {}
        self._watch = Watcher(self._load_reference())

    # ------------------------------------------------------------------ status and switches
    def status(self) -> dict[str, Any]:
        with self._lock:
            state = "off" if not self._enabled else (self._override or self._watch.state)
            share = self._watch.last_share
            return {"available": True, "enabled": self._enabled, "state": state, "message": self._message,
                    "reference": bool(self._watch.reference is not None), "reference_at": self._meta.get("taught_at"),
                    "reference_camera": self._meta.get("camera"), "inspections": self._inspections,
                    "change": round(share, 4) if share is not None else None,
                    "settings": {"present_share": PRESENT_SHARE, "removed_share": REMOVED_SHARE,
                                 "still_share": STILL_SHARE, "settle_ms": int(SETTLE_S * 1000),
                                 "period_ms": int(self._period * 1000)}}

    def enable(self, enabled: bool, user: str) -> dict[str, Any]:
        if enabled:
            if self._station.mode != "test":
                raise ServiceError("auto-trigger-test-mode", "The automatic trigger works in Test mode only.",
                                   "Switch the station to Test mode; in Production the PLC triggers.")
            if self._watch.reference is None:
                raise ServiceError("auto-trigger-no-reference", "Teach the empty holder first.",
                                   "Take the part out of the holder, then press 'Teach empty holder'.")
            camera = self._camera()
            if self._meta.get("camera") and camera and camera != self._meta.get("camera"):
                raise ServiceError("auto-trigger-camera-changed", "The camera changed since the empty holder was "
                                   "taught.", "Take the part out of the holder and teach the empty holder again.")
        with self._lock:
            changed = self._enabled != bool(enabled)
            self._enabled = bool(enabled)
            self._message = "" if enabled else self._message
            self._override = None
            if enabled:
                self._watch.state = "empty" if self._watch.reference is not None else "no_reference"
                self._watch._prev, self._watch._since = None, None
        if changed:
            self._audit("station.auto_trigger", user, {"enabled": bool(enabled)})
        if enabled:
            self._start()
        else:
            self._stop.set()
        self._emit()
        return self.status()

    def pause(self, why: str) -> None:
        """Switch off without an error (mode change, shutdown)."""
        with self._lock:
            was = self._enabled
            self._enabled = False
            if was:
                self._message = f"Stopped: {why}."
        self._stop.set()
        if was:
            self._emit()

    def stop(self) -> None:
        self.pause("the station software stopped")
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    def teach_reference(self, user: str) -> dict[str, Any]:
        """Take one picture of the empty holder now and keep it as the reference."""
        image, camera = self._grab()
        if image is None:
            raise ServiceError("auto-trigger-busy", "No picture: an inspection is running or the camera gave none.",
                               "Wait for the inspection to finish, check the camera, then try again.")
        small = small_view(image)
        meta = {"taught_at": self._now_iso(), "by": user, "camera": camera, "size": [int(small.shape[1]),
                                                                                       int(small.shape[0])]}
        with self._lock:
            self._watch = Watcher(small)
            self._meta = meta
            self._message = ""
        self._save_reference(small, meta)
        self._audit("station.auto_trigger_reference", user, meta)
        self._emit()
        return self.status()

    # ------------------------------------------------------------------ the loop
    def tick(self) -> bool:
        """One look: grab, compare, maybe inspect. Returns True when an inspection was started (tests call this)."""
        st = self._station
        with self._lock:
            if not self._enabled:
                return False
        if st.mode != "test":
            self.pause("the station is in Production mode (the PLC triggers)")
            return False
        if getattr(st, "busy", False):
            return False
        try:
            image, _ = self._grab()
        except Exception as exc:  # noqa: BLE001 - shown on the Run screen, the loop goes on
            with self._lock:
                self._override, self._message = "error", f"No picture from the camera: {exc}"
            self._emit()
            return False
        if image is None:
            return False
        with self._lock:
            had_error = self._override == "error"
            self._override = None
            if had_error:
                self._message = ""
            before = self._watch.state
            fire = self._watch.step(small_view(image), self._clock())
            after = self._watch.state
        if fire:
            self._fire()
            return True
        if after != before or had_error:
            self._emit()
        return False

    def _loop(self) -> None:
        while not self._stop.wait(self._period):
            with self._lock:
                if not self._enabled:
                    break
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - never let the watcher die silently
                log.exception("automatic trigger look failed")

    def _start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="clcv-auto-trigger", daemon=True)
        self._thread.start()

    def _fire(self) -> None:
        with self._lock:
            self._override = "inspecting"
        self._emit()
        try:
            self._station.trigger(source="auto", user=USER)
            with self._lock:
                self._inspections += 1
                self._message = ""
        except ServiceError as exc:
            with self._lock:
                self._message = exc.message
        except Exception as exc:  # noqa: BLE001
            log.exception("automatic trigger inspection failed")
            with self._lock:
                self._message = f"Inspection failed: {type(exc).__name__}: {exc}"
        finally:
            with self._lock:
                self._override = None
            self._emit()

    # ------------------------------------------------------------------ station hooks
    def _grab(self) -> tuple[np.ndarray | None, str | None]:
        st = self._station
        lock = getattr(st, "_trigger_lock", None)
        if lock is not None and not lock.acquire(blocking=False):
            return None, None
        try:
            role = st.watch_role() if hasattr(st, "watch_role") else "main"
            frame = st._fleet.grab(st.station_id, role, timeout_ms=3000)
            image = getattr(frame, "image", None)
            camera = str(getattr(frame, "camera_serial", "") or "") or None
            if not isinstance(image, np.ndarray) or image.size == 0:
                return None, camera
            return image, camera
        finally:
            if lock is not None:
                lock.release()

    def _camera(self) -> str | None:
        try:
            role = self._station.watch_role() if hasattr(self._station, "watch_role") else "main"
            b = self._station._fleet.binding(self._station.station_id, role)
            return str(b.serial) if b is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _emit(self) -> None:
        emit = getattr(self._station, "_emit_status", None)
        if callable(emit):
            try:
                emit()
            except Exception:  # noqa: BLE001
                log.debug("status event failed", exc_info=True)

    def _audit(self, action: str, user: str, data: dict[str, Any]) -> None:
        audit = getattr(self._station, "_audit", None)
        if audit is not None:
            try:
                audit.log(action, user, data)
            except Exception:  # noqa: BLE001
                log.warning("audit of %s failed", action, exc_info=True)

    def _now_iso(self) -> str:
        clock = getattr(self._station, "_clock", None)
        try:
            return clock().isoformat(timespec="seconds") if callable(clock) else ""
        except Exception:  # noqa: BLE001
            return ""

    # ------------------------------------------------------------------ the reference on disk
    def _load_reference(self) -> np.ndarray | None:
        if self._dir is None:
            return None
        try:
            img = cv2.imread(str(self._dir / REFERENCE_FILE), cv2.IMREAD_GRAYSCALE)
            meta_file = self._dir / "empty-holder.json"
            self._meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
        except Exception:  # noqa: BLE001
            log.warning("could not read the empty-holder reference", exc_info=True)
            return None
        return img if img is not None and img.size else None

    def _save_reference(self, small: np.ndarray, meta: dict[str, Any]) -> None:
        if self._dir is None:
            return
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(self._dir / REFERENCE_FILE), small)
            (self._dir / "empty-holder.json").write_text(json.dumps(meta), encoding="utf-8")
        except Exception:  # noqa: BLE001
            log.warning("could not save the empty-holder reference", exc_info=True)
