"""ONVIF IP cameras: WS-Discovery probe and the few Device/Media calls needed to find the picture.

Plain Python (socket, urllib, xml.etree): no ONVIF package is installed or needed.

* probe(): WS-Discovery Probe for NetworkVideoTransmitter devices, sent to the multicast group 239.255.255.250:3702
  (read-only discovery: every ONVIF camera answers with its service address, XAddrs, and scopes such as its name
  and hardware). One socket per IPv4 interface address so cameras on the wired camera network answer even when the
  default route is Wi-Fi.
* OnvifClient: GetSystemDateAndTime (no login; used to correct the clock offset of the password digest),
  GetDeviceInformation, GetCapabilities (media service address), GetProfiles, GetStreamUri (RTSP over TCP) and
  GetSnapshotUri. Requests carry a WS-Security UsernameToken with PasswordDigest = Base64(SHA1(nonce + created +
  password)); cameras that want HTTP Digest instead are answered too (urllib Digest handler on a 401).

Nothing here changes a camera: only Get* requests are sent. The result is an IP camera entry (netcam.py) whose RTSP
address (preferred) or snapshot address comes from the camera itself.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import os
import re
import socket
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import unquote, urlparse

WS_DISCOVERY_ADDR = ("239.255.255.250", 3702)
NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "a": "http://schemas.xmlsoap.org/ws/2004/08/addressing",
    "d": "http://schemas.xmlsoap.org/ws/2005/04/discovery",
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tt": "http://www.onvif.org/ver10/schema",
    "wsse": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd",
    "wsu": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd",
}
PASSWORD_DIGEST = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
NONCE_ENCODING = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"
HTTP_TIMEOUT_S = 4.0


class OnvifError(RuntimeError):
    """An ONVIF request failed; .auth is True when the camera refused the user name or password."""

    def __init__(self, message: str, *, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth


@dataclass
class OnvifDevice:
    """One WS-Discovery answer."""
    address: str                       # endpoint reference (urn:uuid:...)
    xaddrs: list[str]
    ip: str
    name: str = ""
    hardware: str = ""
    location: str = ""
    scopes: list[str] = field(default_factory=list)
    types: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------- WS-Discovery
def probe_message(message_id: str | None = None) -> bytes:
    mid = message_id or f"uuid:{uuid.uuid4()}"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<s:Envelope xmlns:s="{NS["s"]}" xmlns:a="{NS["a"]}" xmlns:d="{NS["d"]}" '
        'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
        f'<s:Header><a:MessageID>{mid}</a:MessageID>'
        '<a:To s:mustUnderstand="1">urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>'
        '<a:Action s:mustUnderstand="1">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</a:Action></s:Header>'
        '<s:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></s:Body></s:Envelope>'
    ).encode("utf-8")


def _scope_value(scopes: list[str], key: str) -> str:
    for s in scopes:
        m = re.match(rf"onvif://www\.onvif\.org/{key}/(.+)$", s.strip(), re.I)
        if m:
            return unquote(m.group(1)).replace("_", " ").strip()
    return ""


def parse_probe_match(data: bytes, sender_ip: str = "") -> list[OnvifDevice]:
    """Devices in one ProbeMatches answer (malformed answers yield [])."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []
    out = []
    for m in root.iter(f"{{{NS['d']}}}ProbeMatch"):
        addr = m.findtext(f"{{{NS['a']}}}EndpointReference/{{{NS['a']}}}Address") or ""
        xaddrs = (m.findtext(f"{{{NS['d']}}}XAddrs") or "").split()
        scopes = (m.findtext(f"{{{NS['d']}}}Scopes") or "").split()
        types = (m.findtext(f"{{{NS['d']}}}Types") or "").strip()
        if not xaddrs:
            continue
        ip = urlparse(xaddrs[0]).hostname or sender_ip
        # a device answering with several addresses: prefer the one on the sender's address
        same = [x for x in xaddrs if urlparse(x).hostname == sender_ip]
        if same:
            xaddrs = same + [x for x in xaddrs if x not in same]
            ip = sender_ip
        out.append(OnvifDevice(address=addr.strip(), xaddrs=xaddrs, ip=ip or sender_ip,
                               name=_scope_value(scopes, "name"), hardware=_scope_value(scopes, "hardware"),
                               location=_scope_value(scopes, "location"), scopes=scopes, types=types))
    return out


