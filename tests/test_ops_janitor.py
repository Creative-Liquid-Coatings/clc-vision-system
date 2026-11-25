"""Picture retention janitor (clcvision.ops.janitor) on a synthetic dated picture tree: OK 30 days, NG 180 days,
challenge and pinned pictures kept, size cap oldest first, disk critical, never during an inspection, the ledger
behind "picture removed by retention", and the audited summary."""
from __future__ import annotations

import datetime as dt
import threading
import time
from pathlib import Path

from clcvision.ops import janitor as jmod
from clcvision.ops import settings as ops_settings
from clcvision.ops.janitor import RetentionJanitor

TODAY = dt.date(2026, 11, 25)
GB = 10 ** 9


class Audit:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def log(self, event, user, details):
        self.events.append((event, user, details))


def pic(root: Path, days_ago: int, iid: int, role: str = "main", size: int = 1000, ovl: bool = True) -> Path:
    d = root / "evidence" / (TODAY - dt.timedelta(days=days_ago)).isoformat()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{iid}_{role}.png").write_bytes(b"p" * size)
    if ovl:
        (d / f"{iid}_{role}_ovl.jpg").write_bytes(b"o" * 100)
    return d / f"{iid}_{role}.png"


def make(tmp_path, classes, *, settings=None, usage=None, busy=None, audit=None):
    s = settings or ops_settings.OpsSettings()
    return RetentionJanitor(tmp_path, lambda ids: {i: classes[i] for i in ids if i in classes}, audit=audit,
                            busy=busy, settings_fn=lambda: s, usage_fn=usage or (lambda p: (1000 * GB, 900 * GB)),
                            today=lambda: TODAY)


def test_age_rules_keep_challenge_and_pinned_and_leave_a_ledger(tmp_path):
    ok_old = pic(tmp_path, 31, 1)
    ok_new = pic(tmp_path, 29, 2)
    ng_mid = pic(tmp_path, 100, 3)
    ng_old = pic(tmp_path, 181, 4)
    ch_old = pic(tmp_path, 400, 5)
    pin_old = pic(tmp_path, 400, 6)
    orphan = pic(tmp_path, 40, 7)                     # no result row: follows the OK rule
    jmod.set_pin(tmp_path, 6, True)
    classes = {1: (1, False), 2: (1, False), 3: (2, False), 4: (2, False), 5: (2, True), 6: (2, False)}
    audit = Audit()
    s = make(tmp_path, classes, audit=audit).run_once()
    assert not ok_old.exists() and not ng_old.exists() and not orphan.exists()
    assert not ok_old.with_name("1_main_ovl.jpg").exists()
    assert ok_new.exists() and ng_mid.exists() and ch_old.exists() and pin_old.exists()
    assert s["by_rule"] == {"ok_age": 2, "ng_age": 1, "cap": 0, "disk": 0}
    assert s["kept_old"] == {"challenge": 1, "pinned": 1} and s["removed_files"] == 6
    note = jmod.removed_note(tmp_path, 1)
    assert note["text"].startswith("Picture removed by retention (") and note["rule"] == "ok_age" and note["roles"] == ["main"]
    assert jmod.removed_note(tmp_path, 2) is None and jmod.removed_count(tmp_path) == 3
    ev, user, details = audit.events[0]
    assert ev == "evidence.retention" and user == "system" and details["removed_results"] == 3
    assert not (tmp_path / "evidence" / (TODAY - dt.timedelta(days=181)).isoformat()).exists()   # empty day folder tidied
    s2 = make(tmp_path, classes, audit=audit).run_once()
    assert s2["removed_results"] == 0 and len(audit.events) == 1                                # a quiet pass is not audited


def test_size_cap_removes_oldest_ok_first_then_ng_and_spares_recent_days(tmp_path):
    a = pic(tmp_path, 20, 10, size=4000, ovl=False)
    b = pic(tmp_path, 15, 11, size=4000, ovl=False)
    n = pic(tmp_path, 25, 12, size=4000, ovl=False)
    recent = pic(tmp_path, 2, 13, size=4000, ovl=False)
    classes = {10: (1, False), 11: (1, False), 12: (2, False), 13: (1, False)}
    s = ops_settings.OpsSettings(picture_cap_gb=9000 / GB, protect_days=7)
    out = make(tmp_path, classes, settings=s).run_once()
    assert not a.exists() and not b.exists() and n.exists() and recent.exists()   # 16000 -> 8000 B <= 95 % of 9000
    assert out["by_rule"]["cap"] == 2
    s = ops_settings.OpsSettings(picture_cap_gb=5000 / GB, protect_days=7)
    make(tmp_path, classes, settings=s).run_once()
    assert not n.exists() and recent.exists()                                      # then NG; never the last 7 days


def test_disk_critical_removes_old_ok_pictures_until_it_is_not(tmp_path):
    old = [pic(tmp_path, 20 - i, 20 + i, size=1000, ovl=False) for i in range(5)]
    ng = pic(tmp_path, 25, 30, size=1000, ovl=False)
    keep = pic(tmp_path, 3, 31, size=1000, ovl=False)
    classes = {**{20 + i: (1, False) for i in range(5)}, 30: (2, False), 31: (1, False)}
    ev = tmp_path / "evidence"

    def usage(p):                                     # 100 GB disk; critical below 5 GB (5 %): +1 GB per removed file
        gone = 7000 - sum(f.stat().st_size for f in ev.rglob("*.png"))
        return 100 * GB, int(3.998 * GB) + gone * 1_000_000
    s = make(tmp_path, classes, usage=usage).run_once()
    assert s["by_rule"]["disk"] == 2 and not old[0].exists() and not old[1].exists() and old[2].exists()
    assert ng.exists() and keep.exists() and s["disk"] == "warn"                   # no longer critical: stops there


def test_never_during_an_inspection(tmp_path, monkeypatch):
    p = pic(tmp_path, 40, 1)
    busy = {"on": True}
    j = make(tmp_path, {1: (1, False)}, busy=lambda: busy["on"])
    monkeypatch.setattr(RetentionJanitor, "BUSY_WAIT_S", 0.3)
    s = j.run_once()
    assert p.exists() and s["interrupted"] and s["removed_results"] == 0           # station stayed busy: gave up
    threading.Timer(0.15, lambda: busy.update(on=False)).start()
    monkeypatch.setattr(RetentionJanitor, "BUSY_WAIT_S", 5.0)
    t0 = time.monotonic()
    s = j.run_once()
    assert not p.exists() and s["removed_results"] == 1 and time.monotonic() - t0 >= 0.1   # waited for the part


def test_one_pass_at_a_time_and_the_background_thread(tmp_path):
    pic(tmp_path, 40, 1)
    j = make(tmp_path, {1: (1, False)})
    assert j._run_lock.acquire()
    try:
        assert "already running" in j.run_once().get("skipped", "")
    finally:
        j._run_lock.release()
    j.start(delay_s=0.05)
    try:
        deadline = time.monotonic() + 5
        while not j.last and time.monotonic() < deadline:
            time.sleep(0.02)
        assert j.last["removed_results"] == 1 and j.next_at is not None
    finally:
        j.close()


def test_picture_stats(tmp_path):
    pic(tmp_path, 3, 1, size=500)
    pic(tmp_path, 1, 2, size=500)
    st = jmod.picture_stats(tmp_path)
    assert st["files"] == 4 and st["bytes"] == 1200 and st["days"] == 2 and st["oldest"] == (TODAY - dt.timedelta(days=3)).isoformat()
