"""Stand-ins for camera kinds that are not on this PC: In-Sight (Native Mode), ONVIF camera (WS-Discovery + SOAP),
RTSP camera (MJPEG over RTP, RFC 2435, interleaved in the RTSP TCP connection) and a GigE Vision discovery module.

Used by the tests (tests/test_cams_*.py) and the demo server for the Cameras page. Everything listens on 127.0.0.1
with an ephemeral port; nothing here talks to a real device. They implement the documented behaviour the drivers
depend on (see insight.py, onvif.py, rtsp.py) - passing against them proves the drivers' logic, not a real camera.
"""
from __future__ import annotations

import base64
import copy
import datetime as dt
import hashlib
import http.server
import ipaddress
import re
import socket
import socketserver
import struct
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from .insight import crc16


def test_pattern(counter: int, size: tuple[int, int] = (320, 240), colour: bool = True, label: str = "") -> np.ndarray:
    """A picture that changes with counter (moving bar + number), so a fresh frame is visible as such."""
    w, h = size
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = (40, 60, 80) if colour else (70, 70, 70)
    x = (counter * 13) % max(1, w - 40)
    cv2.rectangle(img, (x, h // 3), (x + 40, 2 * h // 3), (40, 200, 240) if colour else (220, 220, 220), -1)
    cv2.putText(img, f"{label}{counter}", (8, h - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
    return img


class _TcpServer:
    def __init__(self, host: str, port: int) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, port))
        self._sock.listen(8)
        self.host, self.port = self._sock.getsockname()
        self._stop = threading.Event()
        self._clients: list[socket.socket] = []
        self._thread = threading.Thread(target=self._accept, daemon=True, name=f"emu-{type(self).__name__}")

    def start(self) -> "_TcpServer":
        self._thread.start()
        return self

    def __enter__(self) -> Any:
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def _accept(self) -> None:
        self._sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except (socket.timeout, OSError):
                continue
            self._clients.append(conn)
            threading.Thread(target=self._serve_safe, args=(conn,), daemon=True).start()

    def _serve_safe(self, conn: socket.socket) -> None:
        try:
            self.serve(conn)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def serve(self, conn: socket.socket) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def drop_clients(self) -> None:
        """Cut every open connection (the drivers must reconnect)."""
        for c in list(self._clients):
            try:
                c.shutdown(socket.SHUT_RDWR)
                c.close()
            except OSError:
                pass
        self._clients.clear()

    def stop(self) -> None:
        self._stop.set()
        self.drop_clients()
        try:
            self._sock.close()
        except OSError:
            pass


def _readline(conn: socket.socket, buf: bytearray) -> str | None:
    while b"\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            return None
        buf.extend(chunk)
    i = buf.index(b"\n")
    line = bytes(buf[:i]).decode("latin-1").strip("\r")
    del buf[:i + 1]
    return line


# ---------------------------------------------------------------------- Cognex In-Sight (Native Mode)
class FakeInSightServer(_TcpServer):
    """Native Mode server: banner, User/Password login, GI, GO, SO, SW8/SE8, RB/RI (BMP as hex + CRC-16)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, *, users: dict[str, str] | None = None,
                 full_access: set[str] | None = None, model: str = "8402M", serial: str = "1A2345XF0001",
                 mac: str = "00:d0:24:12:34:56", online: bool = True, size: tuple[int, int] = (320, 240),
                 colour: bool = False, image_fn: Callable[[int], np.ndarray] | None = None) -> None:
        super().__init__(host, port)
        self.users = {"admin": ""} if users is None else dict(users)
        self.full_access = {"admin"} if full_access is None else set(full_access)
        self.model, self.serial, self.mac = model, serial, mac
        self.online = online
        self.size, self.colour = size, colour
        self._image_fn = image_fn
        self.counter = 0
        self.corrupt_checksum = False
        self.trigger_delay_s = 0.0
        self.stats = {"logins": 0, "failed_logins": 0, "triggers": 0, "reads": 0, "commands": []}
        self._lock = threading.Lock()
        self._image = self._render()

    def _render(self) -> np.ndarray:
        if self._image_fn is not None:
            return self._image_fn(self.counter)
        img = test_pattern(self.counter, self.size, self.colour, "IS ")
        return img if self.colour else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    def bmp(self) -> bytes:
        ok, data = cv2.imencode(".bmp", self._image)
        assert ok
        return data.tobytes()

    def serve(self, conn: socket.socket) -> None:
        buf = bytearray()
        conn.sendall(f"Welcome to In-Sight(tm) {self.model} Session 0\r\nUser: ".encode())
        user = _readline(conn, buf)
        if user is None:
            return
        conn.sendall(b"Password: ")
        password = _readline(conn, buf)
        if password is None:
            return
        if user not in self.users or self.users[user] != password:
            self.stats["failed_logins"] += 1
            conn.sendall(b"Invalid Password\r\n")
            return
        self.stats["logins"] += 1
        conn.sendall(b"User Logged In\r\n")
        while not self._stop.is_set():
            line = _readline(conn, buf)
            if line is None:
                return
            cmd = line.strip().upper()
            self.stats["commands"].append(cmd)
            conn.sendall(self.answer(cmd, user))

    def answer(self, cmd: str, user: str) -> bytes:
        full = user in self.full_access
        if cmd == "GI":
            return (f"1\r\n{self.serial}\r\n6.1.3 (fake)\r\n6.1.0\r\n{self.mac}\r\nNov 25 2026\r\n").encode()
        if cmd == "GO":
            return b"1\r\n" if self.online else b"0\r\n"
        if cmd in ("SO1", "SO0"):
            if not full:
                return b"-6\r\n"
            self.online = cmd == "SO1"
            return b"1\r\n"
        if cmd in ("SW8", "SE8"):
            if not full:
                return b"-6\r\n"
            if not self.online:
                return b"-2\r\n"
            time.sleep(self.trigger_delay_s)
            with self._lock:
                self.counter += 1
                self.stats["triggers"] += 1
                self._image = self._render()
            return b"1\r\n"
        if cmd in ("RB", "RI"):
            with self._lock:
                data = self.bmp()
                self.stats["reads"] += 1
            hexed = data.hex().upper().encode()
            lines = [hexed[i:i + 80] for i in range(0, len(hexed), 80)]
            crc = crc16(hexed) ^ (0x1111 if self.corrupt_checksum else 0)
            return b"1\r\n" + str(len(data)).encode() + b"\r\n" + b"\r\n".join(lines) + b"\r\n" + \
                f"{crc:04X}\r\n".encode()
        return b"0\r\n"


# ---------------------------------------------------------------------- RTSP (MJPEG over RTP, RFC 2435)
def jpeg_parts(jpeg: bytes) -> tuple[int, int, list[bytes], bytes]:
    """(width, height, quantisation tables, entropy-coded scan) of a baseline JPEG."""
    i, tables, width, height = 2, {}, 0, 0
    while i < len(jpeg):
        if jpeg[i] != 0xFF:
            raise ValueError("bad JPEG marker")
        marker = jpeg[i + 1]
        length = struct.unpack(">H", jpeg[i + 2:i + 4])[0]
        seg = jpeg[i + 4:i + 2 + length]
        if marker == 0xDB:
            j = 0
            while j < len(seg):
                tables[seg[j] & 0x0F] = seg[j + 1:j + 65]
                j += 65
        elif marker == 0xC0:
            height, width = struct.unpack(">HH", seg[1:5])
        elif marker == 0xDA:
            start = i + 2 + length
            end = jpeg.rindex(b"\xff\xd9")
            return width, height, [tables[k] for k in sorted(tables)], jpeg[start:end]
        i += 2 + length
    raise ValueError("no scan in JPEG")


def rtp_jpeg_packets(jpeg: bytes, seq: int, timestamp: int, ssrc: int = 0x1234ABCD,
                     mtu: int = 1400) -> tuple[list[bytes], int]:
    width, height, tables, scan = jpeg_parts(jpeg)
    qheader = struct.pack(">BBH", 0, 0, 64 * len(tables)) + b"".join(tables)
    packets, offset = [], 0
    while offset < len(scan):
        head = struct.pack(">B", 0) + struct.pack(">I", offset)[1:] + struct.pack(">BBBB", 1, 255, width // 8,
                                                                                   height // 8)
        extra = qheader if offset == 0 else b""
        room = mtu - len(head) - len(extra)
        chunk = scan[offset:offset + room]
        last = offset + len(chunk) >= len(scan)
        rtp = struct.pack(">BBHII", 0x80, (0x80 if last else 0) | 26, seq & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc)
        packets.append(rtp + head + extra + chunk)
        offset += len(chunk)
        seq += 1
    return packets, seq


class FakeRtspServer(_TcpServer):
    """RTSP server streaming MJPEG over RTP inside the RTSP TCP connection (rtsp_transport tcp).
    UDP SETUP is refused with 461 (clients fall back to TCP)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, *, size: tuple[int, int] = (320, 240), fps: float = 15,
                 user: str = "", password: str = "", path: str = "/stream1",
                 frame_fn: Callable[[int], np.ndarray] | None = None) -> None:
        super().__init__(host, port)
        self.size, self.fps, self.user, self.password, self.path = size, fps, user, password, path
        self._frame_fn = frame_fn or (lambda n: test_pattern(n, size, True, "RTSP "))
        self.stats = {"sessions": 0, "frames": 0, "unauthorised": 0, "udp_refused": 0}

    @property
    def url(self) -> str:
        return f"rtsp://{self.host}:{self.port}{self.path}"

    def _authorised(self, headers: dict[str, str]) -> bool:
        if not self.user:
            return True
        want = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        return headers.get("authorization", "") == want

    def serve(self, conn: socket.socket) -> None:
        buf = bytearray()
        send_lock = threading.Lock()
        playing = threading.Event()
        session = f"{int(time.time() * 1000) & 0xFFFFFFF:08X}"
        while not self._stop.is_set():
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    playing.clear()
                    return
                buf.extend(chunk)
                while buf[:1] == b"$" and len(buf) >= 4:          # RTCP from the client: skip it
                    n = struct.unpack(">H", buf[2:4])[0]
                    if len(buf) < 4 + n:
                        break
                    del buf[:4 + n]
            head, _, rest = bytes(buf).partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            headers = {k.strip().lower(): v.strip() for k, v in (l.split(":", 1) for l in lines[1:] if ":" in l)}
            body_len = int(headers.get("content-length", 0))
            buf = bytearray(rest[body_len:])
            method, url = lines[0].split(" ")[:2]
            cseq = headers.get("cseq", "0")

            def reply(status: str, extra: str = "", body: str = "", cseq: str = cseq) -> None:
                msg = f"RTSP/1.0 {status}\r\nCSeq: {cseq}\r\n{extra}"
                if body:
                    msg += f"Content-Length: {len(body)}\r\n"
                with send_lock:
                    conn.sendall((msg + "\r\n" + body).encode())

            if method not in ("OPTIONS",) and not self._authorised(headers):
                self.stats["unauthorised"] += 1
                reply("401 Unauthorized", 'WWW-Authenticate: Basic realm="fake"\r\n')
                continue
            if method == "OPTIONS":
                reply("200 OK", "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER\r\n")
            elif method == "DESCRIBE":
                if not url.split("?")[0].rstrip("/").endswith(self.path.rstrip("/")):
                    reply("404 Not Found")
                    continue
                sdp = ("v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=Fake camera\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\n"
                       "m=video 0 RTP/AVP 26\r\na=control:track1\r\n")
                reply("200 OK", f"Content-Type: application/sdp\r\nContent-Base: {self.url}/\r\n", sdp)
            elif method == "SETUP":
                transport = headers.get("transport", "")
                if "TCP" not in transport.upper():
                    self.stats["udp_refused"] += 1
                    reply("461 Unsupported Transport")
                    continue
                reply("200 OK", f"Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\nSession: {session};timeout=60\r\n")
            elif method == "PLAY":
                reply("200 OK", f"Session: {session}\r\nRange: npt=0.000-\r\n")
                if not playing.is_set():
                    playing.set()
                    self.stats["sessions"] += 1
                    threading.Thread(target=self._stream, args=(conn, send_lock, playing), daemon=True).start()
            elif method == "TEARDOWN":
                playing.clear()
                reply("200 OK", f"Session: {session}\r\n")
                return
            else:
                reply("200 OK", f"Session: {session}\r\n")

    def _stream(self, conn: socket.socket, lock: threading.Lock, playing: threading.Event) -> None:
        seq, n, period = 1, 0, 1.0 / max(1.0, self.fps)
        t0 = time.monotonic()
        while playing.is_set() and not self._stop.is_set():
            img = self._frame_fn(n)
            ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80, cv2.IMWRITE_JPEG_SAMPLING_FACTOR,
                                                 cv2.IMWRITE_JPEG_SAMPLING_FACTOR_420])
            packets, seq = rtp_jpeg_packets(jpg.tobytes(), seq, int((time.monotonic() - t0) * 90000))
            try:
                with lock:
                    for p in packets:
                        conn.sendall(b"$\x00" + struct.pack(">H", len(p)) + p)
            except OSError:
                return
            self.stats["frames"] += 1
            n += 1
            time.sleep(max(0.0, t0 + n * period - time.monotonic()))


