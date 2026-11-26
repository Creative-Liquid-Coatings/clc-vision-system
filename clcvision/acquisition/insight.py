"""Cognex In-Sight smart cameras over Native Mode (Telnet, TCP port 23): log in, trigger, read the picture.

Protocol (Cognex documentation, In-Sight Explorer 6.1.3 Help "Native Mode Commands" and the In-Sight EasyBuilder
"Native Mode Communications" / "Native Mode Checksum" pages on docs.cognex.com):
* On connect the camera sends "Welcome to In-Sight(tm) <model> Session <n>" and asks "User:" then "Password:";
  a good login answers "User Logged In". The default administrator is "admin" with an empty password; the login
  must happen within 30 s of connecting, after that the session has no timeout.
* Commands are two letters plus parameters, terminated by CR+LF; not case-sensitive. Answers start with a status:
  1 = done, 0 = unrecognised command, negative = failure (-2 could not execute / sensor Offline, -4 out of memory,
  -6 user has no Full Access).
* SW8 (Set Event and Wait, event 8) acquires an image and runs the job, answering only when both are done. It needs
  the job's AcquireImage trigger set to External, Manual or Network and the camera Online.
* RB (Read BMP; RI is the same) sends the current image: status line, size in bytes, the BMP as hex text (80
  characters per line) and a 4-hex-digit checksum: a 16-bit CRC (polynomial 0x1021, start 0) over the ASCII hex
  characters.
* GI (Get Info) returns the serial number, firmware (application) version, monitor version, MAC address and the
  firmware build date.

What this driver does: one persistent logged-in session per camera (reconnects when it drops). grab() sends SW8 and
then RB, so the picture is the one acquired for this trigger (with trigger "none" it only reads the current image,
for cameras triggered by the line itself). The live view only reads the current image (RB, at most once a second): it
never triggers, because the camera's job may drive its own outputs. Settings (exposure, ...) live in the In-Sight job
and are not written from here.

Identity: the GI serial number (STRONG, like a GenICam serial) plus MAC and IP. PROVEN stays False until a real
In-Sight has been tested with this driver: until then production_allowed is False and frames are NON_PRODUCTION
(Test mode only), and the page says "not yet proven on a real In-Sight".
"""
from __future__ import annotations

import binascii
import json
import logging
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, CameraUnavailableError, failed_frame, normalise_image, settings_digest

log = logging.getLogger(__name__)

PROVEN = False
"""Set True (lead decision) after a real In-Sight has passed the bench test; until then Test mode only."""
NATIVE_PORT = 23
CONNECT_TIMEOUT_S = 3.0
LOGIN_TIMEOUT_S = 5.0
LIVE_MIN_PERIOD_S = 1.0
STATUS_TEXT = {"0": "unrecognised command", "-1": "bad parameter", "-2": "could not execute (camera Offline, or the "
               "job's AcquireImage trigger is not External/Manual/Network)", "-4": "camera out of memory",
               "-6": "this user has no Full Access on the camera"}
UNPROVEN_NOTE = "not yet proven on a real In-Sight"