def local_ipv4() -> list[str]:
    """IPv4 addresses of this PC (no loopback); each gets its own probe socket."""
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    return sorted(a for a in found if not a.startswith("127."))


def probe(timeout_s: float = 1.5, *, target: tuple[str, int] = WS_DISCOVERY_ADDR,
          interfaces: list[str] | None = None) -> list[OnvifDevice]:
    """WS-Discovery Probe; answers collected for timeout_s. target/interfaces exist for tests (a unicast fake)."""
    message_id = f"uuid:{uuid.uuid4()}"
    msg = probe_message(message_id)
    if interfaces is None:
        interfaces = local_ipv4() if target == WS_DISCOVERY_ADDR else ["127.0.0.1"]
    socks: list[socket.socket] = []
    for iface in interfaces or ["0.0.0.0"]:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            if iface and iface != "0.0.0.0" and target == WS_DISCOVERY_ADDR:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
            s.bind((iface if iface != "0.0.0.0" else "", 0))
            s.setblocking(False)
            s.sendto(msg, target)
            socks.append(s)
        except OSError:
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass
    devices: dict[str, OnvifDevice] = {}
    deadline = time.monotonic() + max(0.05, timeout_s)
    try:
        import selectors
        sel = selectors.DefaultSelector()
        for s in socks:
            sel.register(s, selectors.EVENT_READ)
        while socks:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            for key, _ in sel.select(timeout=min(left, 0.2)):
                try:
                    data, sender = key.fileobj.recvfrom(65535)
                except OSError:
                    continue
                if message_id.encode() not in data and b"ProbeMatch" not in data:
                    continue
                for dev in parse_probe_match(data, sender[0]):
                    devices.setdefault(dev.address or dev.xaddrs[0], dev)
        sel.close()
    finally:
        for s in socks:
            s.close()
    return sorted(devices.values(), key=lambda d: tuple(int(p) if p.isdigit() else 0 for p in d.ip.split(".")))


# ---------------------------------------------------------------------- SOAP client
def password_digest(nonce: bytes, created: str, password: str) -> str:
    return base64.b64encode(hashlib.sha1(nonce + created.encode("utf-8") + password.encode("utf-8")).digest()).decode()


def _security_header(user: str, password: str, offset_s: float = 0.0) -> str:
    if not user:
        return ""
    nonce = os.urandom(16)
    # the form of the ONVIF spec's worked example ("2010-09-16T07:50:45Z", Application Programmer's Guide 6.1.1.3):
    # whole seconds in UTC; the clock offset from GetSystemDateAndTime puts it on the camera's clock
    created = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=offset_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (f'<wsse:Security s:mustUnderstand="1" xmlns:wsse="{NS["wsse"]}" xmlns:wsu="{NS["wsu"]}">'
            f'<wsse:UsernameToken><wsse:Username>{_xml_escape(user)}</wsse:Username>'
            f'<wsse:Password Type="{PASSWORD_DIGEST}">{password_digest(nonce, created, password)}</wsse:Password>'
            f'<wsse:Nonce EncodingType="{NONCE_ENCODING}">{base64.b64encode(nonce).decode()}</wsse:Nonce>'
            f'<wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>')


def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def envelope(body: str, user: str = "", password: str = "", offset_s: float = 0.0) -> bytes:
    header = _security_header(user, password, offset_s)
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<s:Envelope xmlns:s="{NS["s"]}" xmlns:tds="{NS["tds"]}" xmlns:trt="{NS["trt"]}" xmlns:tt="{NS["tt"]}">'
            f'<s:Header>{header}</s:Header><s:Body>{body}</s:Body></s:Envelope>').encode("utf-8")


def _text(el: ET.Element | None, path: str) -> str:
    if el is None:
        return ""
    found = el.find(path, NS)
    return (found.text or "").strip() if found is not None and found.text else ""


# A bare IP address is tried on the ports ONVIF cameras usually answer on (QA3-B #1: only port 80 was tried).
ONVIF_PORTS = (80, 8080, 8000, 8899, 2020)
PORT_PROBE_S = 1.2


def service_candidates(address: str) -> list[str]:
    """The device-service addresses to try for what the user typed: a full URL as is; "host:port" on that port;
    a bare host on every port in ONVIF_PORTS."""
    address = address.strip()
    if "://" in address:
        return [address]
    host = address.split("/", 1)[0]
    if re.search(r":\d+$", host) and host.count(":") == 1:
        return [f"http://{host}/onvif/device_service"]
    return [f"http://{host}{'' if p == 80 else f':{p}'}/onvif/device_service" for p in ONVIF_PORTS]