# ---------------------------------------------------------------------- ONVIF camera
_ONVIF_NS = {"s": "http://www.w3.org/2003/05/soap-envelope",
             "wsse": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd",
             "wsu": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"}


class FakeOnvifCamera:
    """ONVIF Device + Media service (SOAP 1.2 over HTTP, WS-UsernameToken digest), a Basic-auth snapshot URL and a
    WS-Discovery responder on a unicast UDP port (tests send the probe there instead of the multicast group)."""

    def __init__(self, *, user: str = "admin", password: str = "secret", rtsp_url: str = "",
                 manufacturer: str = "FakeVision", model: str = "FV-IP200", serial: str = "FV200-0001",
                 name: str = "Fake IP camera", clock_offset_s: float = 0.0, size: tuple[int, int] = (640, 480),
                 host: str = "127.0.0.1") -> None:
        self.host = host
        self.user, self.password = user, password
        self.rtsp_url = rtsp_url
        self.manufacturer, self.model, self.serial, self.name = manufacturer, model, serial, name
        self.clock_offset_s = clock_offset_s
        self.size = size
        self.snapshots = 0
        self.requests: list[str] = []
        self.denied = 0
        cam = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:  # snapshot
                want = "Basic " + base64.b64encode(f"{cam.user}:{cam.password}".encode()).decode()
                if self.path.split("?")[0] != "/snapshot.jpg":
                    self.send_error(404)
                    return
                if self.headers.get("Authorization", "") != want:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="fake"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                cam.snapshots += 1
                ok, jpg = cv2.imencode(".jpg", test_pattern(cam.snapshots, cam.size, True, "SNAP "))
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg.tobytes())

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                status, xml = cam.soap(body)
                data = xml.encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._http = socketserver.ThreadingTCPServer((host, 0), Handler)
        self._http.daemon_threads = True
        self.port = self._http.server_address[1]
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp.bind((host, 0))
        self.discovery_port = self._udp.getsockname()[1]
        self._stop = threading.Event()

    @property
    def xaddr(self) -> str:
        return f"http://{self.host}:{self.port}/onvif/device_service"

    @property
    def snapshot_url(self) -> str:
        return f"http://{self.host}:{self.port}/snapshot.jpg"

    def start(self) -> "FakeOnvifCamera":
        threading.Thread(target=self._http.serve_forever, daemon=True).start()
        threading.Thread(target=self._discovery, daemon=True).start()
        return self

    def __enter__(self) -> "FakeOnvifCamera":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def stop(self) -> None:
        self._stop.set()
        self._http.shutdown()
        self._http.server_close()
        self._udp.close()

    def _discovery(self) -> None:
        self._udp.settimeout(0.2)
        while not self._stop.is_set():
            try:
                data, sender = self._udp.recvfrom(65535)
            except (socket.timeout, OSError):
                continue
            m = re.search(rb"<[\w:]*MessageID>([^<]+)<", data)
            if b"Probe" not in data or m is None:
                continue
            reply = (
                '<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                'xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
                'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"><s:Header>'
                f'<a:RelatesTo>{m.group(1).decode()}</a:RelatesTo>'
                '<a:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/ProbeMatches</a:Action></s:Header>'
                '<s:Body><d:ProbeMatches><d:ProbeMatch><a:EndpointReference>'
                f'<a:Address>urn:uuid:fake-{self.serial}</a:Address></a:EndpointReference>'
                '<d:Types>dn:NetworkVideoTransmitter</d:Types>'
                f'<d:Scopes>onvif://www.onvif.org/name/{self.name.replace(" ", "_")} '
                f'onvif://www.onvif.org/hardware/{self.model} onvif://www.onvif.org/location/line_1</d:Scopes>'
                f'<d:XAddrs>{self.xaddr}</d:XAddrs><d:MetadataVersion>1</d:MetadataVersion>'
                '</d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>')
            try:
                self._udp.sendto(reply.encode(), sender)
            except OSError:
                pass

    def _check_token(self, root: ET.Element) -> bool:
        tok = root.find(".//wsse:UsernameToken", _ONVIF_NS)
        if tok is None:
            return False
        user = tok.findtext("wsse:Username", "", _ONVIF_NS)
        digest = tok.findtext("wsse:Password", "", _ONVIF_NS)
        nonce = base64.b64decode(tok.findtext("wsse:Nonce", "", _ONVIF_NS) or "")
        created = tok.findtext("wsu:Created", "", _ONVIF_NS)
        want = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.password.encode()).digest()).decode()
        try:
            when = dt.datetime.strptime(created[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            return False
        camera_now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=self.clock_offset_s)
        fresh = abs((camera_now - when).total_seconds()) < 60
        return user == self.user and digest == want and fresh

    def soap(self, body: bytes) -> tuple[int, str]:
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            return 400, self._fault("ter:InvalidArgVal", "not XML")
        payload = root.find("s:Body", _ONVIF_NS)
        action = payload[0].tag.split("}")[-1] if payload is not None and len(payload) else ""
        self.requests.append(action)
        if action != "GetSystemDateAndTime" and not self._check_token(root):
            self.denied += 1
            return 400, self._fault("ter:NotAuthorized", "Sender not Authorized")
        tt = 'xmlns:tt="http://www.onvif.org/ver10/schema"'
        if action == "GetSystemDateAndTime":
            now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=self.clock_offset_s)
            inner = (f'<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:UTCDateTime><tt:Time>'
                     f'<tt:Hour>{now.hour}</tt:Hour><tt:Minute>{now.minute}</tt:Minute><tt:Second>{now.second}'
                     f'</tt:Second></tt:Time><tt:Date><tt:Year>{now.year}</tt:Year><tt:Month>{now.month}</tt:Month>'
                     f'<tt:Day>{now.day}</tt:Day></tt:Date></tt:UTCDateTime></tds:SystemDateAndTime>'
                     '</tds:GetSystemDateAndTimeResponse>')
        elif action == "GetDeviceInformation":
            inner = (f'<tds:GetDeviceInformationResponse><tds:Manufacturer>{self.manufacturer}</tds:Manufacturer>'
                     f'<tds:Model>{self.model}</tds:Model><tds:FirmwareVersion>1.2.3</tds:FirmwareVersion>'
                     f'<tds:SerialNumber>{self.serial}</tds:SerialNumber><tds:HardwareId>HW1</tds:HardwareId>'
                     '</tds:GetDeviceInformationResponse>')
        elif action == "GetCapabilities":
            inner = (f'<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Media><tt:XAddr>'
                     f'http://{self.host}:{self.port}/onvif/media_service</tt:XAddr></tt:Media></tds:Capabilities>'
                     '</tds:GetCapabilitiesResponse>')
        elif action == "GetProfiles":
            inner = ('<trt:GetProfilesResponse>'
                     '<trt:Profiles token="main"><tt:Name>mainStream</tt:Name><tt:VideoEncoderConfiguration>'
                     '<tt:Encoding>JPEG</tt:Encoding><tt:Resolution><tt:Width>640</tt:Width><tt:Height>480'
                     '</tt:Height></tt:Resolution><tt:RateControl><tt:FrameRateLimit>15</tt:FrameRateLimit>'
                     '</tt:RateControl></tt:VideoEncoderConfiguration></trt:Profiles>'
                     '<trt:Profiles token="sub"><tt:Name>subStream</tt:Name><tt:VideoEncoderConfiguration>'
                     '<tt:Encoding>H264</tt:Encoding><tt:Resolution><tt:Width>320</tt:Width><tt:Height>240'
                     '</tt:Height></tt:Resolution></tt:VideoEncoderConfiguration></trt:Profiles>'
                     '</trt:GetProfilesResponse>')
        elif action == "GetStreamUri":
            uri = self.rtsp_url or "rtsp://127.0.0.1:8554/stream1"
            inner = f'<trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>{uri}</tt:Uri></trt:MediaUri></trt:GetStreamUriResponse>'
        elif action == "GetSnapshotUri":
            inner = (f'<trt:GetSnapshotUriResponse><trt:MediaUri><tt:Uri>{self.snapshot_url}</tt:Uri></trt:MediaUri>'
                     '</trt:GetSnapshotUriResponse>')
        else:
            return 400, self._fault("ter:ActionNotSupported", action)
        return 200, ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                     'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
                     f'{tt}><s:Body>{inner}</s:Body></s:Envelope>')

    @staticmethod
    def _fault(code: str, text: str) -> str:
        return ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                'xmlns:ter="http://www.onvif.org/ver10/error"><s:Body><s:Fault><s:Code><s:Value>s:Sender</s:Value>'
                f'<s:Subcode><s:Value>{code}</s:Value></s:Subcode></s:Code><s:Reason><s:Text xml:lang="en">{text}'
                '</s:Text></s:Reason></s:Fault></s:Body></s:Envelope>')