class NativeModeError(RuntimeError):
    def __init__(self, message: str, code: str = "", *, login: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.login = login


def crc16(data: bytes, crc: int = 0) -> int:
    """Native Mode checksum: CRC-16, polynomial 0x1021, initial value 0 (Cognex "Native Mode Checksum").
    binascii.crc_hqx is exactly this CRC (CCITT polynomial, no reflection), in C: megabytes in milliseconds."""
    return binascii.crc_hqx(data, crc)


def parse_info(lines: list[str]) -> dict[str, str]:
    """GI answer lines (after the status) -> serial, firmware, monitor, mac, build. Accepts "Key: value" lines or the
    documented order (serial number, application version, monitor version, MAC address, date of build)."""
    out: dict[str, str] = {}
    keys = {"serial": "serial", "application": "firmware", "firmware": "firmware", "version": "firmware",
            "monitor": "monitor", "mac": "mac", "build": "build", "date": "build"}
    plain: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if ":" in line and not re.fullmatch(r"([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}", line):
            k, v = line.split(":", 1)
            low = k.lower()
            for word, name in keys.items():
                if word in low and name not in out:
                    out[name] = v.strip()
                    break
        else:
            plain.append(line)
    for name, value in zip(("serial", "firmware", "monitor", "mac", "build"), plain, strict=False):
        out.setdefault(name, value)
    if "mac" in out:
        out["mac"] = out["mac"].replace("-", ":").lower()
    return out


class NativeSession:
    """One logged-in Native Mode connection (not thread-safe: the handle serialises it)."""

    def __init__(self, host: str, port: int = NATIVE_PORT, user: str = "admin", password: str = "", *,
                 timeout_s: float = CONNECT_TIMEOUT_S) -> None:
        self.host, self.port = host, int(port)
        self._user, self._password = user, password
        self._timeout = timeout_s
        self._sock: socket.socket | None = None
        self._buf = b""
        self.banner = ""
        self.model = ""

    # ------------------------------------------------------------------ transport
    def connect(self) -> "NativeSession":
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self._timeout)
        except OSError as exc:
            raise NativeModeError(f"In-Sight {self.host}:{self.port} does not answer ({exc})", "connect") from None
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        deadline = time.monotonic() + LOGIN_TIMEOUT_S
        text = self._read_until(("user:",), deadline)
        self.banner = text.strip().splitlines()[0] if text.strip() else ""
        m = re.search(r"In-Sight(?:\(tm\)|\u2122)?\s+([\w\-]+)", text, re.I)
        self.model = m.group(1) if m else ""
        self._send(self._user)
        self._read_until(("password:",), deadline)
        self._send(self._password)
        answer = self._read_until(("logged in", "invalid", "failed", "denied", "user:"), deadline)
        if "logged in" not in answer.lower():
            self.close()
            raise NativeModeError(f"In-Sight {self.host}: login refused for user {self._user!r}", "login", login=True)
        return self

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._buf = b""

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def _send(self, text: str) -> None:
        if self._sock is None:
            raise NativeModeError("not connected", "connect")
        try:
            self._sock.sendall(text.encode("ascii", "replace") + b"\r\n")
        except OSError as exc:
            self.close()
            raise NativeModeError(f"In-Sight {self.host}: connection lost ({exc})", "connect") from None

    def _fill(self, deadline: float) -> bool:
        if self._sock is None:
            raise NativeModeError("not connected", "connect")
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        self._sock.settimeout(min(left, 1.0))
        try:
            chunk = self._sock.recv(262144)
        except socket.timeout:
            return True
        except OSError as exc:
            self.close()
            raise NativeModeError(f"In-Sight {self.host}: connection lost ({exc})", "connect") from None
        if not chunk:
            self.close()
            raise NativeModeError(f"In-Sight {self.host}: the camera closed the connection", "connect")
        self._buf += chunk
        return True

    def _read_until(self, needles: tuple[str, ...], deadline: float) -> str:
        while True:
            low = self._buf.decode("latin-1").lower()
            hits = [low.find(n) + len(n) for n in needles if n in low]
            if hits:
                end = min(hits)
                text, self._buf = self._buf[:end].decode("latin-1"), self._buf[end:]
                return text
            if not self._fill(deadline):
                raise NativeModeError(f"In-Sight {self.host}: no answer (waiting for {needles[0]!r})", "timeout")

    def _line(self, deadline: float) -> str:
        while b"\n" not in self._buf:
            if not self._fill(deadline):
                raise NativeModeError(f"In-Sight {self.host}: answer incomplete (timeout)", "timeout")
        line, self._buf = self._buf.split(b"\n", 1)
        return line.decode("latin-1").strip("\r\x00 ")

    def _status(self, deadline: float) -> str:
        while True:
            line = self._line(deadline)
            if line:
                return line

    # ------------------------------------------------------------------ commands
    def command(self, cmd: str, timeout_s: float = 5.0) -> str:
        """Send a basic command; returns its status line ("1" on success)."""
        self._buf = b""
        self._send(cmd)
        return self._status(time.monotonic() + timeout_s)

    def trigger(self, timeout_s: float = 5.0) -> None:
        status = self.command("SW8", timeout_s)
        if status != "1":
            raise NativeModeError(f"SW8 refused ({status}: {STATUS_TEXT.get(status, 'unknown status')})", "trigger")

    def online(self) -> bool | None:
        try:
            status = self.command("GO", 3.0)
        except NativeModeError:
            return None
        return {"1": True, "0": False}.get(status)

    def info(self, timeout_s: float = 3.0) -> dict[str, str]:
        self._buf = b""
        self._send("GI")
        deadline = time.monotonic() + timeout_s
        status = self._status(deadline)
        if status != "1":
            raise NativeModeError(f"GI refused ({status}: {STATUS_TEXT.get(status, 'unknown status')})", "info")
        lines: list[str] = []
        idle_until = time.monotonic() + 0.4                   # the answer has no length: read until it goes quiet
        while time.monotonic() < min(deadline, idle_until):
            if b"\n" in self._buf:
                lines.append(self._line(deadline))
                idle_until = time.monotonic() + 0.25
                continue
            before = len(self._buf)
            self._fill(min(deadline, idle_until))
            if len(self._buf) == before and time.monotonic() >= idle_until:
                break
        return parse_info(lines)

    def read_image(self, timeout_s: float = 10.0) -> tuple[bytes, dict[str, Any]]:
        """RB: (BMP bytes, {"checksum": "ok" | "mismatch", ...})."""
        self._buf = b""
        self._send("RB")
        deadline = time.monotonic() + timeout_s
        status = self._status(deadline)
        if status != "1":
            raise NativeModeError(f"RB refused ({status}: {STATUS_TEXT.get(status, 'unknown status')})", "read")
        size = int(self._status(deadline))
        if size <= 0 or size > 64_000_000:
            raise NativeModeError(f"RB: implausible image size {size}", "read")
        need = 2 * size                                   # hex characters, in lines of 80 + CR LF
        parts: list[bytes] = []
        got = 0
        crc_raw = 0                                       # CRC including the line breaks (accepted variant)
        while got < need:
            if not self._buf and not self._fill(deadline):
                raise NativeModeError(f"RB: {got // 2} of {size} bytes received (timeout)", "timeout")
            chunk, self._buf = self._buf, b""
            clean = chunk.translate(None, b"\r\n")
            if got + len(clean) > need:                   # the end of the picture is in this chunk
                count, cut = 0, len(chunk)
                for i, ch in enumerate(chunk):
                    if ch not in (10, 13):
                        count += 1
                        if got + count == need:
                            cut = i + 1
                            break
                chunk, self._buf = chunk[:cut], chunk[cut:]
                clean = chunk.translate(None, b"\r\n")
            crc_raw = crc16(chunk, crc_raw)
            parts.append(clean)
            got += len(clean)
        checksum = self._status(deadline)
        joined = b"".join(parts)
        try:
            data = bytes.fromhex(joined.decode("ascii"))
        except ValueError:
            raise NativeModeError("RB: the image data is not hexadecimal", "read") from None
        # the CRC is documented over the hex characters; accept it with or without the line breaks
        want = int(checksum, 16) if re.fullmatch(r"[0-9A-Fa-f]{1,4}", checksum) else -1
        computed = crc16(joined)
        variants = {computed, crc_raw, crc16(b"\r\n", crc_raw)}
        meta = {"size": size, "checksum": "ok" if want in variants else "mismatch", "checksum_sent": checksum,
                "checksum_computed": f"{computed:04X}"}
        return data, meta


