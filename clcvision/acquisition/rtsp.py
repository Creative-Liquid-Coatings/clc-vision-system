"""RTSP video streams (IP cameras, NVRs, encoders) through OpenCV's FFMPEG backend.

Why a background reader: an RTSP stream never waits for the reader. If nobody reads, FFMPEG buffers seconds of video
and the "newest" frame handed out on a trigger is in fact old. The reader thread therefore decodes continuously and
keeps only the newest frame (with the time it arrived); grab() waits for a frame that arrived after the call, plus an
optional settle time for cameras whose encoder/network latency is known (a frame that arrives 50 ms after a trigger
may have been exposed 150 ms before it on an H.264 camera). Every frame carries how long the grab waited for it.

Connection problems are expected on a factory network: the reader reconnects with an exponential backoff (0.5 s
doubling up to 10 s), counts reconnects and keeps the last error for the diagnostics panel. TCP transport is the
default (RTP over the RTSP connection: no lost UDP packets, passes firewalls); UDP can be chosen per camera.

Identity: the URL (WEAK) - a stream proves nothing about which camera sends it, so frames are NON_PRODUCTION
(accepted in Test mode only), exactly like the HTTP snapshot / MJPEG sources in netcam.py, which owns the
configuration and hands rtsp:// URLs to RtspHandle.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse, urlunparse

import cv2
import numpy as np

from ..model.camera import CameraIdentity, CameraProfile
from .base import AppliedSettings, Frame, FrameStatus
from .common import failed_frame, normalise_image, settings_digest

log = logging.getLogger(__name__)

SCHEMES = ("rtsp", "rtsps")
FFMPEG_OPTIONS_ENV = "OPENCV_FFMPEG_CAPTURE_OPTIONS"
OPEN_TIMEOUT_MS = 5000
READ_TIMEOUT_MS = 5000
BACKOFF_START_S = 0.5
BACKOFF_MAX_S = 10.0
_ENV_LOCK = threading.Lock()
"""OpenCV reads the FFMPEG options from a process-wide environment variable at open time; opens are serialised so
two cameras with different transports never see each other's options."""


def is_rtsp(url: str) -> bool:
    return urlparse(url.strip()).scheme.lower() in SCHEMES


def with_credentials(url: str, user: str, password: str) -> str:
    """URL with user:password inserted (percent-encoded). Only used in memory to open the stream, never stored or
    shown: the configuration keeps the credentials apart from the URL."""
    if not user:
        return url
    u = urlparse(url)
    host = u.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{quote(user, safe='')}:{quote(password or '', safe='')}@{host}" + (f":{u.port}" if u.port else "")
    return urlunparse(u._replace(netloc=netloc))


def redact(url: str) -> str:
    """URL with any embedded password replaced by '***' (for lists, logs and errors)."""
    try:
        u = urlparse(url)
        if "@" not in (u.netloc or ""):
            return url
        host = u.hostname or ""
        port = f":{u.port}" if u.port else ""
    except ValueError:
        return url
    netloc = (f"{u.username}:***@" if u.username else "") + host + port
    return urlunparse(u._replace(netloc=netloc))


def open_ffmpeg(url: str, transport: str = "tcp", open_timeout_ms: int = OPEN_TIMEOUT_MS,
                read_timeout_ms: int = READ_TIMEOUT_MS) -> Any:
    """cv2.VideoCapture over FFMPEG with the RTSP transport and low-delay options for this one open."""
    options = ["fflags;nobuffer", "flags;low_delay"]
    if is_rtsp(url):
        options.insert(0, "rtsp_transport;" + ("udp" if transport == "udp" else "tcp"))
    params = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(open_timeout_ms), cv2.CAP_PROP_READ_TIMEOUT_MSEC, int(read_timeout_ms)]
    with _ENV_LOCK:
        old = os.environ.get(FFMPEG_OPTIONS_ENV)
        os.environ[FFMPEG_OPTIONS_ENV] = "|".join(options)
        try:
            return cv2.VideoCapture(url, cv2.CAP_FFMPEG, params)
        finally:
            if old is None:
                os.environ.pop(FFMPEG_OPTIONS_ENV, None)
            else:
                os.environ[FFMPEG_OPTIONS_ENV] = old


def _is_local_file(url: str) -> bool:
    scheme = urlparse(url).scheme
    if scheme and len(scheme) > 1:
        return False
    try:
        return Path(url).is_file()
    except OSError:
        return False