# ---------------------------------------------------------------------- GigE Vision discovery stand-in
class FakeGigEDiscovery:
    """Stand-in for clcvision.acquisition.gige.discovery (contract in CAMERA-BRIEF.md) until lane GIGE merges.
    Devices are plain dicts with the GigEDevice fields; force_ip moves a device and records the call."""

    def __init__(self, devices: list[dict[str, Any]] | None = None) -> None:
        self.devices = [self._fill(d) for d in (devices or [])]
        self.force_calls: list[dict[str, Any]] = []
        self.unicast: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _fill(d: dict[str, Any]) -> dict[str, Any]:
        d = {"vendor": "", "model": "", "serial": "", "user_name": "", "mac": "", "ip": "", "subnet": "255.255.0.0",
             "gateway": "0.0.0.0", "ip_config": {"persistent": False, "dhcp": False, "lla": True},
             "interface_ip": "", "interface_mask": "", "reachable": True, "suggested_ip": None,
             "spec_version": "2.0", "device_version": "1.0", "status": "ok", **d}
        FakeGigEDiscovery._classify(d)
        return d

    @staticmethod
    def _classify(d: dict[str, Any]) -> None:
        if not d.get("interface_ip") or not d.get("interface_mask"):
            return
        net = ipaddress.IPv4Network(f"{d['interface_ip']}/{d['interface_mask']}", strict=False)
        inside = ipaddress.IPv4Address(d["ip"]) in net
        d["reachable"] = inside
        if d.get("status") != "in-use":
            d["status"] = "ok" if inside else "wrong-subnet"
        if not inside:
            hosts = list(net.hosts())
            d["suggested_ip"] = str(hosts[min(len(hosts) - 1, 199)]) if hosts else None
        else:
            d["suggested_ip"] = None

    def discover(self, timeout_s: float = 0.8, interfaces: list[str] | None = None) -> list[dict[str, Any]]:
        return [copy.deepcopy(d) for d in self.devices]

    def discover_ip(self, ip: str, timeout_s: float = 0.8) -> dict[str, Any] | None:
        for d in self.devices + list(self.unicast.values()):
            if d["ip"] == ip:
                return copy.deepcopy(d)
        return None

    def force_ip(self, mac: str, ip: str, subnet: str, gateway: str = "0.0.0.0", interface_ip: str | None = None,
                 timeout_s: float = 2.0) -> bool:
        self.force_calls.append({"mac": mac, "ip": ip, "subnet": subnet, "gateway": gateway,
                                 "interface_ip": interface_ip})
        for d in self.devices:
            if d["mac"].lower() == mac.lower():
                d.update(ip=ip, subnet=subnet, gateway=gateway)
                d["status"] = "ok" if d["status"] == "wrong-subnet" else d["status"]
                self._classify(d)
                return True
        return False



