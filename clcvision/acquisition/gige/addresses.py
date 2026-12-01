"""Locally remembered GigE addresses, shared by commissioning and the capture driver."""
from __future__ import annotations

import ipaddress
import json
import threading
from pathlib import Path

_lock = threading.Lock()


def _path(data_dir: Path) -> Path:
    return data_dir / "fleet" / "gige_ips.json"


def load(data_dir: Path) -> list[str]:
    try:
        saved = json.loads(_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(saved, list):
        return []
    addresses = []
    for value in saved:
        try:
            addresses.append(str(ipaddress.IPv4Address(str(value))))
        except ValueError:
            continue
    return list(dict.fromkeys(addresses))


def remember(data_dir: Path, ip: str) -> None:
    with _lock:
        addresses = load(data_dir)
        if ip in addresses:
            return
        path = _path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps([*addresses, ip], indent=1), encoding="utf-8")
        tmp.replace(path)