def decode_bmp(data: bytes) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None or img.size == 0:
        raise ValueError("the picture from the camera is not a readable BMP")
    if img.ndim == 3 and img.shape[2] == 3 and np.array_equal(img[..., 0], img[..., 1]) \
            and np.array_equal(img[..., 1], img[..., 2]):
        img = img[..., 0]                                   # grey camera sent as a palette / 24-bit BMP
    return normalise_image(img)


class InSightHandle:
    """An opened In-Sight: a persistent session, serialised; reconnects once when the session dropped."""

    min_grab_timeout_ms = 6000    # trigger (SW8) + picture transfer (RB): the fleet never gives it less

    def __init__(self, identity: CameraIdentity, cfg: dict[str, Any]) -> None:
        self.identity = identity
        self._cfg = dict(cfg)
        self._lock = threading.RLock()
        self._session: NativeSession | None = None
        self._closed = False
        self._counter = 0
        self._applied: AppliedSettings | None = None
        self._live: tuple[float, Frame] | None = None
        self._stats: dict[str, Any] = {"triggers": 0, "reads": 0, "errors": 0, "reconnects": 0, "last_error": "",
                                       "trigger_ms": None, "read_ms": None, "checksum": None, "logged_in": False}

    @property
    def closed(self) -> bool:
        return self._closed

    def _connect(self) -> NativeSession:
        if self._session is not None and self._session.connected:
            return self._session
        if self._session is not None:
            self._stats["reconnects"] += 1
        self._session = NativeSession(self._cfg["host"], int(self._cfg.get("port") or NATIVE_PORT),
                                      self._cfg.get("user") or "admin", self._cfg.get("password") or "").connect()
        self._stats["logged_in"] = True
        return self._session

    def _run(self, fn: Any) -> Any:
        """fn(session) with one reconnect when the session had dropped."""
        for attempt in (1, 2):
            session = self._connect()
            try:
                return fn(session)
            except NativeModeError as exc:
                if exc.code == "connect" and attempt == 1:
                    session.close()
                    continue
                raise

    def _frame(self, data: bytes, meta: dict[str, Any], status: FrameStatus, **more: Any) -> Frame:
        image = decode_bmp(data)
        self._counter += 1
        return Frame(image=image, frame_id=self._counter, timestamp_ns=time.time_ns(), camera_serial=self.identity.serial,
                     status=status, settings_hash=self._applied.settings_sha256 if self._applied else None,
                     meta={"source": f"insight:{self._cfg['host']}", "defect": None, **meta, **more})

    def grab(self, timeout_ms: int = 1000) -> Frame:
        serial = self.identity.serial
        with self._lock:
            if self._closed:
                raise RuntimeError(f"camera handle {serial} is closed")
            trigger = (self._cfg.get("trigger") or "sw8").lower() != "none"
            timeout_s = max(1.0, timeout_ms / 1000.0)
            t0 = time.monotonic()
            try:
                if trigger:
                    self._run(lambda s: s.trigger(timeout_s))
                    self._stats["triggers"] += 1
                t1 = time.monotonic()
                data, meta = self._run(lambda s: s.read_image(max(5.0, timeout_s)))
                t2 = time.monotonic()
            except NativeModeError as exc:
                self._stats["errors"] += 1
                self._stats["last_error"] = str(exc)
                code = "insight-login" if exc.login else f"insight-{exc.code or 'error'}"
                action = ("Check the user name and password (the user needs Full Access)." if exc.login else
                          "Put the In-Sight Online and set its job's AcquireImage trigger to Network or Manual."
                          if exc.code == "trigger" else "Check the camera's network cable and power, then retry.")
                return failed_frame(serial, FrameStatus.TIMEOUT, str(exc), code=code, action=action)
            self._stats.update(reads=self._stats["reads"] + 1, trigger_ms=round((t1 - t0) * 1000.0, 1) if trigger
                               else None, read_ms=round((t2 - t1) * 1000.0, 1), checksum=meta.get("checksum"))
            if meta.get("checksum") == "mismatch" and self._cfg.get("verify_checksum", True):
                self._stats["errors"] += 1
                return failed_frame(serial, FrameStatus.INCOMPLETE, f"picture checksum mismatch (camera "
                                    f"{meta.get('checksum_sent')}, computed {meta.get('checksum_computed')})",
                                    code="insight-checksum", action="Retry; check the network if this repeats.")
            try:
                return self._frame(data, meta, FrameStatus.OK if PROVEN else FrameStatus.NON_PRODUCTION,
                                   fresh=trigger, trigger_ms=self._stats["trigger_ms"], read_ms=self._stats["read_ms"],
                                   proven=PROVEN)
            except ValueError as exc:
                return failed_frame(serial, FrameStatus.INCOMPLETE, str(exc), code="insight-image")

    def latest(self, max_wait_ms: int = 3000) -> Frame | None:
        """Current image without triggering (live view), read at most once a second."""
        with self._lock:
            if self._live is not None and time.monotonic() - self._live[0] < LIVE_MIN_PERIOD_S:
                return self._live[1]
            try:
                data, meta = self._run(lambda s: s.read_image(max(3.0, max_wait_ms / 1000.0)))
                frame = self._frame(data, meta, FrameStatus.NON_PRODUCTION, fresh=False, live=True)
            except (NativeModeError, ValueError) as exc:
                self._stats["errors"] += 1
                self._stats["last_error"] = str(exc)
                return None
            self._live = (time.monotonic(), frame)
            return frame

    def diagnostics(self) -> dict[str, Any]:
        with self._lock:
            online = None
            try:
                online = self._run(lambda s: s.online())
            except NativeModeError as exc:
                self._stats["last_error"] = str(exc)
            return {"host": self._cfg["host"], "port": int(self._cfg.get("port") or NATIVE_PORT),
                    "user": self._cfg.get("user") or "admin", "trigger": self._cfg.get("trigger") or "sw8",
                    "online": online, "proven": PROVEN, **self._stats}

    def controls(self) -> dict[str, Any]:
        d = self.diagnostics()
        return {"device": self.identity.model, "path": f"{d['host']}:{d['port']}", "modes": [], "format": {},
                "controls": {}, "error": d.get("last_error", ""), "frames": d.get("reads"),
                "note": "In-Sight settings (exposure, light, tools) live in the camera's job; change them in the "
                        "Cognex software. The live view shows the camera's current picture and never triggers it."}

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        requested = dict(profile.features)
        read_back = {k: None for k in requested}
        self._applied = AppliedSettings(requested=requested, read_back=read_back,
                                        mismatches={k: (v, None) for k, v in requested.items()},
                                        settings_sha256=settings_digest(read_back))
        return self._applied

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._session is not None:
                self._session.close()


