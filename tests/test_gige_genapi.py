"""Built-in GigE Vision driver: GenICam XML location/download and GenApi features through the GVCP port."""
import io
import re
import struct
import zipfile
from pathlib import Path

import pytest

from clcvision.acquisition.genicam_profile import apply_features
from clcvision.acquisition.gige import genapi_port as gp
from clcvision.acquisition.gige.emulator import ADDR, GigEEmulator
from clcvision.acquisition.gige.gvcp import CCP_CONTROL, GvcpClient, Reg

FIXTURE = Path(__file__).parent / "fixtures" / "gige" / "aravis-fake-camera.xml"


@pytest.mark.parametrize("url, expected", [
    ("Local:Basler_acA1920.zip;c0000000;4a3b", ("local", "Basler_acA1920.zip", 0xC0000000, 0x4A3B, "")),
    ("local:///cam.xml;0x8000;0x1A2B?SchemaVersion=1.1.0", ("local", "cam.xml", 0x8000, 0x1A2B,
                                                              "SchemaVersion=1.1.0")),
    ("LOCAL:x.zip;10000;FF\x00\x00", ("local", "x.zip", 0x10000, 0xFF, "")),
])
def test_local_urls(url, expected):
    u = gp.parse_xml_url(url)
    assert (u.scheme, u.filename, u.address, u.length, u.query) == expected
    assert u.zipped == expected[1].endswith(".zip")


def test_file_and_http_urls_and_rejects():
    u = gp.parse_xml_url("File:///C:/Program%20Files/Vendor/cam.xml")
    assert u.scheme == "file" and u.filename == "C:/Program Files/Vendor/cam.xml"
    assert gp.parse_xml_url("http://192.168.0.50/genicam.zip").scheme == "http"
    for bad in ("ftp://x/y.xml", "Local:missing-fields.zip", ""):
        with pytest.raises(gp.XmlError):
            gp.parse_xml_url(bad)


def test_xml_from_bytes_unzips_and_strips_bom():
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as zf:
        zf.writestr("readme.txt", "x")
        zf.writestr("Cam.XML", "<RegisterDescription/>")
    assert gp.xml_from_bytes(bio.getvalue(), "cam.zip") == "<RegisterDescription/>"
    assert gp.xml_from_bytes(b"\xef\xbb\xbf<a/>\x00\x00", "a.xml") == "<a/>"
    assert gp.xml_from_bytes("<b/>".encode("utf-16-le").join([b"\xff\xfe", b""]), "b.xml") == "<b/>"
    with pytest.raises(gp.XmlError):
        gp.xml_from_bytes(b"PK\x03\x04broken", "c.zip")


@pytest.mark.parametrize("zipped", [True, False])
def test_fetch_xml_from_device_memory_and_cache(tmp_path, zipped):
    with GigEEmulator(width=64, height=32, zipped=zipped) as emu:
        client = GvcpClient("127.0.0.1", emu.gvcp_port, timeout_s=0.3)
        try:
            text, info = gp.fetch_xml(client, cache_dir=tmp_path, cache_key="CLC|EMU|1")
            assert text == emu.xml_text and info["source"] == "device" and info["bytes"] == len(emu.xml_blob)
            assert info["url"].startswith("Local:clcv_emulator." + ("zip" if zipped else "xml"))
            again, info2 = gp.fetch_xml(client, cache_dir=tmp_path, cache_key="CLC|EMU|1")
            assert again == text and info2["source"] == "cache"
        finally:
            client.close()


def test_fetch_xml_from_a_file_url_and_second_url_fallback(tmp_path):
    xml_file = tmp_path / "cam.xml"
    with GigEEmulator(width=64, height=32) as emu:
        xml_file.write_text(emu.xml_text, encoding="utf-8")
    with GigEEmulator(width=64, height=32, xml_url="File:///" + xml_file.as_posix()) as emu:
        client = GvcpClient("127.0.0.1", emu.gvcp_port, timeout_s=0.3)
        try:
            text, info = gp.fetch_xml(client)
            assert info["source"] == "file" and "RegisterDescription" in text
        finally:
            client.close()
    with GigEEmulator(width=64, height=32, xml_url="File:///Z:/does/not/exist.xml") as emu:
        client = GvcpClient("127.0.0.1", emu.gvcp_port, timeout_s=0.3)
        try:
            with pytest.raises(gp.XmlError, match="does not exist on this PC"):
                gp.fetch_xml(client)
        finally:
            client.close()


@pytest.fixture
def camera():
    with GigEEmulator(width=1920, height=1080) as emu:
        client = GvcpClient("127.0.0.1", emu.gvcp_port, timeout_s=0.3)
        client.write_reg(Reg.CCP, CCP_CONTROL)
        text, _ = gp.fetch_xml(client)
        port = gp.make_port(client)
        nodes = gp.GenApiNodes(gp.build_nodemap(text, port))
        try:
            yield emu, nodes, port
        finally:
            client.close()


