"""Evidence retention: OK images expire before NG ones, low disk deletes the oldest OK first, protected days stay."""
from datetime import date, timedelta

from clcvision.runtime import housekeeping
from clcvision.runtime.housekeeping import Housekeeper, RetentionPolicy

TODAY = date(2026, 11, 19)


class Audit:
    def __init__(self):
        self.events = []

    def log(self, event, user, details=None):
        self.events.append((event, user, details))


def _make(root, age, iid, size=1000):
    d = root / "evidence" / (TODAY - timedelta(days=age)).isoformat()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{iid}_main.png").write_bytes(b"x" * size)
    (d / f"{iid}_main_ovl.jpg").write_bytes(b"y" * 10)
    return d


def test_age_limits_keep_ng_evidence_longer(tmp_path):
    old = _make(tmp_path, 40, 1)            # OK, 40 days: deleted
    _make(tmp_path, 40, 2)                  # NG, 40 days: kept
    ancient = _make(tmp_path, 400, 3)       # NG, 400 days: deleted, folder removed
    recent = _make(tmp_path, 5, 4)          # OK, 5 days: kept
    _make(tmp_path, 40, 5)                  # challenge (OK total), 40 days: kept like NG
    (tmp_path / "evidence" / "notes.txt").write_text("not evidence")
    classes = {1: (1, False), 2: (2, False), 3: (2, False), 4: (1, False), 5: (1, True)}
    audit = Audit()
    hk = Housekeeper(tmp_path, lambda ids: {i: classes[i] for i in ids if i in classes}, audit=audit,
                     policy=RetentionPolicy(30, 365, 0, 0, 7), free=lambda: 10**12, today=lambda: TODAY)
    s = hk.run_once()
    assert not (old / "1_main.png").exists() and (old / "2_main.png").exists() and (old / "5_main.png").exists()
    assert not ancient.exists() and (recent / "4_main.png").exists()
    assert (tmp_path / "evidence" / "notes.txt").exists()
    assert s["by_reason"] == {"ok_age": 2, "ng_age": 2, "disk": 0} and s["deleted_files"] == 4
    assert audit.events and audit.events[0][0] == "evidence.retention"


def test_low_disk_deletes_oldest_ok_first_and_spares_protected_days(tmp_path):
    a = _make(tmp_path, 20, 10)
    b = _make(tmp_path, 15, 11)
    keep = _make(tmp_path, 3, 12)
    ng = _make(tmp_path, 25, 13)
    ev = tmp_path / "evidence"

    def free():                               # free space grows as PNG files go
        return 10_000 - sum(f.stat().st_size for f in ev.rglob("*.png"))

    classes = {10: (1, False), 11: (1, False), 12: (1, False), 13: (2, False)}
    hk = Housekeeper(tmp_path, lambda ids: {i: classes[i] for i in ids}, policy=RetentionPolicy(30, 365, 7.6e-6, 0, 7),
                     free=free, today=lambda: TODAY)
    s = hk.run_once()                         # target 7600 B free: 6000 at start
    assert not a.exists() and not b.exists() and (keep / "12_main.png").exists() and (ng / "13_main.png").exists()
    assert s["by_reason"]["disk"] == 4


def test_nothing_to_do_is_quiet(tmp_path):
    audit = Audit()
    s = Housekeeper(tmp_path, lambda ids: {}, audit=audit, policy=RetentionPolicy(), free=lambda: 10**12,
                    today=lambda: TODAY).run_once()
    assert s["deleted_files"] == 0 and audit.events == [] and s["low_disk"] is False


def test_low_disk_makes_the_station_not_ready(tmp_path, monkeypatch):
    from tests.test_runtime_fakes import Rig
    monkeypatch.setattr(housekeeping, "free_bytes", lambda path: int(1e9))
    monkeypatch.setenv("CLCV_MIN_FREE_GB", "2")
    rig = Rig(tmp_path)
    try:
        reasons = rig.station.status()["not_ready_reasons"]
        assert any(r["code"] == 5001 and "Disk almost full" in r["text"] for r in reasons)
    finally:
        rig.close()