def find_service(address: str | list[str], timeout_s: float = PORT_PROBE_S) -> str | None:
    """The first candidate address (service_candidates, or the given list) that answers GetSystemDateAndTime (no
    login needed), tried in parallel; None when none answers. Only one read-only request per port."""
    cands = list(address) if isinstance(address, list) else service_candidates(address)
    cands = [c for c in cands if not _own_service(c)]       # never a request to this station's own web / PLC port
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]
    import threading
    found: dict[int, str] = {}

    def try_one(i: int, url: str) -> None:
        try:
            OnvifClient(url, timeout_s=timeout_s)._post(url, "<tds:GetSystemDateAndTime/>",
                                                       "http://www.onvif.org/ver10/device/wsdl/GetSystemDateAndTime",
                                                       auth=False)
            found[i] = url
        except OnvifError as exc:
            if exc.auth:                    # it answered (some cameras want a login even for this): ONVIF is here
                found[i] = url
        except Exception:  # noqa: BLE001 - a port that does not answer
            pass

    threads = [threading.Thread(target=try_one, args=(i, u), daemon=True, name="clcv-onvif-port")
               for i, u in enumerate(cands)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout_s + 0.5)
    return found[min(found)] if found else None


class OnvifClient:
    """Minimal ONVIF client (Get requests only)."""

    def __init__(self, xaddr: str, user: str = "", password: str = "", *, timeout_s: float = HTTP_TIMEOUT_S) -> None:
        self.candidates = service_candidates(xaddr)
        self.xaddr = self.candidates[0]
        self._user = user
        self._password = password
        self._timeout = timeout_s
        self._offset_s = 0.0
        self._media: str | None = None

    def _post(self, url: str, body: str, action: str, *, auth: bool = True) -> ET.Element:
        data = envelope(body, self._user if auth else "", self._password, self._offset_s)
        headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{action}"'}
        handlers: list[Any] = []
        if auth and self._user:
            mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            mgr.add_password(None, url, self._user, self._password)
            handlers = [urllib.request.HTTPDigestAuthHandler(mgr), urllib.request.HTTPBasicAuthHandler(mgr)]
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(urllib.request.Request(url, data=data, headers=headers, method="POST"),
                             timeout=self._timeout) as resp:
                raw = resp.read(2_000_000)
        except urllib.error.HTTPError as exc:
            raw = exc.read(200_000) if hasattr(exc, "read") else b""
            fault = _fault_text(raw)
            denied = exc.code in (401, 403) or "NotAuthorized" in fault or "authority" in fault.lower()
            raise OnvifError(f"{action.rsplit('/', 1)[-1]}: HTTP {exc.code} {fault}".strip(), auth=denied) from None
        except (urllib.error.URLError, OSError) as exc:
            raise OnvifError(f"{action.rsplit('/', 1)[-1]}: no answer from {urlparse(url).netloc} ({exc})") from None
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise OnvifError(f"{action.rsplit('/', 1)[-1]}: answer is not XML ({exc})") from None
        fault = root.find("s:Body/s:Fault", NS)
        if fault is not None:
            text = _fault_text(raw)
            raise OnvifError(f"{action.rsplit('/', 1)[-1]}: {text}", auth="NotAuthorized" in text)
        return root.find("s:Body", NS)

    def sync_clock(self) -> float:
        """GetSystemDateAndTime (no login) -> clock offset camera - PC in seconds, used for the digest."""
        try:
            body = self._post(self.xaddr, "<tds:GetSystemDateAndTime/>",
                              "http://www.onvif.org/ver10/device/wsdl/GetSystemDateAndTime", auth=False)
        except OnvifError:
            return 0.0
        utc = body.find(".//tt:UTCDateTime", NS)
        if utc is None:
            return 0.0
        try:
            d = {k: int(_text(utc, f"tt:Date/tt:{k}") or 0) for k in ("Year", "Month", "Day")}
            t = {k: int(_text(utc, f"tt:Time/tt:{k}") or 0) for k in ("Hour", "Minute", "Second")}
            cam = dt.datetime(d["Year"], d["Month"], d["Day"], t["Hour"], t["Minute"], t["Second"],
                              tzinfo=dt.timezone.utc)
        except ValueError:
            return 0.0
        self._offset_s = (cam - dt.datetime.now(dt.timezone.utc)).total_seconds()
        if abs(self._offset_s) < 2.0:
            self._offset_s = 0.0
        return self._offset_s

    def device_information(self) -> dict[str, str]:
        body = self._post(self.xaddr, "<tds:GetDeviceInformation/>",
                          "http://www.onvif.org/ver10/device/wsdl/GetDeviceInformation")
        r = body.find("tds:GetDeviceInformationResponse", NS)
        return {"manufacturer": _text(r, "tds:Manufacturer"), "model": _text(r, "tds:Model"),
                "firmware": _text(r, "tds:FirmwareVersion"), "serial": _text(r, "tds:SerialNumber"),
                "hardware_id": _text(r, "tds:HardwareId")}

    def media_xaddr(self) -> str:
        if self._media:
            return self._media
        try:
            body = self._post(self.xaddr, '<tds:GetCapabilities><tds:Category>Media</tds:Category></tds:GetCapabilities>',
                              "http://www.onvif.org/ver10/device/wsdl/GetCapabilities")
            media = _text(body, ".//tt:Media/tt:XAddr")
        except OnvifError as exc:
            if exc.auth:
                raise
            media = ""
        self._media = media or self.xaddr
        return self._media

    def profiles(self) -> list[dict[str, Any]]:
        body = self._post(self.media_xaddr(), "<trt:GetProfiles/>", "http://www.onvif.org/ver10/media/wsdl/GetProfiles")
        out = []
        for p in body.iter(f"{{{NS['trt']}}}Profiles"):
            enc = p.find("tt:VideoEncoderConfiguration", NS)
            out.append({"token": p.get("token", ""), "name": _text(p, "tt:Name"),
                        "encoding": _text(enc, "tt:Encoding"),
                        "width": int(_text(enc, "tt:Resolution/tt:Width") or 0),
                        "height": int(_text(enc, "tt:Resolution/tt:Height") or 0),
                        "fps": float(_text(enc, "tt:RateControl/tt:FrameRateLimit") or 0)})
        return out

    def stream_uri(self, token: str) -> str:
        body = self._post(self.media_xaddr(),
                          "<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>"
                          "<tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
                          f"<trt:ProfileToken>{_xml_escape(token)}</trt:ProfileToken></trt:GetStreamUri>",
                          "http://www.onvif.org/ver10/media/wsdl/GetStreamUri")
        return _text(body, ".//tt:Uri")

    def snapshot_uri(self, token: str) -> str:
        body = self._post(self.media_xaddr(),
                          f"<trt:GetSnapshotUri><trt:ProfileToken>{_xml_escape(token)}</trt:ProfileToken>"
                          "</trt:GetSnapshotUri>", "http://www.onvif.org/ver10/media/wsdl/GetSnapshotUri")
        return _text(body, ".//tt:Uri")

    def describe(self) -> dict[str, Any]:
        """Everything needed to add the camera: device information, profiles and their stream / snapshot URIs."""
        if len(self.candidates) > 1:
            hit = find_service(self.candidates)
            if hit is None:
                host = urlparse(self.candidates[0]).hostname or self.candidates[0]
                raise OnvifError(f"no ONVIF answer from {host} on port " +
                                 ", ".join(str(p) for p in ONVIF_PORTS))
            self.xaddr = hit
        self.sync_clock()
        info = self.device_information()
        profiles = self.profiles()
        for p in profiles:
            for key, fn in (("stream_uri", self.stream_uri), ("snapshot_uri", self.snapshot_uri)):
                try:
                    p[key] = fn(p["token"])
                except OnvifError as exc:
                    if exc.auth:
                        raise
                    p[key] = ""
        best = max(profiles, key=lambda p: (bool(p.get("stream_uri") or p.get("snapshot_uri")),
                                            p["width"] * p["height"]), default=None)
        return {"xaddr": self.xaddr, "device": info, "profiles": profiles, "best": best,
                "clock_offset_s": round(self._offset_s, 1)}


def _own_service(url: str) -> str | None:
    try:
        from ..fleet.usbbusy import own_service
    except ImportError:  # pragma: no cover - the fleet package is always there in the app
        return None
    return own_service(url)


def _fault_text(raw: bytes) -> str:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""
    parts = [t.text.strip() for t in root.iter() if t.tag.endswith(("Text", "Value")) and t.text and t.text.strip()]
    return "; ".join(dict.fromkeys(parts))[:300]