def test_genapi_features_reach_the_device_registers(camera):
    emu, nodes, port = camera
    assert nodes.read("DeviceVendorName") == "CLC Vision" and nodes.read("DeviceSerialNumber") == "EMU0001"
    assert nodes.kind("Width") == "int" and nodes.kind("ExposureTime") == "float" and nodes.kind("PixelFormat") == "enum"
    assert nodes.increment("Width") == 16.0 and nodes.increment("ExposureTime") is None
    nodes.write("Width", 1283)                                   # rounded to the 16-pixel increment
    assert nodes.read("Width") == 1280 and emu.reg(ADDR["Width"]) == 1280
    nodes.write("ExposureTime", 2500.0)                          # Converter: raw unit 0.1 us
    assert emu.reg(ADDR["ExposureTimeRaw"]) == 25000 and nodes.read("ExposureTime") == pytest.approx(2500.0)
    nodes.write("Gain", 6.5)
    assert emu.reg(ADDR["GainRaw"]) == 650
    assert nodes.read("ResultingFrameRate") == pytest.approx(1e6 / (2500 + 2000), rel=1e-6)   # SwissKnife
    nodes.write("PixelFormat", "Mono12Packed")
    assert emu.reg(ADDR["PixelFormat"]) == 0x010C0006 and nodes.read("PayloadSize") == 1280 * 1080 * 3 // 2
    assert "Mono10p" in nodes.symbols("PixelFormat") and "BayerRG8" not in nodes.symbols("PixelFormat")
    nodes.write("GevSCPSPacketSize", 1440)                       # MaskedIntReg, bits 16..31 of SCPS
    assert emu.reg(Reg.SCPS0) & 0xFFFF == 1440
    nodes.write("DeviceUserID", "Line 3 top")
    assert nodes.read("DeviceUserID") == "Line 3 top"
    assert nodes.read("WidthMax") == 1920 and port.reads > 0 and port.writes > 0
    nodes.write("TLParamsLocked", 1)                             # pIsLocked: geometry read-only while locked
    assert not nodes.writable("Width") and nodes.writable("ExposureTime")
    with pytest.raises(Exception, match="Width"):     # genicam AccessException: node is locked
        nodes.write("Width", 640)
    nodes.write("TLParamsLocked", 0)
    assert nodes.writable("Width")
    assert nodes.try_read("NoSuchFeature", "x") == "x" and not nodes.has("NoSuchFeature")


def test_apply_features_through_the_gvcp_port(camera):
    emu, nodes, _ = camera
    applied = apply_features(nodes, {"PixelFormat": "Mono8", "Width": 1280, "Height": 720, "OffsetX": 320,
                                     "OffsetY": 180, "ExposureTime": 1200.0, "Gain": 2.0, "TriggerMode": "On",
                                     "TriggerSource": "Line1"})
    assert applied.ok, applied.mismatches
    assert emu.reg(ADDR["OffsetX"]) == 320 and emu.reg(ADDR["ExposureAuto"]) == 0
    assert emu.reg(ADDR["TriggerMode"]) == 1 and emu.reg(ADDR["TriggerSource"]) == 1
    missing = apply_features(nodes, {"BalanceRatio[Red]": 1.5, "Width": 1281})
    assert set(missing.mismatches) == {"BalanceRatio[Red]"}       # absent feature reported, Width rounded


class _Memory:
    """A register space for GenApi tests without a device."""

    def __init__(self, size: int = 0x10000) -> None:
        self.mem = bytearray(size)

    def read(self, address: int, length: int) -> bytes:
        return bytes(self.mem[address:address + length])

    def write(self, address: int, data: bytes) -> None:
        self.mem[address:address + len(data)] = data


def _address(xml: str, register: str) -> int:
    m = re.search(r'Name="' + register + r'".*?<Address>(0x[0-9a-fA-F]+|\d+)</Address>', xml, re.DOTALL)
    assert m, register
    return int(m.group(1), 0)


def test_third_party_xml_works_through_the_same_port():
    """Aravis' fake-camera description (LGPL, see fixtures/gige/README.md): selectors with pIndex, Converter,
    IntSwissKnife PayloadSize, commands - loaded and driven exactly like a camera's own XML."""
    xml = FIXTURE.read_text(encoding="utf-8")
    space = _Memory()
    for reg, value in (("SensorWidthRegister", 2048), ("SensorHeightRegister", 2048)):
        struct.pack_into(">I", space.mem, _address(xml, reg), value)
    nodes = gp.GenApiNodes(gp.build_nodemap(xml, gp.make_port(space)))
    applied = apply_features(nodes, {"Width": 640, "Height": 480, "PixelFormat": "Mono16", "ExposureTimeAbs": 5000.0,
                                     "GainRaw": 7, "TriggerMode": "On", "TriggerSource": "Software"})
    assert applied.ok, applied.mismatches
    assert struct.unpack_from(">I", space.mem, _address(xml, "WidthRegister"))[0] == 640
    assert struct.unpack_from(">I", space.mem, _address(xml, "ExposureTimeAbsRegister"))[0] == 5000
    assert nodes.read("PayloadSize") == 640 * 480 * 2
    assert {"BayerRG8", "Mono8", "RGB8"} <= set(nodes.symbols("PixelFormat"))
    nodes.execute("AcquisitionStart")
    assert nodes.read("DeviceVendorName") == ""                       # bootstrap strings are empty here


def test_broken_xml_is_reported_clearly():
    with pytest.raises(gp.XmlError, match="does not load"):
        gp.build_nodemap("<RegisterDescription><Broken", gp.make_port(_Memory()))