class RtspReader:
    """Background reader: keeps the newest decoded frame, reconnects with backoff, counts what happened."""

    def __init__(self, url: str, *, transport: str = "tcp", name: str = "",
                 capture_factory: Callable[[str, str], Any] | None = None, max_fps: float | None = None) -> None:
        self._url = url                                   # may carry credentials: never logged or returned
        self._shown = redact(url)
        self._transport = "udp" if transport == "udp" else "tcp"
        self._name = name or self._shown
        self._factory = capture_factory or (lambda u, t: open_ffmpeg(u, t))
        # a local video file (tests, recorded clips) is read as fast as the disk allows: pace it like a camera
        self._pace = 1.0 / max_fps if max_fps else (1.0 / 25.0 if _is_local_file(url) else 0.0)
        self._cond = threading.Condition()
        self._img: np.ndarray | None = None
        self._seq = 0
        self._recv_ns = 0                                  # time.time_ns() when the newest frame was decoded
        self._recv_mono = 0.0
        self._connected = False
        self._reconnects = 0
        self._opens = 0
        self._error = ""
        self._open_ms: float | None = None
        self._fps_window: list[float] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"clcv-rtsp-{self._name}"[:60], daemon=True)

    def start(self) -> "RtspReader":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=2.0)

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    # ------------------------------------------------------------------ reader thread
    def _loop(self) -> None:
        backoff = BACKOFF_START_S
        while not self._stop.is_set():
            t0 = time.monotonic()
            cap = None
            try:
                cap = self._factory(self._url, self._transport)
                if cap is None or not cap.isOpened():
                    raise ConnectionError("the stream did not open (address, port, path, user or password?)")
                with self._cond:
                    self._opens += 1
                    if self._opens > 1:
                        self._reconnects += 1
                    self._open_ms = round((time.monotonic() - t0) * 1000.0, 1)
                    self._connected = True
                    self._error = ""
                backoff = BACKOFF_START_S
                self._read_until_failure(cap)
            except Exception as exc:  # noqa: BLE001 - reported in diagnostics; the loop retries
                with self._cond:
                    self._error = f"{type(exc).__name__}: {exc}".replace(self._url, self._shown)
            finally:
                with self._cond:
                    self._connected = False
                    self._cond.notify_all()
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:  # noqa: BLE001
                        pass
            if self._stop.wait(backoff):
                break
            backoff = min(BACKOFF_MAX_S, backoff * 2.0)

    def _read_until_failure(self, cap: Any) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            ok, img = cap.read()
            if not ok or img is None or getattr(img, "size", 0) == 0:
                raise ConnectionError("the stream stopped sending pictures")
            now_ns, now = time.time_ns(), time.monotonic()
            with self._cond:
                self._img = img
                self._seq += 1
                self._recv_ns, self._recv_mono = now_ns, now
                self._fps_window.append(now)
                if len(self._fps_window) > 30:
                    del self._fps_window[:-30]
                self._cond.notify_all()
            if self._pace:
                self._stop.wait(max(0.0, self._pace - (time.monotonic() - t0)))

    # ------------------------------------------------------------------ consumers
    def newest(self) -> tuple[np.ndarray | None, int, int]:
        with self._cond:
            return self._img, self._seq, self._recv_ns

    def wait_fresh(self, after_mono: float, timeout_s: float) -> tuple[np.ndarray | None, int, int, float]:
        """Newest frame decoded after after_mono (time.monotonic()); (None, ...) on timeout."""
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._cond:
            while not (self._img is not None and self._recv_mono > after_mono):
                left = deadline - time.monotonic()
                if left <= 0 or self._stop.is_set():
                    return None, self._seq, self._recv_ns, self._recv_mono
                self._cond.wait(min(left, 0.25))
            return self._img, self._seq, self._recv_ns, self._recv_mono

    def wait_any(self, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while self._img is None and time.monotonic() < deadline and not self._stop.is_set():
                self._cond.wait(0.05)
            return self._img is not None

    def stats(self) -> dict[str, Any]:
        with self._cond:
            window = list(self._fps_window)
            fps = (len(window) - 1) / (window[-1] - window[0]) if len(window) > 2 and window[-1] > window[0] else None
            age = (time.monotonic() - self._recv_mono) * 1000.0 if self._img is not None else None
            return {"connected": self._connected, "frames": self._seq, "reconnects": self._reconnects,
                    "opens": self._opens, "error": self._error, "transport": self._transport,
                    "open_ms": self._open_ms, "fps": round(fps, 1) if fps else None,
                    "last_frame_age_ms": round(age, 1) if age is not None else None,
                    "size": None if self._img is None else f"{self._img.shape[1]}x{self._img.shape[0]}"}


class RtspHandle:
    """An opened RTSP camera (CameraHandle). grab() returns a frame decoded after the call (plus settle_ms)."""

    def __init__(self, identity: CameraIdentity, url: str, name: str, *, transport: str = "tcp",
                 settle_ms: float = 0.0, capture_factory: Callable[[str, str], Any] | None = None,
                 max_fps: float | None = None, shown_url: str | None = None) -> None:
        self.identity = identity
        self._name = name
        self._shown = shown_url or redact(url)
        self._settle_s = max(0.0, float(settle_ms or 0.0)) / 1000.0
        self._reader = RtspReader(url, transport=transport, name=name, capture_factory=capture_factory,
                                  max_fps=max_fps).start()
        self._applied: AppliedSettings | None = None
        self._grabs: list[float] = []
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def _frame(self, img: np.ndarray, seq: int, recv_ns: int, **meta: Any) -> Frame:
        h, w = img.shape[:2]
        return Frame(image=normalise_image(img.copy()), frame_id=seq, timestamp_ns=recv_ns,
                     camera_serial=self.identity.serial, status=FrameStatus.NON_PRODUCTION,
                     settings_hash=self._applied.settings_sha256 if self._applied else None,
                     meta={"source": f"rtsp:{self._name}", "url": self._shown, "size": f"{w}x{h}", "defect": None,
                           **meta})

    def grab(self, timeout_ms: int = 1000) -> Frame:
        if self._closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")
        called = time.monotonic()
        after = called + self._settle_s
        img, seq, recv_ns, recv_mono = self._reader.wait_fresh(after, max(0.2, timeout_ms / 1000.0) + self._settle_s)
        if img is None:
            st = self._reader.stats()
            why = st["error"] or ("not connected" if not st["connected"] else f"no new picture within {timeout_ms} ms")
            return failed_frame(self.identity.serial, FrameStatus.TIMEOUT, f"{self._name}: {why}", frame_id=seq,
                                code="rtsp-timeout", action="Check the camera, the stream address and the network; "
                                "the stream reconnects by itself.")
        waited = (recv_mono - called) * 1000.0
        self._grabs.append(waited)
        del self._grabs[:-50]
        return self._frame(img, seq, recv_ns, trigger_to_frame_ms=round(waited, 1), fresh=True,
                           settle_ms=round(self._settle_s * 1000.0))

    def latest(self, max_wait_ms: int = 3000) -> Frame | None:
        if not self._reader.wait_any(max_wait_ms / 1000.0):
            return None
        img, seq, recv_ns = self._reader.newest()
        return self._frame(img, seq, recv_ns) if img is not None else None

    def diagnostics(self) -> dict[str, Any]:
        st = self._reader.stats()
        grabs = list(self._grabs)
        st.update(url=self._shown, settle_ms=round(self._settle_s * 1000.0),
                  trigger_to_frame_avg_ms=round(sum(grabs) / len(grabs), 1) if grabs else None,
                  trigger_to_frame_max_ms=round(max(grabs), 1) if grabs else None, grabs=len(grabs))
        return st

    def controls(self) -> dict[str, Any]:
        st = self.diagnostics()
        size = st.get("size")
        fmt: dict[str, Any] = {}
        if size:
            w, h = size.split("x")
            fmt = {"width": int(w), "height": int(h)}
        return {"device": self._name, "path": self._shown, "modes": [], "format": fmt, "controls": {},
                "error": st.get("error", ""), "frames": st.get("frames"), "reconnects": st.get("reconnects"),
                "last_frame_age_ms": st.get("last_frame_age_ms"),
                "timing": {"fps": st.get("fps"), "grabs": st.get("grabs"), "avg_ms": st.get("trigger_to_frame_avg_ms"),
                           "max_ms": st.get("trigger_to_frame_max_ms")},
                "note": "RTSP streams have no adjustable settings here; set exposure and resolution on the camera's "
                        "own web page."}

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        requested = dict(profile.features)
        read_back = {k: None for k in requested}
        self._applied = AppliedSettings(requested=requested, read_back=read_back,
                                        mismatches={k: (v, None) for k, v in requested.items()},
                                        settings_sha256=settings_digest(read_back))
        return self._applied

    def close(self) -> None:
        self._closed = True
        self._reader.stop()
