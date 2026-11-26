"""IP cameras: HTTP snapshot URLs (one JPEG/PNG per GET), MJPEG streams (multipart/x-mixed-replace) and RTSP streams.

Why: many IP cameras, phone apps and other vision programs publish their picture as an HTTP snapshot, an MJPEG stream
or an RTSP (H.264/H.265/MJPEG) stream. It also lets this app borrow the live view of a program that is holding a USB
camera (Windows lets only one program stream from a USB camera), for example the old app's /api/live-relay/frame, so
setup can start before that program is closed. ONVIF cameras (onvif.py) end up here too: ONVIF only tells us the
stream and snapshot addresses.

Development and trials only: the identity is the URL (serial "NET-" + 10 hex digits of its SHA-1, WEAK), nothing
proves which physical camera answers, latency depends on the network and the other program, and there are no
camera controls. production_allowed is False and frames are NON_PRODUCTION (accepted in Test mode).

Configured cameras: <data_dir>/fleet/network_cameras.json ([{"url", "name", "fps", "user", "password", "transport",
"settle_ms", "source", "onvif"}]) plus CLCV_NETCAMS (URLs separated by ";"). User name and password are kept in that
file next to the URL (never inside it, never in the serial, never returned by the API or written to logs or the audit
trail): public() is the only view that leaves this module. A URL typed with user:password@ is split on add.
An opened HTTP camera runs a reader thread; grab() returns a frame fetched after the call. rtsp:// URLs open an
RtspHandle (rtsp.py: newest-frame reader, reconnect with backoff, TCP transport by default).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse, urlunparse

import cv2
import numpy as np

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, failed_frame, normalise_image, settings_digest
from .rtsp import RtspHandle, is_rtsp, open_ffmpeg, redact, with_credentials

log = logging.getLogger(__name__)
DEFAULT_FPS = 5.0
PROBE_TIMEOUT_S = 2.5
SCHEMES = ("http", "https", "rtsp", "rtsps")
_SECRET_KEYS = ("password",)


def serial_for_url(url: str) -> str:
    return "NET-" + hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:10]


def split_credentials(url: str) -> tuple[str, str, str | None]:
    """(clean url, user, password or None) - user:password@ moved out of the URL."""
    u = urlparse(url.strip())
    if "@" not in (u.netloc or ""):
        return url.strip(), "", None
    host = u.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    clean = urlunparse(u._replace(netloc=host + (f":{u.port}" if u.port else "")))
    return clean, unquote(u.username or ""), (unquote(u.password) if u.password is not None else None)


def kind_of(url: str, content_type: str = "") -> str:
    if is_rtsp(url):
        return "rtsp"
    if "multipart" in (content_type or "").lower():
        return "mjpeg"
    return "snapshot" if content_type else "http"


def http_opener(url: str, user: str = "", password: str = "") -> urllib.request.OpenerDirector:
    """urllib opener answering Basic and Digest challenges (most IP cameras protect their snapshot URL)."""
    if not user:
        return urllib.request.build_opener()
    mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    mgr.add_password(None, url, user, password or "")
    return urllib.request.build_opener(urllib.request.HTTPBasicAuthHandler(mgr),
                                       urllib.request.HTTPDigestAuthHandler(mgr))


def _decode(data: bytes) -> np.ndarray | None:
    if not data:
        return None
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return img if img is not None and img.size else None


def public(item: dict[str, Any]) -> dict[str, Any]:
    """A configured camera without its secrets (the only view that leaves this module)."""
    out = {k: v for k, v in item.items() if k not in _SECRET_KEYS}
    out["url"] = redact(str(item.get("url", "")))
    out["has_password"] = bool(item.get("password"))
    if "snapshot_url" in out:
        out["snapshot_url"] = redact(str(out["snapshot_url"]))
    return out


class NetCamHandle:
    """An opened HTTP camera: a reader thread keeps the newest frame."""

    def __init__(self, identity: CameraIdentity, url: str, name: str, fps: float = DEFAULT_FPS, *, user: str = "",
                 password: str = "") -> None:
        self.identity = identity
        self._url = url
        self._name = name
        self._opener = http_opener(url, user, password)
        self._period = 1.0 / max(0.2, min(float(fps or DEFAULT_FPS), 30.0))
        self._cond = threading.Condition()
        self._img: np.ndarray | None = None
        self._start_ns = 0          # when the GET that produced the newest frame started
        self._seq = 0
        self._starts = 0            # images begun (GETs started / MJPEG frames begun): see _begin()
        self._img_start = 0         # start index of the newest image
        self._error = ""
        self._errors = 0
        self._streams = 0           # MJPEG connections opened (more than one = reconnects)
        self._latency_ms: float | None = None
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
                with self._opener.open(self._url, timeout=5) as resp:
                    self._content_type = resp.headers.get("Content-Type", "")
                    if "multipart" in self._content_type.lower():
                        with self._cond:
                            self._streams += 1
                        self._read_mjpeg(resp)
                        continue
                    img = _decode(resp.read())
                if img is None:
                    raise ValueError("response is not an image")
                self._latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
                self._publish(img, started, idx)
            except Exception as exc:  # noqa: BLE001 - keep trying; grab() reports the error
                with self._cond:
                    self._error = f"{type(exc).__name__}: {exc}"
                    self._errors += 1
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
                     meta={"source": f"netcam:{self._name}", "url": redact(self._url), "size": f"{w}x{h}",
                           "defect": None})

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

    def diagnostics(self) -> dict[str, Any]:
        with self._cond:
            age = (time.time_ns() - self._start_ns) / 1e6 if self._img is not None else None
            mjpeg = "multipart" in self._content_type.lower()
            return {"url": redact(self._url), "kind": "mjpeg" if mjpeg else "snapshot", "frames": self._seq,
                    "error": self._error, "errors": self._errors, "latency_ms": self._latency_ms,
                    "reconnects": max(0, self._streams - 1) if mjpeg else None,
                    "last_frame_age_ms": round(age, 1) if age is not None else None,
                    "size": None if self._img is None else f"{self._img.shape[1]}x{self._img.shape[0]}",
                    "content_type": self._content_type}

    def controls(self) -> dict[str, Any]:
        with self._cond:
            age = (time.time_ns() - self._start_ns) / 1e6 if self._img is not None else None
            size = None if self._img is None else {"width": int(self._img.shape[1]), "height": int(self._img.shape[0])}
            return {"device": self._name, "path": redact(self._url), "modes": [], "format": size or {},
                    "controls": {}, "error": self._error, "frames": self._seq, "content_type": self._content_type,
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

    def __init__(self, config_path: Path | None = None, *, rtsp_factory: Any = None) -> None:
        self._path = config_path
        self._lock = threading.Lock()
        self._rtsp_factory = rtsp_factory           # tests: a fake capture factory for rtsp:// URLs

    # ------------------------------------------------------------------ configuration
    def configured(self) -> list[dict[str, Any]]:
        """Configured cameras INCLUDING their passwords: for this module and the fleet only. Use public()."""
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
            i.setdefault("kind", kind_of(i["url"]))
            i["serial"] = serial_for_url(i["url"])
        return items

    def public_list(self) -> list[dict[str, Any]]:
        return [public(i) for i in self.configured()]

    def add(self, url: str, name: str = "", fps: float = DEFAULT_FPS, *, user: str = "", password: str | None = None,
            transport: str = "tcp", settle_ms: float = 0.0, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """Add or update a camera. password None keeps the stored one (editing the name must not wipe it).
        Returns the public view (no password)."""
        clean, url_user, url_password = split_credentials(url)
        u = urlparse(clean)
        if u.scheme.lower() not in SCHEMES or not u.netloc:
            raise ValueError("Enter a full http://, https:// or rtsp:// address")
        if self._path is None:
            raise ValueError("no configuration file for network cameras")
        user = (user or url_user or "").strip()
        if password is None and url_password is not None:
            password = url_password
        with self._lock:
            items = self.configured()
            old = next((i for i in items if i["url"] == clean), {})
            items = [i for i in items if i["url"] != clean]
            entry: dict[str, Any] = {"url": clean, "name": (name or "").strip() or old.get("name") or _default_name(clean),
                                     "fps": float(fps or DEFAULT_FPS), "kind": kind_of(clean)}
            if user:
                entry["user"] = user
                entry["password"] = old.get("password", "") if password is None else password
            if is_rtsp(clean):
                entry["transport"] = "udp" if transport == "udp" else "tcp"
                entry["settle_ms"] = max(0.0, min(float(settle_ms or 0.0), 2000.0))
            for k, v in (extra or {}).items():
                if k not in ("url", "serial", "password", "user"):
                    entry[k] = v
            items.append(entry)
            self._save(items)
        entry["serial"] = serial_for_url(entry["url"])
        return public(entry)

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
        clean = [{k: v for k, v in i.items() if k != "serial"} for i in items]
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, indent=1), encoding="utf-8")
        tmp.replace(self._path)

    # ------------------------------------------------------------------ driver contract
    def info(self) -> DriverInfo:
        n = len(self.configured())
        return DriverInfo(driver_id=self.driver_id, label="IP cameras (HTTP snapshot / MJPEG / RTSP)", installed=True,
                          ready=True, version="HTTP + RTSP (FFMPEG)", production=False,
                          notes=f"{n} configured. Identity = URL (WEAK): development and trials only; frames are "
                                "NON_PRODUCTION. Add one on the Cameras page (Add camera > IP camera or ONVIF).")

    def _identity(self, item: dict[str, Any]) -> CameraIdentity:
        u = urlparse(item["url"])
        host = u.netloc
        onvif = item.get("onvif") or {}
        vendor = onvif.get("manufacturer") or f"Network ({host})"
        model = item["name"] if not onvif.get("model") else f"{onvif.get('model')} ({item['name']})"
        return CameraIdentity(serial=serial_for_url(item["url"]), vendor=vendor, model=model,
                              driver_id=self.driver_id, interface=redact(item["url"]), ip=(u.hostname or ""),
                              firmware=onvif.get("firmware") or None,
                              strength=IdentityStrength.WEAK, production_allowed=False)

    def _probe(self, item: dict[str, Any]) -> CameraInfo:
        details: dict[str, Any] = {"url": redact(item["url"]), "name": item["name"], "fps": item["fps"],
                                   "kind": item.get("kind") or kind_of(item["url"]),
                                   "has_password": bool(item.get("password")), "source": item.get("source", "url")}
        for k in ("transport", "settle_ms", "onvif", "snapshot_url"):
            if k in item:
                details[k] = redact(item[k]) if k == "snapshot_url" else item[k]
        reachable, status = False, "not-detected"
        t0 = time.monotonic()
        own = _own_service(item["url"])
        if own:
            # this station's own web page or PLC (Modbus) port: never probed (an HTTP request on the Modbus port is
            # logged as an ERROR by the Modbus server and turns Health yellow - QA3)
            details["error"] = f"this address is {own}, not a camera"
            return CameraInfo(identity=self._identity(item), reachable=False, status=status, details=details)
        try:
            img = self._probe_rtsp(item) if is_rtsp(item["url"]) else self._probe_http(item, details)
            if img is not None:
                reachable, status = True, "weak-identity"
                details["max_resolution"] = f"{img.shape[1]}x{img.shape[0]}"
                details["megapixels"] = round(img.shape[0] * img.shape[1] / 1e6, 2)
                details["probe_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
            else:
                details["error"] = "the address did not return an image"
        except Exception as exc:  # noqa: BLE001
            cause, text = probe_error(exc, item["url"], has_login=bool(item.get("user")))
            details["error"] = text.replace(item["url"], redact(item["url"]))
            details["cause"] = cause
            log.debug("IP camera %s: %s (%s: %s)", redact(item["url"]), cause, type(exc).__name__, exc)
        return CameraInfo(identity=self._identity(item), reachable=reachable, status=status, details=details)

    def _probe_http(self, item: dict[str, Any], details: dict[str, Any]) -> np.ndarray | None:
        opener = http_opener(item["url"], item.get("user", ""), item.get("password", ""))
        with opener.open(item["url"], timeout=PROBE_TIMEOUT_S) as resp:
            ctype = resp.headers.get("Content-Type", "")
            details["content_type"] = ctype
            data = resp.read(4_000_000) if "multipart" not in ctype.lower() else resp.read(400_000)
        details["kind"] = kind_of(item["url"], ctype)
        if "multipart" in ctype.lower():
            a = data.find(b"\xff\xd8")
            b = data.find(b"\xff\xd9", a + 2)
            data = data[a:b + 2] if a >= 0 and b > a else b""
        return _decode(data)

    def _probe_rtsp(self, item: dict[str, Any]) -> np.ndarray | None:
        url = with_credentials(item["url"], item.get("user", ""), item.get("password", ""))
        transport = item.get("transport", "tcp")
        if self._rtsp_factory is not None:
            cap = self._rtsp_factory(url, transport)
        else:
            _tcp_reachable(item["url"], PROBE_TIMEOUT_S)    # a closed port / no answer is named, not "did not open"
            cap = open_ffmpeg(url, transport, open_timeout_ms=int(PROBE_TIMEOUT_S * 1000),
                              read_timeout_ms=int(PROBE_TIMEOUT_S * 1000))
        try:
            if cap is None or not cap.isOpened():
                raise ConnectionError("the RTSP stream did not open (address, path, user or password?)")
            ok, img = cap.read()
            return img if ok and img is not None and img.size else None
        finally:
            if cap is not None:
                cap.release()

    def discover(self) -> list[CameraInfo]:
        items = self.configured()
        if not items:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(items)), thread_name_prefix="clcv-netprobe") as pool:
            return list(pool.map(self._probe, items))

    def diagnose(self, serial: str) -> dict[str, Any]:
        """One probe of a configured camera (used when it is not open): reachable, kind, probe time, error."""
        item = next((i for i in self.configured() if i["serial"] == serial), None)
        if item is None:
            raise CameraNotFoundError(f"network camera {serial} is not configured")
        info = self._probe(item)
        return {"reachable": info.reachable, **info.details}

    def open(self, serial: str) -> NetCamHandle | RtspHandle:
        item = next((i for i in self.configured() if i["serial"] == serial), None)
        if item is None:
            raise CameraNotFoundError(f"network camera {serial} is not configured")
        if is_rtsp(item["url"]):
            return RtspHandle(self._identity(item), with_credentials(item["url"], item.get("user", ""),
                                                                     item.get("password", "")),
                              item["name"], transport=item.get("transport", "tcp"),
                              settle_ms=float(item.get("settle_ms") or 0.0), capture_factory=self._rtsp_factory,
                              shown_url=redact(item["url"]))
        return NetCamHandle(self._identity(item), item["url"], item["name"], item["fps"], user=item.get("user", ""),
                            password=item.get("password", ""))


def _host_port(url: str) -> tuple[str, int | None]:
    try:
        u = urlparse(url)
        port = u.port or {"http": 80, "https": 443, "rtsp": 554, "rtsps": 322}.get((u.scheme or "").lower())
        return (u.hostname or u.netloc or "?"), port
    except ValueError:
        return "?", None


def _tcp_reachable(url: str, timeout_s: float) -> None:
    """Raise ConnectionRefusedError / TimeoutError / OSError when nothing accepts a TCP connection at the URL's host
    and port (used before an RTSP open, whose own error does not say why)."""
    import socket
    host, port = _host_port(url)
    if not port:
        return
    with socket.create_connection((host, port), timeout=timeout_s):
        pass


def probe_error(exc: BaseException, url: str, *, has_login: bool = False) -> tuple[str, str]:
    """(cause, text) for a failed IP camera probe, the text saying what to check for THAT cause (QA3-B #13: a wrong port
    or login on this PC got the advice for a relay of a local camera). Causes: login, path, http, refused, timeout,
    name, not-http, closed, rtsp, other. The texts avoid the words the fleet's plain_error() maps to other advice."""
    import http.client
    import socket
    import urllib.error
    host, port = _host_port(url)
    where = f"{host}:{port}" if port else host
    path = urlparse(url).path or "/"
    if isinstance(exc, urllib.error.HTTPError):
        code = int(exc.code or 0)
        if code == 401:
            return "login", (f"The camera at {where} answered HTTP 401 Unauthorized: the user name or password is wrong"
                             + ("" if has_login else ", or this camera needs one") + ".")
        if code == 403:
            return "login", (f"Access denied by the camera at {where} (HTTP 403): check the user name and password, and "
                             "that this user may see pictures.")
        if code == 404:
            return "path", (f"{where} answers, but has no picture at {path} (HTTP 404): check the path after the port "
                            "(the camera's manual names its snapshot or stream address).")
        return "http", f"{where} answered HTTP {code} {exc.reason or ''}".rstrip() + f" for {path}: check the address."
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ConnectionRefusedError) or getattr(reason, "winerror", None) == 10061:
        local = host in ("127.0.0.1", "localhost", "::1")
        return "refused", (f"Nothing listens on port {port} at {host}: check the port number"
                           + (", and that the program serving the picture on this PC is running." if local else
                              ", and that the camera's web / stream service is switched on."))
    if isinstance(reason, (TimeoutError, socket.timeout)) or getattr(reason, "winerror", None) == 10060 \
            or "timed out" in str(reason).lower():
        return "timeout", (f"No answer from {where} within {PROBE_TIMEOUT_S:g} s: check the IP address, the cable, "
                           "that the camera is powered and on this PC's network.")
    if isinstance(reason, socket.gaierror):
        return "name", f"The name {host} could not be found: enter the camera's IP address instead."
    if isinstance(exc, (http.client.BadStatusLine, http.client.RemoteDisconnected)) or \
            isinstance(reason, (http.client.BadStatusLine, http.client.RemoteDisconnected)):
        return "not-http", (f"Something answers at {where}, but it is not a camera's web server (no HTTP answer): "
                            "check the port.")
    if isinstance(reason, ConnectionResetError):
        return "closed", f"{where} accepted the connection and closed it at once: check the port and the protocol."
    if isinstance(exc, ConnectionError) and "RTSP" in str(exc):
        return "rtsp", (f"{where} accepts connections, but the RTSP stream did not open: check the path after the "
                        "port, the user name and the password.")
    text = str(reason) or type(exc).__name__
    return "other", f"{type(exc).__name__}: {text}"


def _own_service(url: str) -> str | None:
    try:
        from ..fleet.usbbusy import own_service
    except ImportError:  # pragma: no cover - the fleet package is always there in the app
        return None
    return own_service(url)


def _default_name(url: str) -> str:
    u = urlparse(url)
    tail = u.path.rstrip("/").split("/")[-1] or "camera"
    return f"{u.hostname or u.netloc} {tail}"
