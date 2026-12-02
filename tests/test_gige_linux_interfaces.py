"""A Linux station must scan its camera Ethernet link, not only its Wi-Fi address."""
from __future__ import annotations

from types import SimpleNamespace

from clcvision.acquisition.gige import netif


def test_linux_adapter_list_keeps_link_local_camera_port(tmp_path, monkeypatch):
    sys_root = tmp_path / "sys"
    for name, mac in (("eno1", "a4:bb:6d:a0:0e:e5"), ("wlp2s0", "00:11:22:33:44:55")):
        base = sys_root / "class" / "net" / name
        base.mkdir(parents=True)
        (base / "address").write_text(mac)
        (base / "speed").write_text("1000" if name == "eno1" else "-1")
    rows = [
        {"ifname": "eno1", "flags": ["UP", "LOWER_UP", "BROADCAST"], "operstate": "UP", "mtu": 1500,
         "addr_info": [{"family": "inet", "local": "169.254.154.14", "prefixlen": 16}]},
        {"ifname": "wlp2s0", "flags": ["UP", "LOWER_UP", "BROADCAST"], "operstate": "UP", "mtu": 1500,
         "addr_info": [{"family": "inet", "local": "10.1.2.92", "prefixlen": 22}]},
        {"ifname": "eno2", "flags": ["UP", "BROADCAST"], "operstate": "DOWN", "mtu": 1500,
         "addr_info": []},
    ]
    items = netif._parse_linux_interfaces(rows, sys_root)
    assert [(n.name, n.ip, n.kind, n.up) for n in items] == [
        ("eno1", "169.254.154.14", "ethernet", True),
        ("wlp2s0", "10.1.2.92", "wifi", True),
        ("eno2", "", "ethernet", False),
    ]
    assert items[0].mask == "255.255.0.0"
    assert items[0].broadcast == "169.254.255.255"
    assert items[0].mac == "a4:bb:6d:a0:0e:e5"
    assert items[0].speed_bps == 1_000_000_000
    monkeypatch.setattr(netif, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(netif, "_linux_interfaces", lambda: items)
    assert netif.resolve("eno1") == items[0]
    assert items[0] in netif.ipv4_interfaces()
    assert items[1] in netif.ipv4_interfaces()
    assert items[2] not in netif.ipv4_interfaces()
