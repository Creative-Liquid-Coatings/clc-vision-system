"""Built-in GigE Vision driver: GVCP codec (byte-exact), client retries/timeouts, discovery and FORCEIP."""
import socket
import struct
import threading
import time

import pytest

from clcvision.acquisition.gige import discovery, gvcp, netif
from clcvision.acquisition.gige.emulator import GigEEmulator
from clcvision.acquisition.gige.gvcp import Cmd, GvcpClient, GvcpError, GvcpTimeout, Reg

# A DISCOVERY_ACK as a Basler acA1920-40gm would send it (hand-assembled, independent of the encoder).
ACK_HEADER = bytes.fromhex("0000 0003 00F8 1234")
PAYLOAD = bytearray(0xF8)
PAYLOAD[0x00:0x08] = bytes.fromhex("0002 0000 8000 0001")
PAYLOAD[0x08:0x10] = bytes.fromhex("0000 0030 5311 2233")
PAYLOAD[0x10:0x18] = bytes.fromhex("8000 0007 0000 0005")
PAYLOAD[0x24:0x28] = bytes([192, 168, 0, 50])
PAYLOAD[0x34:0x38] = bytes([255, 255, 255, 0])
PAYLOAD[0x44:0x48] = bytes([192, 168, 0, 1])
for off, text in ((0x48, b"Basler"), (0x68, b"acA1920-40gm"), (0x88, b"106758-11"), (0xA8, b"none"),
                  (0xD8, b"21812345"), (0xE8, b"Line 3")):
    PAYLOAD[off:off + len(text)] = text
RAW_ACK = ACK_HEADER + bytes(PAYLOAD)


def test_discovery_command_bytes():
    assert gvcp.encode_command(Cmd.DISCOVERY, 1, b"", flags=0x11) == bytes.fromhex("4211 0002 0000 0001")
    cmd = gvcp.decode_command(bytes.fromhex("4201 0080 0004 00FF 0000 0A00"))
    assert (cmd.flags, cmd.command, cmd.req_id, cmd.payload) == (1, Cmd.READREG, 255, bytes.fromhex("00000A00"))
    with pytest.raises(ValueError):
        gvcp.encode_command(Cmd.READREG, 0, b"")
    with pytest.raises(ValueError):
        gvcp.encode_command(Cmd.READREG, 1, b"\x00\x00")


def test_discovery_ack_parsing_is_byte_exact():
    ack = gvcp.decode_ack(RAW_ACK)
    assert (ack.status, ack.answer, ack.ack_id, len(ack.payload)) == (0, Cmd.DISCOVERY_ACK, 0x1234, 0xF8)
    info = gvcp.parse_discovery_ack(ack.payload)
    assert (info.spec_major, info.spec_minor) == (2, 0) and info.big_endian and info.device_class == 0
    assert info.charset == 1 and info.mac == "00:30:53:11:22:33"
    assert info.ip == "192.168.0.50" and info.subnet == "255.255.255.0" and info.gateway == "192.168.0.1"
    assert (info.manufacturer, info.model, info.device_version) == ("Basler", "acA1920-40gm", "106758-11")
    assert (info.manufacturer_info, info.serial, info.user_name) == ("none", "21812345", "Line 3")
    assert info.ip_config() == {"persistent": True, "dhcp": False, "lla": True}
    assert info.ip_config(current=False) == {"persistent": True, "dhcp": True, "lla": True}
    assert gvcp.build_discovery_ack(info) == bytes(PAYLOAD)
    with pytest.raises(ValueError):
        gvcp.parse_discovery_ack(bytes(100))


def test_device_from_ack_marks_wrong_subnet_and_suggests_an_address():
    info = gvcp.parse_discovery_ack(bytes(PAYLOAD))
    nif = netif.NetInterface("Ethernet 2", "I219", "169.254.175.115", "255.255.0.0", kind="ethernet")
    dev = discovery.device_from_ack(info, nif)
    assert not dev.reachable and dev.status == "wrong-subnet"
    assert dev.suggested_ip and dev.suggested_ip.startswith("169.254.175.") and dev.suggested_ip != nif.ip
    assert int(dev.suggested_ip.split(".")[-1]) >= 200
    assert "Fix IP" in dev.notes[-1] and dev.to_dict()["interface_mask"] == "255.255.0.0"
    same = netif.NetInterface("Ethernet 3", "x", "192.168.0.10", "255.255.255.0", kind="ethernet")
    ok = discovery.device_from_ack(info, same)
    assert ok.reachable and ok.status == "ok" and ok.suggested_ip is None and ok.key_serial == "21812345"