def public(item: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in item.items() if k != "password"}
    out["has_password"] = bool(item.get("password"))
    return out


class InSightDriver:
    """Cognex In-Sight cameras added by IP address (<data_dir>/fleet/insight_cameras.json)."""

    driver_id = "insight"

    def __init__(self, config_path: Path | None = None) -> None:
        self._path = config_path
        self._lock = threading.Lock()

    def configured(self) -> list[dict[str, Any]]:
        if self._path is None or not self._path.is_file():
            return []
        try:
            return [dict(x) for x in json.loads(self._path.read_text(encoding="utf-8")) if x.get("host")]
        except Exception as exc:  # noqa: BLE001
            log.error("In-Sight list %s unreadable: %s", self._path, exc)
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        assert self._path is not None
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, indent=1), encoding="utf-8")
        tmp.replace(self._path)

    def add(self, host: str, user: str = "admin", password: str | None = None, name: str = "", *,
            port: int = NATIVE_PORT, trigger: str = "sw8") -> dict[str, Any]:
        """Log in once (proves address and password), read GI for the serial number, remember the camera."""
        host = host.strip()
        if not re.fullmatch(r"[A-Za-z0-9.\-]{1,253}", host):
            raise ValueError("Enter the camera's IP address or host name")
        if self._path is None:
            raise ValueError("no configuration file for In-Sight cameras")
        own = _own_port(host, port)
        if own:
            raise ValueError(f"{host}:{port} is {own}, not a camera: enter the In-Sight's own IP address (port 23)")
        old = next((i for i in self.configured() if i["host"] == host and int(i.get("port", NATIVE_PORT)) == port), {})
        password = old.get("password", "") if password is None else password
        session = NativeSession(host, port, user or "admin", password).connect()
        try:
            info = session.info()
            online = session.online()
        finally:
            session.close()
        serial = (info.get("serial") or "").strip()
        if not serial:
            raise NativeModeError(f"In-Sight {host} did not report a serial number (GI)", "info")
        entry = {"host": host, "port": int(port), "user": user or "admin", "password": password,
                 "name": name.strip() or f"In-Sight {session.model or host}", "trigger": "none" if trigger == "none"
                 else "sw8", "serial": serial, "model": session.model, "mac": info.get("mac", ""),
                 "firmware": info.get("firmware", ""), "verify_checksum": True}
        with self._lock:
            items = [i for i in self.configured() if i.get("serial") != serial and i["host"] != host]
            items.append(entry)
            self._save(items)
        return {**public(entry), "online": online}

    def remove(self, serial: str) -> bool:
        with self._lock:
            items = self.configured()
            keep = [i for i in items if i.get("serial") != serial]
            if len(keep) == len(items):
                return False
            self._save(keep)
            return True

    def info(self) -> DriverInfo:
        n = len(self.configured())
        return DriverInfo(driver_id=self.driver_id, label="Cognex In-Sight (Native Mode)", installed=True, ready=True,
                          version="Native Mode over Telnet", production=PROVEN,
                          notes=f"{n} configured. Added by IP address; triggered with SW8, picture read with RB. "
                                + ("" if PROVEN else f"Test mode only: {UNPROVEN_NOTE}."))

    def _identity(self, item: dict[str, Any]) -> CameraIdentity:
        return CameraIdentity(serial=str(item["serial"]), vendor="Cognex",
                              model=f"In-Sight {item.get('model')}".strip() if item.get("model") else "In-Sight",
                              driver_id=self.driver_id, mac=item.get("mac") or None,
                              firmware=item.get("firmware") or None, user_id=item.get("name") or None,
                              ip=item["host"], interface=f"telnet {item['host']}:{item.get('port', NATIVE_PORT)}",
                              strength=IdentityStrength.STRONG, production_allowed=PROVEN)

    def _probe(self, item: dict[str, Any]) -> CameraInfo:
        details: dict[str, Any] = {"host": item["host"], "port": item.get("port", NATIVE_PORT), "name": item.get("name"),
                                   "trigger": item.get("trigger", "sw8"), "proven": PROVEN,
                                   "has_password": bool(item.get("password"))}
        own = _own_port(item["host"], int(item.get("port") or NATIVE_PORT))
        if own:
            # this station's own web page or PLC (Modbus) port: never connected to (a login line on the Modbus port is
            # logged by the Modbus server as a foreign client - QA3 / lane TIDYB)
            details["error"] = f"this address is {own}, not a camera"
            return CameraInfo(identity=self._identity(item), reachable=False, status="not-detected", details=details)
        try:
            session = NativeSession(item["host"], int(item.get("port") or NATIVE_PORT), item.get("user") or "admin",
                                    item.get("password") or "", timeout_s=2.0).connect()
            try:
                info = session.info(2.0)
                details["online"] = session.online()
            finally:
                session.close()
            if info.get("serial") and info["serial"] != item["serial"]:
                details["error"] = (f"a different In-Sight answers at {item['host']} (serial {info['serial']}, "
                                    f"expected {item['serial']})")
                return CameraInfo(identity=self._identity(item), reachable=False, status="not-detected", details=details)
            return CameraInfo(identity=self._identity(item), reachable=True, status="ok", details=details)
        except NativeModeError as exc:
            details["error"] = str(exc)
            return CameraInfo(identity=self._identity(item), reachable=False,
                              status="in-use" if exc.login else "not-detected", details=details)

    def discover(self) -> list[CameraInfo]:
        items = self.configured()
        if not items:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(items)), thread_name_prefix="clcv-insight") as pool:
            return list(pool.map(self._probe, items))

    def diagnose(self, serial: str) -> dict[str, Any]:
        item = next((i for i in self.configured() if i.get("serial") == serial), None)
        if item is None:
            raise CameraNotFoundError(f"In-Sight {serial} is not configured")
        info = self._probe(item)
        return {"reachable": info.reachable, **info.details}

    def open(self, serial: str) -> InSightHandle:
        item = next((i for i in self.configured() if i.get("serial") == serial), None)
        if item is None:
            raise CameraNotFoundError(f"In-Sight {serial} is not configured")
        handle = InSightHandle(self._identity(item), item)
        try:
            with handle._lock:
                handle._connect()
        except NativeModeError as exc:
            handle.close()
            raise CameraUnavailableError(str(exc)) from exc
        return handle


def _own_port(host: str, port: int) -> str | None:
    """'this station's own web page' / '... PLC (Modbus) port' when host:port is this station on this PC, else None."""
    try:
        from ..fleet.usbbusy import own_service
    except ImportError:  # pragma: no cover - the fleet package is always there in the app
        return None
    return own_service(f"tcp://{host}:{int(port)}/")