class _FakeNodes:
    """GenICam-like features of the emulated GigE camera (NodeAccess with limits/entries)."""

    SPEC: dict[str, tuple[str, Any, Any, Any]] = {
        "ExposureTime": ("float", 5000.0, 20.0, 1_000_000.0), "ExposureAuto": ("enum", "Off", ["Off", "Once", "Continuous"], None),
        "Gain": ("float", 0.0, 0.0, 24.0), "GainAuto": ("enum", "Off", ["Off", "Continuous"], None),
        "PixelFormat": ("enum", "Mono8", ["Mono8", "Mono10", "BayerRG8"], None), "Width": ("int", 640, 64, 640),
        "Height": ("int", 480, 64, 480), "TriggerSelector": ("enum", "FrameStart", ["FrameStart"], None),
        "TriggerMode": ("enum", "On", ["Off", "On"], None), "TriggerSource": ("enum", "Software",
                                                                          ["Software", "Line0", "Line1"], None),
        "GevSCPSPacketSize": ("int", 1500, 576, 9000), "AcquisitionFrameRate": ("float", 10.0, 1.0, 30.0),
    }

    def __init__(self) -> None:
        self.values = {k: v[1] for k, v in self.SPEC.items()}

    def available(self, name: str) -> bool:
        return name in self.SPEC

    def writable(self, name: str) -> bool:
        return name in self.SPEC

    def kind(self, name: str) -> str:
        return self.SPEC[name][0]

    def read(self, name: str) -> Any:
        return self.values[name]

    def write(self, name: str, value: Any) -> None:
        kind, _, lo, hi = self.SPEC[name]
        if kind == "enum":
            if value not in lo:
                raise ValueError(f"{name}: {value!r} not in {lo}")
            self.values[name] = value
        else:
            v = float(value) if kind == "float" else int(round(float(value)))
            self.values[name] = max(lo, min(hi, v))

    def increment(self, name: str) -> Any:
        return 1 if self.SPEC[name][0] == "int" else None

    def execute(self, name: str) -> None:
        pass

    def limits(self, name: str) -> tuple[float, float] | None:
        kind, _, lo, hi = self.SPEC[name]
        return (lo, hi) if kind != "enum" else None

    def entries(self, name: str) -> list[str]:
        return list(self.SPEC[name][2]) if self.SPEC[name][0] == "enum" else []