def test_macos_adapters_keep_real_mask_and_link_state():
    adapters = netif._parse_darwin_interfaces(
        "en9: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
        "\tinet 169.254.20.8 netmask 0xffff0000 broadcast 169.254.255.255\n"
        "\tmedia: autoselect (1000baseT <full-duplex>)\n\tstatus: active\n"
        "en8: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
        "\tmedia: autoselect (none)\n\tstatus: inactive\n"
        "utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380\n"
    )
    assert [(a.name, a.ip, a.mask, a.up) for a in adapters] == [
        ("en9", "169.254.20.8", "255.255.0.0", True), ("en8", "", "", False)
    ]
    assert adapters[0].speed_bps == 1_000_000_000 and adapters[0].mtu == 1500


def test_unicast_tries_matching_links_before_routed_fallback(monkeypatch):
    a = netif.NetInterface("en8", "", "169.254.10.8", "255.255.0.0")
    b = netif.NetInterface("en9", "", "169.254.20.8", "255.255.0.0")
    monkeypatch.setattr(netif, "ipv4_interfaces", lambda: [a, b])
    seen = []

    def collect(pairs, timeout_s, port, *, first_reply):
        seen.extend(pairs)
        assert first_reply and timeout_s == 0.5
        return []

    monkeypatch.setattr(discovery, "_collect", collect)
    assert discovery.discover_ip("169.254.7.11", 0.5) is None
    assert seen == [(a, "169.254.7.11"), (b, "169.254.7.11")]


def test_remembered_address_found_by_driver_without_camera_broadcast(monkeypatch, tmp_path, emu):
    from clcvision.acquisition.gige import addresses
    from clcvision.acquisition.gige.driver import GigEVisionDriver

    monkeypatch.setattr(discovery, "_targets", lambda nif: [])
    driver = GigEVisionDriver(tmp_path, interfaces=["127.0.0.1"], gvcp_port=emu.gvcp_port, discovery_timeout_s=0.1)
    assert driver.discover() == []
    addresses.remember(tmp_path, "127.0.0.1")
    cameras = driver.discover()
    assert len(cameras) == 1 and cameras[0].identity.serial == "EMU0001" and cameras[0].reachable


def test_suggest_ip_avoids_taken_and_special_addresses():
    first = discovery.suggest_ip("192.168.1.103", "255.255.255.0", seed=0)
    assert first == "192.168.1.200"
    assert discovery.suggest_ip("192.168.1.103", "255.255.255.0", {"192.168.1.200"}, seed=0) == "192.168.1.201"
    assert discovery.suggest_ip("10.0.0.5", "255.255.255.255") is None
    small = discovery.suggest_ip("10.0.0.1", "255.255.255.252")
    assert small == "10.0.0.2"


def test_forceip_and_other_payloads_are_byte_exact():
    payload = gvcp.forceip_payload("00:30:53:11:22:33", "169.254.175.200", "255.255.0.0", "0.0.0.0")
    expected = bytearray(56)
    expected[2:8] = bytes.fromhex("003053112233")
    expected[0x14:0x18] = bytes([169, 254, 175, 200])
    expected[0x24:0x28] = bytes([255, 255, 0, 0])
    assert payload == bytes(expected)
    assert gvcp.parse_forceip_payload(payload) == ("00:30:53:11:22:33", "169.254.175.200", "255.255.0.0", "0.0.0.0")
    assert gvcp.readmem_payload(0x200, 0x200) == bytes.fromhex("00000200 0000 0200")
    assert gvcp.writereg_payload([(0xA00, 2)]) == bytes.fromhex("00000A00 00000002")
    assert gvcp.packetresend_payload(0, 0x1234, 5, 9) == bytes.fromhex("0000 1234 00000005 00000009")
    ext = gvcp.packetresend_payload(0, 0x100000002, 5, 9, extended=True)
    assert ext == bytes.fromhex("0000 0000 00000005 00000009 00000001 00000002")
    assert gvcp.parse_packetresend_payload(ext, True) == (0, 0x100000002, 5, 9)
    for bad in ((0x201, 4), (0x200, 6), (0x200, 540)):
        with pytest.raises(ValueError):
            gvcp.readmem_payload(*bad)
    assert gvcp.status_name(0x8006) == "GEV_STATUS_ACCESS_DENIED"


