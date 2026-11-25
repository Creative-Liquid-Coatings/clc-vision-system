"""Split PTZ cameras: pictures from one camera, pan/tilt/zoom/focus from another device (2026-11-25, lane PTZREAL).

Why: the picture and the motors of a PTZ camera do not always come through the same door.
- A USB PTZ camera whose video is held by another program (or relayed over the network) still answers its DirectShow
  camera controls (Pan/Tilt/Zoom/Focus) from this process: pictures from the relay, motors from DirectShow.
- IP cameras whose video is RTSP/HTTP while their head is driven separately (VISCA over serial, a USB head).

Configuration, per picture camera: <data_dir>/ptz/links.json
    {"<picture serial>": {"controls": "<control serial or DirectShow device path>",
                          "via": "dshow" | "visca" | "camera",       # default: dshow
                          "settle_s": 0.35,      # only frames taken this long after a move command count
                          "latency_s": 0.25,     # how old a picture source's frame is when it arrives
                          "port": "COM6", "baud": 9600, "address": 1}}      # via visca only
- dshow:  the control serial is a USB camera of the fleet (its DirectShow path is looked up), or a device path itself.
- visca:  a VISCA head on a serial port (clcvision.ptz.visca); the control serial is only a label.
- camera: the controls() / apply_profile() of another fleet camera (a camera that can move but whose picture is not
          the one we want).

Fresh-frame rule (SplitBackend.grab): after a move command, a frame counts only when it was taken at least settle_s
after the command; taken = the frame's own capture time minus its age (frame.meta "age_s" / "frame_age_s" when the
source knows it, else latency_s), or the arrival time minus latency_s when the frame has no wall-clock timestamp.
A frame identical to the previous one (a relay serving the same picture twice) never counts as new: two identical
frames would look "still" to the settle detection while the camera still moves.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from ..acquisition.base import Frame, FrameStatus
from .control import AXES, GRAB_TIMEOUT_MS, FeaturePtz, PtzError, usable

log = logging.getLogger(__name__)

LINKS_FILE = "links.json"
DEFAULT_SETTLE_S = 0.35
DEFAULT_LATENCY_S = 0.25
MAX_FRESH_WAIT_S = 8.0
MOTION_FEATURES = frozenset({"Pan", "Tilt", "Zoom", "Focus", "FocusAuto"})
CONTROL_NAMES = frozenset(AXES.values())
_WALL_SLACK_S = 3600.0          # a frame timestamp within an hour of now is taken as wall-clock time


# ------------------------------------------------------------------------------------------------ configuration
def load_links(folder: Path) -> dict[str, dict[str, Any]]:
    """data_dir/ptz/links.json -> {picture serial: link}; an unreadable file counts as empty (and is logged)."""
    path = Path(folder) / LINKS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        log.warning("unreadable %s", path)
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for serial, link in data.items():
        if isinstance(link, str):
            link = {"controls": link}
        if isinstance(link, dict) and (link.get("controls") or link.get("path") or link.get("port")):
            out[str(serial)] = dict(link)
    return out


def link_for(folder: Path, serial: str) -> dict[str, Any] | None:
    return load_links(folder).get(serial)


def save_link(folder: Path, picture_serial: str, link: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Add, replace (link) or remove (None) one link; keeps the others. Returns the new table."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    links = load_links(folder)
    if link is None:
        links.pop(picture_serial, None)
    else:
        links[picture_serial] = dict(link)
    path = folder / LINKS_FILE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(links, indent=1), encoding="utf-8")
    tmp.replace(path)
    return links


# ------------------------------------------------------------------------------------------------ controls
class DshowControls:
    """Pan/Tilt/Zoom/Focus of a DirectShow video device by its device path (works while another program streams it).

    Coarse position echo (measured on the ValueHD HD Camera, 2026-11-25): the Pan/Tilt read-back is not the live motor
    position but the commanded value rounded to the camera's internal 5/3-degree grid (Pan -21 reads back -20, -23 reads
    -22), while the picture shows that the head really goes to every commanded unit (25.7 px per unit, linear). A
    read-back that still equals the echo of our own last command therefore means "where we sent it": read() reports
    the commanded value (and the raw report as "reported"); any other read-back (someone else moved it) is reported as
    is. Zoom and Focus read back live and are passed through.
    """

    ECHO_AXES = ("Pan", "Tilt")

    def __init__(self, path: str, *, api: Any = None) -> None:
        self.path = path
        self._api = api
        self._lock = threading.Lock()
        self._echo: dict[str, tuple[float, float]] = {}       # axis -> (commanded, reported right after)

    @property
    def api(self) -> Any:
        if self._api is None:
            from ..acquisition import dshow
            self._api = dshow
        return self._api

    def read(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            ctl = self.api.get_controls(self.path)
            if not ctl:
                raise PtzError("the camera that moves this picture was not found (unplugged, or another USB port?)")
            out = {k: dict(v) for k, v in ctl.items() if k in CONTROL_NAMES}
            for axis in self.ECHO_AXES:
                c, echo = out.get(axis), self._echo.get(axis)
                if not c or echo is None or c.get("value") is None:
                    continue
                if float(c["value"]) == echo[1]:
                    c["reported"], c["value"] = c["value"], echo[0]
                else:
                    self._echo.pop(axis, None)          # moved by someone else: believe the camera
        return out

    def write(self, features: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            back = self.api.set_controls(self.path, dict(features)) or {}
            for axis in self.ECHO_AXES:
                if axis in features and (back.get(axis) or {}).get("value") is not None:
                    self._echo[axis] = (float(features[axis]), float(back[axis]["value"]))
        return {k: (self._echo[k][0] if k in self._echo and k in features else v.get("value"))
                for k, v in back.items() if k in CONTROL_NAMES}


class CameraControls:
    """The controls of another fleet camera (borrow() -> context manager yielding its open handle)."""

    def __init__(self, borrow: Callable[[], Any]) -> None:
        from .control import HandleBackend
        self._backend = HandleBackend(borrow)

    def read(self) -> dict[str, dict[str, Any]]:
        return self._backend.read()

    def write(self, features: dict[str, Any]) -> dict[str, Any]:
        return self._backend.write(features)


# ------------------------------------------------------------------------------------------------ backend
def _signature(img: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(img[::17, ::13]).copy()


class SplitBackend:
    """A control Backend (clcvision.ptz.control) whose read/write go to 'controls' and grab to 'grab_fn'."""

    def __init__(self, controls: Any, grab_fn: Callable[[int], Frame], *, settle_s: float = DEFAULT_SETTLE_S,
                 latency_s: float = DEFAULT_LATENCY_S, max_wait_s: float = MAX_FRESH_WAIT_S,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep) -> None:
        self.controls = controls
        self._grab = grab_fn
        self.settle_s = max(0.0, float(settle_s))
        self.latency_s = max(0.0, float(latency_s))
        self.max_wait_s = max(0.1, float(max_wait_s))
        self._clock = clock
        self._sleep = sleep
        self._fresh_after = 0.0         # wall time: frames taken before it do not count
        self._last_sig: np.ndarray | None = None
        self.stats: dict[str, Any] = {"commands": 0, "grabs": 0, "stale": 0, "duplicate": 0, "timeouts": 0,
                                      "last_age_s": None}

    # -- Backend
    def read(self) -> dict[str, dict[str, Any]]:
        return self.controls.read()

    def write(self, features: dict[str, Any]) -> dict[str, Any]:
        t = self._clock()
        out = self.controls.write(features)
        if MOTION_FEATURES & set(features):
            self.stats["commands"] += 1
            self._fresh_after = max(self._fresh_after, t + self.settle_s)
        return out

    def taken_at(self, frame: Frame, received: float) -> tuple[float, float]:
        """(when the frame was taken, its age at arrival), wall-clock seconds."""
        meta = getattr(frame, "meta", None) or {}
        age = meta.get("age_s", meta.get("frame_age_s"))
        try:
            age = float(age) if age is not None else None
        except (TypeError, ValueError):
            age = None
        ts = float(getattr(frame, "timestamp_ns", 0) or 0) / 1e9
        if meta.get("captured_s") is not None:
            taken = float(meta["captured_s"])
        elif ts and abs(ts - received) < _WALL_SLACK_S and ts <= received + 1.0:
            taken = ts - (age if age is not None else self.latency_s)
        else:
            taken = received - (age if age is not None else self.latency_s)
        return taken, received - taken

    def grab(self, timeout_ms: int = GRAB_TIMEOUT_MS) -> Frame:
        """The next frame taken after the settle time of the last command (and not a repeat of the previous one)."""
        start = self._clock()
        need = self._fresh_after
        wait_s = max(self.max_wait_s, timeout_ms / 1000.0 + max(0.0, need - start))
        last: Frame | None = None
        while True:
            frame = self._grab(timeout_ms)
            received = self._clock()
            self.stats["grabs"] += 1
            if not usable(frame):
                return frame
            last = frame
            taken, age = self.taken_at(frame, received)
            sig = _signature(frame.image)
            if taken < need:
                self.stats["stale"] += 1
            elif self._last_sig is not None and sig.shape == self._last_sig.shape and np.array_equal(sig, self._last_sig):
                self.stats["duplicate"] += 1
            else:
                self._last_sig = sig
                self.stats["last_age_s"] = round(age, 3)
                meta = dict(getattr(frame, "meta", None) or {})
                meta["split"] = {"taken_s": round(taken, 3), "age_s": round(age, 3),
                                 "after_command_s": round(taken - (need - self.settle_s), 3) if need else None}
                frame.meta = meta
                return frame
            if self._clock() - start > wait_s:
                self.stats["timeouts"] += 1
                meta = dict(getattr(last, "meta", None) or {})
                meta["error"] = (f"no new picture taken after the camera moved (waited {wait_s:.1f} s): the picture "
                                 "source may have stopped")
                return Frame(image=last.image, frame_id=getattr(last, "frame_id", 0),
                             timestamp_ns=getattr(last, "timestamp_ns", 0),
                             camera_serial=getattr(last, "camera_serial", ""), status=FrameStatus.TIMEOUT, meta=meta)
            self._sleep(0.02)


# ------------------------------------------------------------------------------------------------ service glue
def _control_path(svc: Any, link: dict[str, Any]) -> str:
    if link.get("path"):
        return str(link["path"])
    ctl = str(link.get("controls") or "")
    if ctl.startswith("\\\\?\\") or ctl.lower().startswith("usb#") or ctl.startswith("dshow-index-"):
        return ctl
    for rec in svc.records():
        if rec["serial"] == ctl:
            path = (rec.get("identity") or {}).get("interface") or ""
            if path:
                return str(path)
    raise PtzError(f"camera {ctl} (the one that moves this picture) is not known on this station: find cameras "
                   "first, or give its device path in ptz/links.json")


def make_controls(svc: Any, link: dict[str, Any]) -> Any:
    via = str(link.get("via") or "dshow").lower()
    if via == "dshow":
        return DshowControls(_control_path(svc, link))
    if via == "visca":
        from .visca import ViscaBackend, ViscaCamera, WinSerial
        port = WinSerial(str(link["port"]), int(link.get("baud", 9600)))
        return ViscaBackend(ViscaCamera(port, int(link.get("address", 1))), lambda timeout_ms: None,
                            ranges=link.get("ranges"), pan_speed=int(link.get("pan_speed", 16)),
                            tilt_speed=int(link.get("tilt_speed", 16)))
    if via == "camera":
        ctl = str(link.get("controls") or "")
        return CameraControls(lambda: svc.borrow(ctl))
    raise PtzError(f"unknown link type {via!r} in ptz/links.json (use dshow, visca or camera)")


def split_control(svc: Any, serial: str, link: dict[str, Any]) -> FeaturePtz:
    """The FeaturePtz of a linked picture camera: pictures through the fleet, motors through the link."""
    controls = make_controls(svc, link)

    def grab(timeout_ms: int) -> Frame:
        with svc.borrow(serial) as h:
            return h.grab(timeout_ms)
    backend = SplitBackend(controls, grab, settle_s=float(link.get("settle_s", DEFAULT_SETTLE_S)),
                           latency_s=float(link.get("latency_s", DEFAULT_LATENCY_S)))
    if not any(c and float(c.get("max", 0)) > float(c.get("min", 0)) for c in backend.read().values()):
        raise PtzError(f"the linked device of camera {serial} has no pan, tilt or zoom")
    return FeaturePtz(serial, backend)


def describe(svc: Any, serial: str) -> str:
    """Words naming the device that moves a linked camera (for the known-camera defaults); '' when not linked."""
    link = link_for(svc.folder, serial)
    if not link:
        return ""
    ctl = str(link.get("controls") or "")
    rec = next((r for r in svc.records() if r["serial"] == ctl), None) if ctl else None
    name = ((rec or {}).get("details") or {}).get("name") or (rec or {}).get("model") or ""
    return f"{name} {ctl} {link.get('path') or ''}".strip()


def control_serial(folder: Path, serial: str) -> str | None:
    link = link_for(folder, serial)
    return str(link.get("controls")) if link and link.get("controls") else None