class FakeGigEHandle:
    def __init__(self, identity: Any, dev: dict[str, Any]) -> None:
        self.identity = identity
        self._dev = dev
        self.nodes = _FakeNodes()
        self._n = 0
        self._closed = False
        self._grab_ms: list[float] = []

    @property
    def closed(self) -> bool:
        return self._closed

    def _image(self) -> np.ndarray:
        img = test_pattern(self._n, (int(self.nodes.values["Width"]), int(self.nodes.values["Height"])), False, "GigE ")
        gain = 10 ** (float(self.nodes.values["Gain"]) / 20.0) * float(self.nodes.values["ExposureTime"]) / 5000.0
        return np.clip(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32) * gain, 0, 255).astype(np.uint8)

    def grab(self, timeout_ms: int = 1000) -> Any:
        from .base import Frame, FrameStatus
        t0 = time.monotonic()
        self._n += 1
        img = self._image()
        self._grab_ms.append((time.monotonic() - t0) * 1000.0)
        return Frame(image=img, frame_id=self._n, timestamp_ns=time.time_ns(), camera_serial=self.identity.serial,
                     status=FrameStatus.NON_PRODUCTION, settings_hash=None,
                     meta={"source": "gige-emulator", "defect": None, "emulated": True})

    def latest(self, max_wait_ms: int = 3000) -> Any:
        return self.grab(max_wait_ms)

    def controls(self) -> dict[str, Any]:
        from .genicam_profile import controls_view
        out = controls_view(self.nodes, device=self.identity.model, path=self._dev.get("ip", ""))
        out["frames"] = self._n
        return out

    def apply_profile(self, profile: Any) -> Any:
        from .genicam_profile import apply_features
        return apply_features(self.nodes, dict(profile.features))

    def diagnostics(self) -> dict[str, Any]:
        return {"ip": self._dev.get("ip"), "interface_ip": self._dev.get("interface_ip"),
                "interface_mask": self._dev.get("interface_mask"), "packet_size": self.nodes.values["GevSCPSPacketSize"],
                "packet_loss": 0.0, "firewall": "ok (emulated)", "jumbo": "off", "link": "1 Gbit/s (emulated)",
                "fps": self.nodes.values["AcquisitionFrameRate"], "frames": self._n}

    def close(self) -> None:
        self._closed = True


