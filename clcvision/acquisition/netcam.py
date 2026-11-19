"""Network cameras over HTTP: snapshot URLs (one JPEG/PNG per GET) and MJPEG streams (multipart/x-mixed-replace).

Why: many IP cameras, phone apps and other vision programs publish their picture as an HTTP snapshot or MJPEG stream.
It also lets this app borrow the live view of a program that is holding a USB camera (Windows lets only one
program stream from a USB camera), for example the old app's /api/live-relay/frame, so setup can start before that
program is closed.

Development and trials only: the identity is the URL (serial "NET-" + 10 hex digits of its SHA-1, WEAK), nothing
proves which physical camera answers, latency depends on the network and the other program, and there are no
camera controls. production_allowed is False and frames are NON_PRODUCTION (accepted in Test mode).

Configured cameras: <data_dir>/fleet/network_cameras.json ([{"url", "name", "fps"}]) plus CLCV_NETCAMS
(URLs separated by ";"). An opened camera runs a reader thread; grab() returns a frame fetched after the call.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import cv2
import numpy as np

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, failed_frame, normalise_image, settings_digest

log = logging.getLogger(__name__)
DEFAULT_FPS = 5.0
PROBE_TIMEOUT_S = 2.5


def serial_for_url(url: str) -> str:
    return "NET-" + hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:10]


def _decode(data: bytes) -> np.ndarray | None:
    if not data:
        return None
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return img if img is not None and img.size else None


class NetCamHandle:
    """An opened network camera: a reader thread keeps the newest frame."""

    def __init__(self, identity: CameraIdentity, url: str, name: str, fps: float = DEFAULT_FPS) -> None:
        self.identity = identity
        self._url = url
        self._name = name
        self._period = 1.0 / max(0.2, min(float(fps or DEFAULT_FPS), 30.0))
        self._cond = threading.Condition()
        self._img: np.ndarray | None = None
        self._start_ns = 0          # when the GET that produced the newest frame started
        self._seq = 0
        self._starts = 0            # images begun (GETs started / MJPEG frames begun): see _begin()
        self._img_start = 0         # start index of the newest image
        self._error = ""
        self._closed = False
        self._content_type = ""
        self._applied: AppliedSettings | None = None
        self._thread = threading.Thread(target=self._reader, name=f"clcv-netcam-{identity.serial}", daemon=True)
        self._thread.start()

    @property
    def closed(self) -> bool:
        return self._closed

    def _publish(self, img: np.ndarray, started_ns: int, start_idx: int) -> None:
        with self._cond:
            self._img, self._start_ns, self._seq = img, started_ns, self._seq + 1
            self._img_start = start_idx
            self._error = ""
            self._cond.notify_all()

    def _begin(self) -> int:
        """Count the start of an image (a GET, or the first bytes of an MJPEG frame). grab() accepts only images
        begun after it was called. Counting instead of comparing timestamps: the wall clock can be coarse on
        Windows, and an image fetched within the same clock tick as the trigger must not pass as fresh."""
        with self._cond:
            self._starts += 1
            return self._starts

    def _reader(self) -> None:
        while not self._closed:
            started = time.time_ns()
            idx = self._begin()
            t0 = time.monotonic()
            try:
                with urllib.request.urlopen(self._url, timeout=5) as resp:
                    self._content_type = resp.headers.get("Content-Type", "")
                    if "multipart" in self._content_type.lower():
                        self._read_mjpeg(resp)
                        continue
                    img = _decode(resp.read())
                if img is None:
                    raise ValueError("response is not an image")
                self._publish(img, started, idx)
            except Exception as exc:  # noqa: BLE001 - keep trying; grab() reports the error
                with self._cond:
                    self._error = f"{type(exc).__name__}: {exc}"
                time.sleep(1.0)
                continue
            time.sleep(max(0.0, self._period - (time.monotonic() - t0)))

    def _read_mjpeg(self, resp: Any) -> None:
        buf = b""
        pending: int | None = None          # start index of the frame being received
        while not self._closed:
            chunk = resp.read(65536)
            if not chunk:
                return
            buf += chunk
            while True:
                a = buf.find(b"\xff\xd8")
                if a >= 0 and pending is None:
                    pending = self._begin()
                b = buf.find(b"\xff\xd9", a + 2) if a >= 0 else -1
                if a < 0 or b < 0:
                    if len(buf) > 8_000_000:
                        buf, pending = b"", None
                    break
                img = _decode(buf[a:b + 2])
                buf = buf[b + 2:]
                started, pending = pending, None
                if img is not None and started is not None:
                    self._publish(img, time.time_ns(), started)

    def _frame(self) -> Frame:
        h, w = self._img.shape[:2]
        return Frame(image=normalise_image(self._img.copy()), frame_id=self._seq, timestamp_ns=self._start_ns,
                     camera_serial=self.identity.serial, status=FrameStatus.NON_PRODUCTION,
                     settings_hash=self._applied.settings_sha256 if self._applied else None,
                     meta={"source": f"netcam:{self._name}", "url": self._url, "size": f"{w}x{h}", "defect": None})

    def grab(self, timeout_ms: int = 1000) -> Frame:
        if self._closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")
        deadline = time.monotonic() + max(0.2, timeout_ms / 1000.0)
        with self._cond:
            need = self._starts                 # an image begun after this point was taken after the trigger
            while not (self._img is not None and self._img_start > need):
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            if self._img is not None and self._img_start > need:
                return self._frame()
            error = self._error or f"no new image within {timeout_ms} ms"
        return failed_frame(self.identity.serial, FrameStatus.TIMEOUT, f"{self._name}: {error}", frame_id=self._seq,
                            code="netcam-timeout", action="Check that the URL answers in a browser and the network.")

    def latest(self, max_wait_ms: int = 3000) -> Frame | None:
        deadline = time.monotonic() + max_wait_ms / 1000.0
        with self._cond:
            while self._img is None and time.monotonic() < deadline:
                self._cond.wait(0.05)
            return self._frame() if self._img is not None else None

    def controls(self) -> dict[str, Any]:
        with self._cond:
            age = (time.time_ns() - self._start_ns) / 1e6 if self._img is not None else None
            size = None if self._img is None else {"width": int(self._img.shape[1]), "height": int(self._img.shape[0])}
            return {"device": self._name, "path": self._url, "modes": [], "format": size or {}, "controls": {},
                    "error": self._error, "frames": self._seq, "content_type": self._content_type,
                    "last_frame_age_ms": round(age, 1) if age is not None else None,
                    "note": "Network cameras have no adjustable settings here; set exposure on the camera itself."}

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        requested = dict(profile.features)
        read_back = {k: None for k in requested}
        self._applied = AppliedSettings(requested=requested, read_back=read_back,
                                        mismatches={k: (v, None) for k, v in requested.items()},
                                        settings_sha256=settings_digest(read_back))
        return self._applied

    def close(self) -> None:
        self._closed = True
        with self._cond:
            self._cond.notify_all()


class NetCamDriver:
    driver_id = "netcam"

    def __init__(self, config_path: Path | None = None) -> None:
        self._path = config_path
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ configuration
    def configured(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if self._path is not None and self._path.is_file():
            try:
                items = [dict(x) for x in json.loads(self._path.read_text(encoding="utf-8")) if x.get("url")]
            except Exception as exc:  # noqa: BLE001 - a broken file must not hide the other drivers
                log.error("network camera list %s unreadable: %s", self._path, exc)
        for url in filter(None, (u.strip() for u in os.environ.get("CLCV_NETCAMS", "").split(";"))):
            if not any(i["url"] == url for i in items):
                items.append({"url": url})
        for i in items:
            i.setdefault("name", _default_name(i["url"]))
            i.setdefault("fps", DEFAULT_FPS)
            i["serial"] = serial_for_url(i["url"])
        return items

    def add(self, url: str, name: str = "", fps: float = DEFAULT_FPS) -> dict[str, Any]:
        u = urlparse(url.strip())
        if u.scheme not in ("http", "https") or not u.netloc:
            raise ValueError("Enter a full http:// or https:// URL")
        if self._path is None:
            raise ValueError("no configuration file for network cameras")
        with self._lock:
            items = [i for i in self.configured() if i["url"] != url.strip()]
            entry = {"url": url.strip(), "name": name.strip() or _default_name(url), "fps": float(fps or DEFAULT_FPS)}
            items.append(entry)
            self._save(items)
        entry["serial"] = serial_for_url(entry["url"])
        return entry

    def remove(self, serial: str) -> bool:
        with self._lock:
            items = self.configured()
            keep = [i for i in items if i["serial"] != serial]
            if len(keep) == len(items):
                return False
            self._save(keep)
            return True

    def _save(self, items: list[dict[str, Any]]) -> None:
        assert self._path is not None
        self._path.parent.mkdir(parents=True, exist_ok=True)
        clean = [{"url": i["url"], "name": i.get("name", ""), "fps": i.get("fps", DEFAULT_FPS)} for i in items]
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, indent=1), encoding="utf-8")
        tmp.replace(self._path)

    # ------------------------------------------------------------------ driver contract
    def info(self) -> DriverInfo:
        n = len(self.configured())
        return DriverInfo(driver_id=self.driver_id, label="Network cameras (HTTP snapshot / MJPEG)", installed=True,
                          ready=True, version="HTTP", production=False,
                          notes=f"{n} configured. Identity = URL (WEAK): development and trials only; frames are "
                                "NON_PRODUCTION. Add one on the Cameras page (Add network camera).")

    def _identity(self, item: dict[str, Any]) -> CameraIdentity:
        host = urlparse(item["url"]).netloc
        return CameraIdentity(serial=serial_for_url(item["url"]), vendor=f"Network ({host})", model=item["name"],
                              driver_id=self.driver_id, interface=item["url"], ip=host.split(":")[0],
                              strength=IdentityStrength.WEAK, production_allowed=False)

    def discover(self) -> list[CameraInfo]:
        out: list[CameraInfo] = []
        for item in self.configured():
            details: dict[str, Any] = {"url": item["url"], "name": item["name"], "fps": item["fps"]}
            reachable, status = False, "not-detected"
            try:
                with urllib.request.urlopen(item["url"], timeout=PROBE_TIMEOUT_S) as resp:
                    ctype = resp.headers.get("Content-Type", "")
                    details["content_type"] = ctype
                    data = resp.read(4_000_000) if "multipart" not in ctype.lower() else resp.read(400_000)
                if "multipart" in ctype.lower():
                    a = data.find(b"\xff\xd8")
                    b = data.find(b"\xff\xd9", a + 2)
                    data = data[a:b + 2] if a >= 0 and b > a else b""
                img = _decode(data)
                if img is not None:
                    reachable, status = True, "weak-identity"
                    details["max_resolution"] = f"{img.shape[1]}x{img.shape[0]}"
                    details["megapixels"] = round(img.shape[0] * img.shape[1] / 1e6, 2)
                else:
                    details["error"] = "the URL did not return an image"
            except Exception as exc:  # noqa: BLE001
                details["error"] = f"{type(exc).__name__}: {exc}"
            out.append(CameraInfo(identity=self._identity(item), reachable=reachable, status=status, details=details))
        return out

    def open(self, serial: str) -> NetCamHandle:
        item = next((i for i in self.configured() if i["serial"] == serial), None)
        if item is None:
            raise CameraNotFoundError(f"network camera {serial} is not configured")
        return NetCamHandle(self._identity(item), item["url"], item["name"], item["fps"])


def _default_name(url: str) -> str:
    u = urlparse(url)
    tail = u.path.rstrip("/").split("/")[-1] or "camera"
    return f"{u.netloc} {tail}"