def test_validate_ip_settings():
    discovery.validate_ip_settings("169.254.175.200", "255.255.0.0")
    for args in (("169.254.0.0", "255.255.0.0"), ("192.168.1.255", "255.255.255.0"), ("224.0.0.1", "255.0.0.0"),
                 ("192.168.1.5", "255.0.255.0"), ("192.168.1.5", "255.255.255.0", "10.0.0.1")):
        with pytest.raises(ValueError):
            discovery.validate_ip_settings(*args)


@pytest.fixture
def emu():
    with GigEEmulator(width=64, height=32) as e:
        yield e


def test_register_and_memory_round_trips(emu):
    client = GvcpClient("127.0.0.1", emu.gvcp_port, timeout_s=0.3)
    try:
        assert client.read_reg(Reg.VERSION) == 0x00020000
        with pytest.raises(GvcpError) as denied:
            client.write_reg(Reg.HEARTBEAT_TIMEOUT, 1000)            # no control yet
        assert denied.value.status == gvcp.STATUS_ACCESS_DENIED and "another program" in str(denied.value)
        client.write_reg(Reg.CCP, gvcp.CCP_CONTROL)
        client.write_regs([(Reg.HEARTBEAT_TIMEOUT, 1500), (Reg.SCPD0, 7)])
        assert client.read_regs([Reg.HEARTBEAT_TIMEOUT, Reg.SCPD0, Reg.CCP]) == [1500, 7, 2]
        assert client.read_string(Reg.SERIAL_NUMBER, 16) == "EMU0001"
        assert client.read_string(Reg.MANUFACTURER_NAME, 32) == "CLC Vision"
        # memory: > 536 bytes is split, unaligned reads are widened
        blob = client.read_mem(0x00100000, 1200)
        assert blob == bytes(emu.xml_blob[:1200]) and client.stats.commands >= 3
        assert client.read_mem(0x00100003, 5) == bytes(emu.xml_blob[3:8])
        # unaligned write = read-modify-write of the user name
        client.write_mem(0xE8, b"Station1")
        client.write_mem(0xE9, b"T")
        assert client.read_string(0xE8, 16) == "STation1"
        with pytest.raises(GvcpError) as bad:
            client.read_reg(0x0FFFFFF0)
        assert bad.value.status == 0x8003 and "0x0FFFFFF0" in str(bad.value)
    finally:
        client.close()


def test_client_times_out_after_retries_and_ignores_stale_acks():
    silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    silent.bind(("127.0.0.1", 0))
    seen: list[int] = []

    def device() -> None:
        # drop the first request, answer the retransmission first with a stale id, then correctly
        silent.settimeout(2.0)
        for i in range(2):
            data, addr = silent.recvfrom(2048)
            cmd = gvcp.decode_command(data)
            seen.append(cmd.req_id)
            if i == 1:
                silent.sendto(gvcp.encode_ack(0, Cmd.READREG_ACK, (cmd.req_id - 1) or 0xFFFF, b"\0\0\0\1"), addr)
                silent.sendto(gvcp.encode_ack(0, Cmd.READREG_ACK, cmd.req_id, b"\0\0\0\x2A"), addr)

    t = threading.Thread(target=device, daemon=True)
    t.start()
    client = GvcpClient("127.0.0.1", silent.getsockname()[1], timeout_s=0.15, retries=3)
    try:
        assert client.read_reg(0x0) == 42
        t.join(2)
        assert len(seen) == 2 and seen[0] == seen[1]                     # retransmission keeps its req_id
        assert client.stats.retries == 1 and client.stats.stale_acks == 1
        start = time.perf_counter()
        with pytest.raises(GvcpTimeout) as exc:
            client.transaction(Cmd.READREG, struct.pack(">I", 0), timeout_s=0.1, retries=3)
        assert 0.25 < time.perf_counter() - start < 1.5 and "after 3 tries" in str(exc.value)
    finally:
        client.close()
        silent.close()


