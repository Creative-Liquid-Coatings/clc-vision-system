"""GenICam description file of a GigE Vision device and a GenApi node map backed by GVCP.

The device tells where its XML lives in the first URL register (0x0200, second URL 0x0400 as fallback):

* "Local:<name>.zip;<address>;<length>[?SchemaVersion=x.y.z]" (also "local:///..."): the file is in device memory,
  read with READMEM (address and length in hexadecimal, with or without "0x"); a .zip is unpacked (first .xml).
* "File:///<path>" / "file:<path>": a file on this PC (vendor installers put XMLs there; read if it exists).
* "http://..." / "https://...": the camera's web server (fetched with a timeout; most cameras use Local).

The XML is loaded into genicam.genapi.NodeMap (the EMVA reference implementation shipped in the genicam package)
and connected to GvcpPort, an AbstractPort whose read/write go through GvcpClient (READREG/WRITEREG for aligned
32-bit registers, READMEM/WRITEMEM otherwise). This is the same connection harvesters makes for GenTL producers
(NodeMap.connect(ConcretePort(port), port.name)), so feature behaviour (SwissKnife, Converter, pIsLocked, selectors,
caching) is the reference behaviour. GenApiNodes is the NodeAccess adapter used by genicam_profile.apply_features.
"""
from __future__ import annotations

import hashlib
import io
import re
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .gvcp import GvcpClient, Reg

_LOCAL = re.compile(r"^local:(?:/{0,3})([^;]+);(?:0x)?([0-9a-f]+);(?:0x)?([0-9a-f]+)(?:\?(.*))?$", re.IGNORECASE)


class XmlError(RuntimeError):
    """The GenICam description could not be located, read or parsed."""


@dataclass(frozen=True)
class XmlUrl:
    scheme: str               # "local" | "file" | "http"
    filename: str
    address: int = 0
    length: int = 0
    query: str = ""
    raw: str = ""

    @property
    def zipped(self) -> bool:
        return self.filename.lower().endswith(".zip")


def parse_xml_url(url: str) -> XmlUrl:
    text = url.strip().strip("\x00").strip()
    m = _LOCAL.match(text)
    if m:
        name, addr, length, query = m.groups()
        return XmlUrl("local", name.strip(), int(addr, 16), int(length, 16), query or "", text)
    low = text.lower()
    if low.startswith("file:"):
        parsed = urllib.parse.urlparse(text)
        path = urllib.parse.unquote(parsed.path if parsed.path else text[5:])
        if re.match(r"^/[A-Za-z]:", path):
            path = path[1:]
        return XmlUrl("file", path, raw=text)
    if low.startswith(("http://", "https://")):
        return XmlUrl("http", text, raw=text)
    raise XmlError(f"unsupported GenICam XML URL {text!r} (expected Local:, File: or http:)")


def xml_from_bytes(data: bytes, filename: str) -> str:
    """Raw file bytes -> XML text (unzips .zip files or anything starting with the ZIP signature)."""
    if filename.lower().endswith(".zip") or data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = [n for n in zf.namelist() if n.lower().endswith(".xml")] or zf.namelist()
                if not names:
                    raise XmlError(f"{filename}: empty ZIP archive")
                data = zf.read(names[0])
        except zipfile.BadZipFile as exc:
            raise XmlError(f"{filename}: corrupt ZIP archive ({exc})") from exc
    for bom, codec in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(bom):
            return data[len(bom):].decode(codec).rstrip("\x00")
    text = data.decode("utf-8", errors="replace")
    return text.rstrip("\x00")


def read_url_register(client: GvcpClient, address: int = Reg.FIRST_URL) -> str:
    return client.read_string(int(address), 512)


def fetch_xml(client: GvcpClient, *, http_timeout_s: float = 5.0,
              cache_dir: Path | None = None, cache_key: str = "") -> tuple[str, dict[str, Any]]:
    """Locate and read the device's GenICam XML. Returns (xml_text, info) where info has url/source/bytes/sha256.

    With cache_dir, Local files are cached under <cache_dir>/<sha of cache_key + URL>.xml (the URL carries address
    and length, cache_key should carry vendor/model/firmware), which saves the ~1 s READMEM download per open.
    """
    errors: list[str] = []
    for reg in (Reg.FIRST_URL, Reg.SECOND_URL):
        try:
            raw = read_url_register(client, reg)
        except Exception as exc:  # noqa: BLE001 - try the second URL
            errors.append(f"URL register 0x{int(reg):04X}: {exc}")
            continue
        if not raw:
            continue
        try:
            url = parse_xml_url(raw)
            return _load(client, url, http_timeout_s, cache_dir, cache_key)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{raw!r}: {exc}")
    raise XmlError("cannot read the camera's GenICam description: " + ("; ".join(errors) or "no URL registers"))