class FakeGigEDriver:
    """Emulated built-in GigE Vision driver over FakeGigEDiscovery (tests and the demo server only): lists the
    reachable devices with a strong identity, opens them as FakeGigEHandle. Never production (emulator)."""

    driver_id = "gige"

    def __init__(self, discovery: FakeGigEDiscovery) -> None:
        self.discovery = discovery

    def info(self) -> Any:
        from ..model.camera import DriverInfo
        return DriverInfo(driver_id=self.driver_id, label="GigE Vision cameras (built-in, any maker)", installed=True,
                          ready=True, version="EMULATOR", production=False,
                          notes="Emulated GigE Vision driver (tests and demo) until the real driver is merged.")

    def _identity(self, d: dict[str, Any]) -> Any:
        from ..model.camera import CameraIdentity, IdentityStrength
        return CameraIdentity(serial=str(d["serial"]), vendor=d.get("vendor") or "", model=d.get("model") or "",
                              driver_id=self.driver_id, mac=d.get("mac"), firmware=d.get("device_version"),
                              user_id=d.get("user_name") or None, ip=d.get("ip"),
                              interface=f"GigE {d.get('interface_ip') or ''}".strip(),
                              strength=IdentityStrength.STRONG, production_allowed=False)

    def discover(self) -> list[Any]:
        from ..model.camera import CameraInfo
        out = []
        for d in self.discovery.discover():
            if d.get("status") != "ok":
                continue
            out.append(CameraInfo(identity=self._identity(d), reachable=True, status="ok",
                                  details={k: d.get(k) for k in ("ip", "subnet", "interface_ip", "interface_mask",
                                                                 "mac", "user_name", "spec_version")}))
        return out

    def diagnose(self, serial: str) -> dict[str, Any]:
        d = next((x for x in self.discovery.discover() if str(x.get("serial")) == serial), None)
        if d is None:
            return {"error": "not found"}
        return {"ip": d.get("ip"), "interface_ip": d.get("interface_ip"), "interface_mask": d.get("interface_mask"),
                "packet_size": 1500, "packet_loss": 0.0, "firewall": "ok (emulated)", "jumbo": "off",
                "link": "1 Gbit/s (emulated)", "fps": 10.0}

    def open(self, serial: str) -> FakeGigEHandle:
        from .common import CameraNotFoundError
        d = next((x for x in self.discovery.discover() if str(x.get("serial")) == serial and x.get("status") == "ok"),
                 None)
        if d is None:
            raise CameraNotFoundError(f"GigE camera {serial} not found")
        return FakeGigEHandle(self._identity(d), d)