def test_closed_port_is_a_timeout_not_a_crash():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                         # Windows answers with ICMP port unreachable -> WSAECONNRESET
    client = GvcpClient("127.0.0.1", port, timeout_s=0.1, retries=2)
    try:
        with pytest.raises(GvcpTimeout):
            client.read_reg(0)
    finally:
        client.close()


def test_pending_ack_extends_the_deadline():
    with GigEEmulator(width=64, height=32, pending_ack_ms=600) as emu:
        client = GvcpClient("127.0.0.1", emu.gvcp_port, timeout_s=0.2, retries=1)
        try:
            client.write_reg(Reg.CCP, gvcp.CCP_CONTROL)
            from clcvision.acquisition.gige.emulator import ADDR
            start = time.perf_counter()
            client.write_reg(ADDR["AcquisitionStart"], 1)
            assert time.perf_counter() - start >= 0.55
            assert client.stats.pending_acks == 1 and emu.acquiring
        finally:
            client.close()


def test_discover_finds_the_emulator_on_loopback(emu):
    errors: list[str] = []
    devices = discovery.discover(0.3, ["127.0.0.1"], port=emu.gvcp_port, errors=errors)
    assert errors == [] and len(devices) == 1
    d = devices[0]
    assert (d.vendor, d.model, d.serial, d.mac, d.ip) == ("CLC Vision", "GV-EMU-1920M", "EMU0001",
                                                           "02:43:4C:00:00:01", "127.0.0.1")
    assert d.reachable and d.status == "ok" and d.emulated and d.spec_version == "2.0" and d.gvcp_port == emu.gvcp_port
    assert d.ip_config == {"persistent": False, "dhcp": True, "lla": True}
    one = discovery.discover_ip("127.0.0.1", 0.3, port=emu.gvcp_port)
    assert one is not None and one.serial == "EMU0001" and one.reachable
    assert discovery.discover_ip("127.0.0.1", 0.2, port=emu.gvcp_port + 1 if emu.gvcp_port < 65535 else 1) is None


def test_discover_reports_a_camera_on_a_foreign_subnet():
    with GigEEmulator(width=64, height=32, reported_ip="192.168.0.50", subnet="255.255.255.0") as emu:
        d = discovery.discover(0.3, ["127.0.0.1"], port=emu.gvcp_port)[0]
        assert not d.reachable and d.status == "wrong-subnet" and d.ip == "192.168.0.50"
        assert d.suggested_ip and d.suggested_ip.startswith("127.0.0.")


def test_force_ip_changes_the_address_until_power_cycle(emu):
    assert not discovery.force_ip("02:43:4C:00:00:99", "127.0.0.9", "255.0.0.0", interface_ip="127.0.0.1",
                                  timeout_s=0.3, port=emu.gvcp_port)           # other MAC: no answer
    assert discovery.force_ip("02:43:4C:00:00:01", "127.0.0.9", "255.0.0.0", interface_ip="127.0.0.1",
                              timeout_s=1.0, port=emu.gvcp_port)
    assert emu.reported_ip == "127.0.0.9" and emu.counters["forceip_applied"] == 1
    d = discovery.discover(0.3, ["127.0.0.1"], port=emu.gvcp_port)[0]
    assert d.ip == "127.0.0.9"
    with pytest.raises(ValueError):
        discovery.force_ip("02:43:4C:00:00:01", "127.255.255.255", "255.0.0.0", interface_ip="127.0.0.1",
                           port=emu.gvcp_port)


def test_interfaces_are_listed_without_raising():
    nifs = netif.all_interfaces()
    assert isinstance(nifs, list)
    for nif in netif.ipv4_interfaces():
        assert nif.ip and nif.up and nif.mask != "255.255.255.255" and not nif.ip.startswith("127.")
    assert all(isinstance(n, str) for n in netif.interface_notes())
    assert netif.resolve("127.0.0.1").kind == "loopback"
