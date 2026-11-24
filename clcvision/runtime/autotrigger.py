"""Automatic trigger for Test mode (night of 2026-11-23): the station watches its camera between inspections and
inspects once when a part has been put in the holder and is still; the next part is inspected after this one has been
taken away, or as soon as the picture shows another part than the one inspected (parts swapped during an inspection).
A picture of the empty holder, taught once per camera, tells "part" from "no part".

Keyence calls this an internal trigger with presence detection. Rules:
* Test mode only: every automatic inspection is a TEST result (trigger(test=True)) and never releases a part. In
  Production the PLC triggers; switching to Production stops it.
* Off after every restart of the station software (an operator switches it on).
* A look never blocks a manual or PLC trigger: it grabs through the camera's own lock, not the station's trigger lock,
  and skips while an inspection runs. The inspection goes through the station's normal trigger.
* Pictures are compared as brightness ratios (log domain) after removing the overall exposure difference; pixels that
  are blown out only because the exposure changed are ignored. The white and the black program may write exposures
  several times apart (lane REVIEW R6).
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
DARK = 12.0              # grey levels: darker pixels say little about brightness ratios
CLIP = 250.0             # grey levels: blown out
LOG_LEVEL = 0.47         # a pixel changed when its brightness ratio moved by more than 1.6x (log 1.6)
PRESENT_SHARE = 0.04     # share of changed pixels against the empty holder: a part is there
REMOVED_SHARE = 0.02     # ... at most this share: the holder is empty again
STILL_SHARE = 0.006      # share of pixels changed between two looks: still
NEW_PART_SHARE = 0.008   # share changed against the picture inspected last: another part (or the part re-seated)
SETTLE_S = 0.6           # still for this long before the inspection
REMOVED_S = 0.3          # empty for this long before the next part counts
PERIOD_S = 0.2           # one look every 200 ms between inspections
NO_PICTURE_LOOKS = 5     # this many looks without a picture: shown as a camera problem
USER = "auto-trigger"
REFERENCE_FILE = "empty-holder.png"


def _pack(raw: np.ndarray) -> np.ndarray:
    raw = raw.astype(np.float32)
    return np.dstack([raw, np.log(raw + 8.0)])


def small_view(image: np.ndarray) -> np.ndarray:
    """The reduced grey picture as [grey, log(grey + 8)] (float32, SMALL_W wide)."""
    g = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if g.dtype != np.uint8:
        g = cv2.convertScaleAbs(g, alpha=255.0 / max(1.0, float(g.max())))
    h, w = g.shape[:2]
    s = cv2.resize(g, (SMALL_W, max(1, int(round(SMALL_W * h / w)))), interpolation=cv2.INTER_AREA)
    return _pack(cv2.GaussianBlur(s, (3, 3), 0))


def changed_share(current: np.ndarray, reference: np.ndarray) -> float:
    """Share of pixels whose brightness ratio to the reference moved by more than LOG_LEVEL once the overall exposure
    difference (the median log ratio of well-exposed pixels) is taken out. A pixel blown out in one picture where
    the other picture, at this exposure difference, would be blown out too is not counted. 1.0 when the sizes
    differ."""
    if current.shape != reference.shape or current.ndim != 3:
        return 1.0
    rc, rr = current[..., 0], reference[..., 0]
    d = current[..., 1] - reference[..., 1]
    good = (rc > DARK) & (rr > DARK) & (rc < CLIP) & (rr < CLIP)
    offset = float(np.median(d[good])) if int(good.sum()) > 0.2 * d.size else 0.0
    gain = float(np.exp(offset))
    clipped_by_exposure = (((rc >= CLIP) & ((rr + 8.0) * gain - 8.0 >= CLIP * 0.9))
                           | ((rr >= CLIP) & ((rc + 8.0) / gain - 8.0 >= CLIP * 0.9)))
    changed = (np.abs(d - offset) > LOG_LEVEL) & ~clipped_by_exposure
    return float(changed.mean())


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
        self._inspected: np.ndarray | None = None

    def reset(self) -> None:
        self.state = "no_reference" if self.reference is None else "empty"
        self._prev = self._since = self._inspected = None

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
                self.state, self._since, self._inspected = "waiting_removal", None, small
                return True
            return False
        if self.state == "waiting_removal":
            if share <= REMOVED_SHARE:
                if self._since is None:
                    self._since = now
                elif now - self._since >= REMOVED_S:
                    self.state, self._since = "empty", None
                return False
            self._since = None
            if self._inspected is not None and changed_share(small, self._inspected) > NEW_PART_SHARE:
                # another part than the one inspected (swapped during the inspection, or re-seated): inspect it
                # once it is still (lane REVIEW R1)
                self.state = "settling"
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
        self._lock = threading.Lock()                  # the fields below
        self._tick_lock = threading.Lock()             # one look at a time, also across an old and a new thread
        self._enabled = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._override: str | None = None              # inspecting / error, shown instead of the watcher's state
        self._message = ""
        self._inspections = 0
        self._no_picture = 0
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
            self._override = None
            self._no_picture = 0
            if enabled:
                self._message = ""
                self._watch.reset()
        if changed:
            self._audit("station.auto_trigger", user, {"enabled": bool(enabled)})
        if enabled:
            self._start()
        else:
            self._stop.set()
        self._emit()
        return self.status()

    def pause(self, why: str) -> None:
        """Switch off without an error (mode change, camera change, shutdown)."""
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
        with self._tick_lock:
            image, camera = self._grab()
        if image is None:
            raise ServiceError("auto-trigger-busy", "No picture: an inspection is running or the camera gave none.",
                               "Wait for the inspection to finish, check the camera, then try again.")
        small = small_view(image)
        meta = {"taught_at": self._now_iso(), "by": user, "camera": camera,
                "size": [int(small.shape[1]), int(small.shape[0])]}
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
        with self._tick_lock:
            return self._tick()

    def _tick(self) -> bool:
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
            image, camera = self._grab()
        except Exception as exc:  # noqa: BLE001 - shown on the Run screen, the loop goes on
            self._no_picture_seen(f"No picture from the camera: {exc}")
            return False
        if image is None:
            self._no_picture_seen("No picture from the camera: check the cable and the Cameras page.")
            return False
        taught = self._meta.get("camera")
        if taught and camera and camera != taught:
            self.pause("the camera changed; take the part out and teach the empty holder again")
            return False
        with self._lock:
            recovered = self._override == "error"
            self._no_picture = 0
            if recovered:
                self._override, self._message = None, ""
            before = self._watch.state
            fire = self._watch.step(small_view(image), self._clock())
            after = self._watch.state
        if fire:
            if st.mode != "test":                      # switched while this look ran (lane REVIEW R3)
                self.pause("the station is in Production mode (the PLC triggers)")
                return False
            self._fire()
            return True
        if after != before or recovered:
            self._emit()
        return False

    def _no_picture_seen(self, why: str) -> None:
        with self._lock:
            self._no_picture += 1
            show = self._no_picture >= NO_PICTURE_LOOKS and self._override != "error"
            if show:
                self._override, self._message = "error", why
        if show:
            self._emit()

    def _loop(self, stop: threading.Event) -> None:
        while not stop.wait(self._period):
            with self._lock:
                if not self._enabled or stop is not self._stop:
                    break
            try:
                with self._tick_lock:
                    if stop.is_set():
                        break
                    self._tick()
            except Exception:  # noqa: BLE001 - never let the watcher die silently
                log.exception("automatic trigger look failed")

    def _start(self) -> None:
        with self._lock:
            t = self._thread
            if t is not None and t.is_alive() and not self._stop.is_set():
                return
            # a thread asked to stop may still be inside a look: it ends on its own event; this one watches on
            # (lane REVIEW R5: off and on during a look left it ON with nothing watching)
            self._stop = threading.Event()
            stop = self._stop
            self._thread = threading.Thread(target=self._loop, args=(stop,), name="clcv-auto-trigger", daemon=True)
            self._thread.start()

    def _fire(self) -> None:
        with self._lock:
            self._override = "inspecting"
        self._emit()
        try:
            self._station.trigger(source="auto", user=USER, test=True)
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
        """One picture from the watched role. The fleet serialises grabs per camera, so a manual or PLC trigger is
        never refused because the watcher is looking (lane REVIEW R4)."""
        st = self._station
        role = st.watch_role() if hasattr(st, "watch_role") else "main"
        frame = st._fleet.grab(st.station_id, role, timeout_ms=3000)
        image = getattr(frame, "image", None)
        camera = str(getattr(frame, "camera_serial", "") or "") or None
        if not isinstance(image, np.ndarray) or image.size == 0:
            return None, camera
        return image, camera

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
            raw = cv2.imread(str(self._dir / REFERENCE_FILE), cv2.IMREAD_GRAYSCALE)
            meta_file = self._dir / "empty-holder.json"
            self._meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
        except Exception:  # noqa: BLE001
            log.warning("could not read the empty-holder reference", exc_info=True)
            return None
        return _pack(raw) if raw is not None and raw.size else None

    def _save_reference(self, small: np.ndarray, meta: dict[str, Any]) -> None:
        if self._dir is None:
            return
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(self._dir / REFERENCE_FILE), np.clip(small[..., 0], 0, 255).astype(np.uint8))
            (self._dir / "empty-holder.json").write_text(json.dumps(meta), encoding="utf-8")
        except Exception:  # noqa: BLE001
            log.warning("could not save the empty-holder reference", exc_info=True)