def _load(client: GvcpClient, url: XmlUrl, http_timeout_s: float, cache_dir: Path | None,
          cache_key: str) -> tuple[str, dict[str, Any]]:
    info: dict[str, Any] = {"url": url.raw, "scheme": url.scheme}
    if url.scheme == "local":
        if url.length <= 0 or url.length > 64 * 1024 * 1024:
            raise XmlError(f"implausible XML length {url.length}")
        cache_file = None
        if cache_dir is not None:
            digest = hashlib.sha256(f"{cache_key}|{url.raw}".encode()).hexdigest()[:24]
            cache_file = Path(cache_dir) / f"{digest}.xml"
            if cache_file.is_file():
                text = cache_file.read_text(encoding="utf-8")
                info.update(source="cache", bytes=len(text.encode()), cache=str(cache_file))
                return text, info
        data = client.read_mem(url.address, url.length)
        text = xml_from_bytes(data, url.filename)
        info.update(source="device", bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        if cache_file is not None:
            try:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(text, encoding="utf-8")
            except OSError:
                pass
        return text, info
    if url.scheme == "file":
        path = Path(url.filename)
        if not path.is_file():
            raise XmlError(f"the camera points to the file {path}, which does not exist on this PC")
        data = path.read_bytes()
        info.update(source="file", bytes=len(data))
        return xml_from_bytes(data, path.name), info
    if not url.filename.lower().startswith(("http://", "https://")):
        raise XmlError(f"unsupported URL {url.raw!r}")
    with urllib.request.urlopen(url.filename, timeout=http_timeout_s) as resp:
        data = resp.read(64 * 1024 * 1024)
    info.update(source="http", bytes=len(data))
    return xml_from_bytes(data, urllib.parse.urlparse(url.filename).path), info


# --------------------------------------------------------------------------------------------- GenApi port

def _genapi() -> Any:
    from genicam import genapi
    return genapi


def make_port(client: GvcpClient) -> Any:
    """A genicam AbstractPort backed by GVCP (built lazily so importing this module never needs genicam)."""
    genapi = _genapi()

    class GvcpPort(genapi.AbstractPort):
        def __init__(self) -> None:
            super().__init__()
            self.client = client
            self.reads = 0
            self.writes = 0

        def is_open(self) -> bool:
            return True

        def get_access_mode(self) -> Any:
            return genapi.EAccessMode.RW

        def read(self, address: int, length: int) -> bytes:
            self.reads += 1
            return self.client.read(int(address), int(length))

        def write(self, address: int, value: Any) -> None:
            self.writes += 1
            self.client.write(int(address), bytes(value))

        def open(self, port_object: Any) -> None:
            return None

        def close(self) -> None:
            return None

    return GvcpPort()


def build_nodemap(xml_text: str, port: Any) -> Any:
    """Load XML text into a NodeMap and connect it to the port named in the XML (normally "Device")."""
    genapi = _genapi()
    nodemap = genapi.NodeMap()
    try:
        nodemap.load_xml_from_string(xml_text)
    except Exception as exc:
        raise XmlError(f"GenICam XML does not load: {type(exc).__name__}: {str(exc)[:300]}") from exc
    port_name = _port_name(xml_text)
    try:
        nodemap.connect(port, port_name)
    except Exception as exc:
        raise XmlError(f"cannot connect the GenApi port {port_name!r}: {exc}") from exc
    return nodemap


def _port_name(xml_text: str) -> str:
    """The device port of the XML: "Device" when declared (the SFNC convention), else the port most registers use.

    The first <Port> is not necessarily the device port: the Cognex CIC XML (2026-11-25, first real camera on this
    driver) declares five event ports (EventExposureEndPort...) before "Device"; connecting the GVCP port to an event
    port leaves every register feature "not available".
    """
    ports = re.findall(r"<Port\s+Name=\"([^\"]+)\"", xml_text)
    if not ports or "Device" in ports:
        return "Device"
    uses = {name: 0 for name in ports}
    for ref in re.findall(r"<pPort>\s*([^<\s]+)\s*</pPort>", xml_text):
        if ref in uses:
            uses[ref] += 1
    plain = [p for p in ports if not re.match(r"(?i)^(event|chunk)", p)] or ports
    return max(plain, key=lambda p: (uses[p], -ports.index(p)))


class GenApiNodes:
    """NodeAccess adapter over a genicam NodeMap (same semantics as the GenTL driver's adapter) plus commands."""

    def __init__(self, nodemap: Any) -> None:
        genapi = _genapi()
        self._nm = nodemap
        self._ga = genapi
        t = genapi.EInterfaceType
        self._kinds = {t.intfIFloat: "float", t.intfIInteger: "int", t.intfIEnumeration: "enum",
                       t.intfIBoolean: "bool", t.intfIString: "str", t.intfICommand: "command"}

    @property
    def nodemap(self) -> Any:
        return self._nm

    def _node(self, name: str) -> Any:
        try:
            return self._nm.get_node(name)
        except Exception as exc:
            raise KeyError(name) from exc

    def has(self, name: str) -> bool:
        try:
            self._node(name)
            return True
        except KeyError:
            return False

    def available(self, name: str) -> bool:
        try:
            return bool(self._ga.is_available(self._node(name)))
        except Exception:  # noqa: BLE001
            return False

    def readable(self, name: str) -> bool:
        try:
            return bool(self._ga.is_readable(self._node(name)))
        except Exception:  # noqa: BLE001
            return False

    def writable(self, name: str) -> bool:
        try:
            return bool(self._ga.is_writable(self._node(name)))
        except Exception:  # noqa: BLE001
            return False

    def kind(self, name: str) -> str:
        try:
            return self._kinds.get(self._node(name).node.principal_interface_type, "other")
        except Exception:  # noqa: BLE001
            return "other"

    def read(self, name: str) -> Any:
        node = self._node(name)
        kind = self.kind(name)
        if kind == "enum":
            return str(node.value)
        value = node.value
        if kind == "float":
            return float(value)
        if kind == "int":
            return int(value)
        if kind == "bool":
            return bool(value)
        return value

    def write(self, name: str, value: Any) -> None:
        node = self._node(name)
        kind = self.kind(name)
        if kind == "float":
            node.value = float(value)
        elif kind == "int":
            target = round(float(value))
            inc = int(node.inc)
            if inc > 1:
                low = int(node.min)
                target = low + round((target - low) / inc) * inc
            node.value = target
        elif kind == "bool":
            node.value = bool(value)
        elif kind in ("enum", "str"):
            node.value = str(value)
        else:
            raise TypeError(f"{name} ({kind}) cannot be set from a profile")

    def increment(self, name: str) -> float | None:
        try:
            node = self._node(name)
            kind = self.kind(name)
            if kind == "int":
                return float(node.inc)
            if kind == "float" and node.has_inc():
                return float(node.inc)
        except Exception:  # noqa: BLE001
            return None
        return None

    def symbols(self, name: str) -> list[str]:
        try:
            return [str(e.symbolic) for e in self._node(name).entries if self._ga.is_available(e)]
        except Exception:  # noqa: BLE001
            return []

    def limits(self, name: str) -> tuple[float, float] | None:
        """(min, max) of a number feature (settings panel); None when the camera does not report them."""
        try:
            node = self._node(name)
            return float(node.min), float(node.max)
        except Exception:  # noqa: BLE001
            return None

    def entries(self, name: str) -> list[str]:
        """Choices of an enumeration that the camera offers now (settings panel)."""
        return self.symbols(name)

    def execute(self, name: str) -> None:
        self._node(name).execute()

    def try_write(self, name: str, value: Any) -> bool:
        try:
            if not self.available(name) or not self.writable(name):
                return False
            self.write(name, value)
            return True
        except Exception:  # noqa: BLE001
            return False

    def try_read(self, name: str, default: Any = None) -> Any:
        try:
            if not self.available(name) or not self.readable(name):
                return default
            return self.read(name)
        except Exception:  # noqa: BLE001
            return default
