"""Disk-space guard (clcvision.ops.disk) with a fake disk: warning / critical limits in % and GB, the station's NOT
READY reason, the banner on every page and the Health level."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clcvision.ops import disk, forget
from clcvision.ops import settings as ops_settings

GB = 10 ** 9


@pytest.mark.parametrize(("free_gb", "total_gb", "level"), [
    (300, 1000, "ok"),
    (140, 1000, "warn"),          # 14 % free
    (40, 1000, "critical"),       # 4 % free
    (18, 100, "warn"),            # 18 % but below 20 GB
    (21, 100, "ok"),
    (4.9, 50, "critical"),        # 9.8 % but below 5 GB
])
def test_levels(free_gb, total_gb, level):
    st = disk.evaluate(int(free_gb * GB), int(total_gb * GB))
    assert st["level"] == level
    if level == "critical":
        assert st["text"].startswith("Disk almost full - free space or lower the picture retention")
        assert "retention" in st["action"]


def test_limits_come_from_the_settings(tmp_path):
    s = ops_settings.validate({"disk_warn_pct": 50, "disk_crit_pct": 40, "disk_crit_gb": 1, "disk_warn_gb": 2})
    ops_settings.save(tmp_path, s)
    assert ops_settings.load(tmp_path).disk_warn_pct == 50
    assert disk.evaluate(45 * GB, 100 * GB, ops_settings.load(tmp_path))["level"] == "warn"
    assert disk.evaluate(35 * GB, 100 * GB, ops_settings.load(tmp_path))["level"] == "critical"


def test_bad_settings_are_refused_in_plain_words():
    from clcvision.runtime.services import ServiceError
    with pytest.raises(ServiceError, match="below the warning"):
        ops_settings.validate({"disk_crit_pct": 20, "disk_warn_pct": 10})
    with pytest.raises(ServiceError, match="at least as long"):
        ops_settings.validate({"keep_ok_days": 90, "keep_ng_days": 30})
    with pytest.raises(ServiceError, match="HH:MM"):
        ops_settings.validate({"backup_time": "25:00"})
    with pytest.raises(ServiceError, match="between"):
        ops_settings.validate({"keep_ok_days": 0})


def test_guard_caches_and_reports_an_unreadable_disk(tmp_path):
    calls = []

    def usage(path: Path):
        calls.append(path)
        return 100 * GB, 50 * GB

    g = disk.DiskGuard(tmp_path, usage_fn=usage)
    assert g.status()["level"] == "ok" and g.status()["level"] == "ok" and len(calls) == 1
    assert g.status(fresh=True) and len(calls) == 2

    def broken(path: Path):
        raise OSError("device not ready")

    st = disk.DiskGuard(tmp_path, usage_fn=broken).status()
    assert st["level"] == "critical" and "could not be read" in st["text"]


def test_critical_disk_makes_the_station_not_ready_with_the_plain_text(tmp_path, monkeypatch):
    from clcvision.runtime import housekeeping
    from tests.test_runtime_fakes import Rig
    monkeypatch.setattr(disk, "usage", lambda path: (2000 * GB, 30 * GB))       # 1.5 % free on a 2 TB disk
    monkeypatch.setattr(housekeeping, "free_bytes", lambda path: 30 * GB)
    rig = Rig(tmp_path)
    try:
        reasons = rig.station.status()["not_ready_reasons"]
        hit = [r for r in reasons if r["code"] == 5001]
        assert hit and "Disk almost full - free space or lower the picture retention" in hit[0]["text"]
        monkeypatch.setattr(disk, "usage", lambda path: (2000 * GB, 300 * GB))  # 15 %: only a warning
        monkeypatch.setattr(housekeeping, "free_bytes", lambda path: 300 * GB)
        rig.station.__dict__.pop("_disk_cache", None)                         # the station re-reads every 30 s
        assert not any(r["code"] == 5001 for r in rig.station.status()["not_ready_reasons"])
    finally:
        rig.close()


def _client(tmp_path, role="technician"):
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    app = create_app(build_fake_context(data_dir=tmp_path), version="t")
    c = TestClient(app)
    c.cookies.set("clcv_user", f"Pat|{role}")
    return app, c


def test_banner_and_health_follow_the_disk(tmp_path, monkeypatch):
    app, c = _client(tmp_path)
    try:
        monkeypatch.setattr(disk, "usage", lambda path: (1000 * GB, 600 * GB))
        assert c.get("/api/ops/banner").json() == {"level": "ok"}
        forget(app.state.ctx)
        monkeypatch.setattr(disk, "usage", lambda path: (1000 * GB, 100 * GB))
        b = c.get("/api/ops/banner").json()
        assert b["level"] == "warn" and "getting low" in b["text"] and b["href"] == "/health"
        assert c.get("/api/health").json()["level"] in ("yellow", "red")
        forget(app.state.ctx)
        monkeypatch.setattr(disk, "usage", lambda path: (1000 * GB, 10 * GB))
        b = c.get("/api/ops/banner").json()
        assert b["level"] == "critical" and b["text"].startswith("Disk almost full")
        h = c.get("/api/health?detail=1").json()
        assert h["level"] == "red" and any(p["area"] == "Disk" and p["level"] == "red" for p in h["problems"])
        assert h["disk"]["free_gb"] == 10.0
    finally:
        forget(app.state.ctx)
