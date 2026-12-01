"""Backup and restore (clcvision.ops.backup): a round trip brings programs (all revisions), settings and folders back
exactly; a changed byte, an extra file, another software line or database schema is refused; a safety backup comes
first; station mode is never restored; the daily timer and pruning."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from clcvision.ops import backup as bk
from clcvision.ops import settings as ops_settings
from clcvision.runtime.services import ServiceError


def programs(db: Path) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(db)) as c:
        return c.execute("SELECT * FROM programs ORDER BY number, revision").fetchall()


def kv(db: Path, key: str) -> str | None:
    with contextlib.closing(sqlite3.connect(db)) as c:
        row = c.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def sql(db: Path, *stmts: tuple) -> None:
    with contextlib.closing(sqlite3.connect(db)) as c, c:
        for s in stmts:
            c.execute(*s)


@pytest.fixture()
def station(tmp_path):
    """A real station data folder: database with an approved, active program + configuration files."""
    from tests.test_runtime_fakes import Rig
    rig = Rig(tmp_path)
    second = rig.programs.save_draft(rig.program, "alice")                  # a second revision (draft)
    rig.store.kv_set("challenge.policy", {"every": "shift"})
    rig.close()
    data = tmp_path / "data"
    (data / "cad_models").mkdir(parents=True, exist_ok=True)
    (data / "cad_models" / "bracket.step").write_bytes(b"ISO-10303-21;" + bytes(range(256)) * 40)
    (data / "fleet").mkdir(exist_ok=True)
    (data / "fleet" / "fleet.json").write_text('{"bindings": {"s1/main": "SN0001"}}', encoding="utf-8")
    (data / "ptz").mkdir(exist_ok=True)
    (data / "ptz" / "hd-camera.json").write_text('{"zoom": [1, 10]}', encoding="utf-8")
    (data / "drawings").mkdir(exist_ok=True)
    (data / "drawings" / "1001-A.pdf").write_bytes(b"%PDF-1.4 drawing")
    ops_settings.save(data, ops_settings.OpsSettings(keep_ok_days=45))
    assert second.revision == 2
    return data


def rewrite(src: Path, dst: Path, change) -> None:
    with zipfile.ZipFile(src) as zin:
        items = {n: zin.read(n) for n in zin.namelist()}
    change(items)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in items.items():
            z.writestr(n, b)


def test_backup_has_a_manifest_with_a_checksum_per_file(station):
    s = bk.create_backup(station, user="eng", station="s1")
    assert bk.NAME.match(s["name"]) and s["counts"]["program_revisions"] == 2
    with zipfile.ZipFile(s["path"]) as z:
        m = json.loads(z.read("manifest.json"))
        paths = {e["path"] for e in m["files"]}
        assert {"db/programs.json", "db/settings.json", "db/audit.jsonl", "files/cad_models/bracket.step",
                "files/fleet/fleet.json", "files/ptz/hd-camera.json", "files/drawings/1001-A.pdf",
                "files/ops/settings.json"} <= paths
        assert "db/results.jsonl" not in paths and not any(p.startswith("files/library/") for p in paths)
        for e in m["files"]:
            import hashlib
            assert hashlib.sha256(z.read(e["path"])).hexdigest() == e["sha256"]
    assert m["format"] == "clcv-backup" and m["schema_version"] > 0 and m["user"] == "eng"
    v = bk.verify(s["path"], station)
    assert v["ok"] and v["problems"] == []
    listed = bk.list_backups(station)
    assert listed[0]["name"] == s["name"] and listed[0]["counts"]["program_revisions"] == 2


def test_round_trip_restores_programs_and_files_exactly(station):
    db = station / "clcvision.db"
    before = programs(db)
    fleet_before = (station / "fleet" / "fleet.json").read_bytes()
    s = bk.create_backup(station, user="eng", station="s1")
    # the station changes after the backup
    sql(db, ("DELETE FROM programs WHERE revision = 2",),
        ("UPDATE kv SET value = ? WHERE key = 'challenge.policy'", ('{"every": "never"}',)),
        ("INSERT INTO kv(key, value, updated_at) VALUES('station.mode', 'production', 'x') ON CONFLICT(key) DO UPDATE SET value = 'production'",))
    (station / "fleet" / "fleet.json").write_text('{"bindings": {}}', encoding="utf-8")
    (station / "ptz" / "hd-camera.json").unlink()
    (station / "cad_models" / "new-part.step").write_bytes(b"new")
    pv = bk.preview(s["path"], station)
    assert pv["ok"]
    assert len(pv["changes"]["programs"]["comes_back"]) == 1 and pv["changes"]["programs"]["same"] == 1
    assert "challenge.policy" in pv["changes"]["settings"]["changes"]
    assert "station.mode" not in str(pv["changes"]["settings"])                       # never restored
    assert pv["changes"]["cameras"]["changes"] == ["fleet/fleet.json"]
    assert pv["changes"]["ptz"]["comes_back"] == ["ptz/hd-camera.json"]
    assert pv["changes"]["cad"]["goes"] == ["cad_models/new-part.step"]
    staged = bk.stage_restore(station, s["path"], user="eng", station="s1")
    assert (station / "backups" / staged["safety_backup"]).is_file() and bk.pending(station)["backup"] == s["name"]
    safety = bk.verify(station / "backups" / staged["safety_backup"], station)
    assert safety["ok"] and safety["manifest"]["reason"] == "safety"
    res = bk.apply_pending(station)                                                    # next server start
    assert res["ok"], res
    assert programs(db) == before
    assert (station / "fleet" / "fleet.json").read_bytes() == fleet_before
    assert (station / "ptz" / "hd-camera.json").is_file()
    assert not (station / "cad_models" / "new-part.step").exists()
    moved = list((station / "ops" / "replaced").rglob("new-part.step"))
    assert moved and moved[0].read_bytes() == b"new"                                  # moved aside, not deleted
    assert json.loads(kv(db, "challenge.policy")) == {"every": "shift"}
    assert kv(db, "station.mode") == "production"
    assert ops_settings.load(station).keep_ok_days == 45
    assert bk.pending(station) is None and bk.apply_pending(station) is None
    first = bk.take_result_for_audit(station)
    assert first["ok"] and first["counts"]["program_revisions"] == 2 and bk.take_result_for_audit(station) is None


def test_a_changed_byte_is_refused(station, tmp_path):
    s = bk.create_backup(station, user="eng")
    bad = station / "backups" / "clcv-backup-s1-20261125-120000-upload.zip"

    def flip(items):
        b = bytearray(items["files/cad_models/bracket.step"])
        b[100] ^= 0x01
        items["files/cad_models/bracket.step"] = bytes(b)
    rewrite(Path(s["path"]), bad, flip)
    v = bk.verify(bad, station)
    assert not v["ok"] and any("bracket.step does not match its checksum" in p for p in v["problems"])
    with pytest.raises(ServiceError) as e:
        bk.stage_restore(station, bad, user="eng")
    assert e.value.code == "backup_refused" and bk.pending(station) is None
    assert not list((station / "backups").glob("*-safety.zip"))                       # refused before any change


@pytest.mark.parametrize(("change", "words"), [
    (lambda it: it.__setitem__("files/fleet/extra.json", b"{}"), "not listed in the manifest"),
    (lambda it: it.pop("files/ptz/hd-camera.json"), "is missing"),
    (lambda it: it.__setitem__("manifest.json", json.dumps({**json.loads(it["manifest.json"]), "app_version": "9.9.0"}).encode()), "software 9.9.0"),
    (lambda it: it.__setitem__("manifest.json", json.dumps({**json.loads(it["manifest.json"]), "schema_version": 999}).encode()), "schema v999"),
    (lambda it: it.__setitem__("manifest.json", json.dumps({**json.loads(it["manifest.json"]), "format_version": 2}).encode()), "format version 2"),
    (lambda it: it.pop("manifest.json"), "not a station backup"),
])
def test_other_versions_and_damaged_backups_are_refused(station, change, words):
    s = bk.create_backup(station, user="eng")
    bad = station / "backups" / "clcv-backup-s1-20261125-120001-upload.zip"
    rewrite(Path(s["path"]), bad, change)
    v = bk.verify(bad, station)
    assert not v["ok"] and any(words in p for p in v["problems"]), v["problems"]


def test_not_a_zip_is_refused(station):
    p = station / "backups" / "x.zip"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"this is not a zip")
    v = bk.verify(p, station)
    assert not v["ok"] and "not a readable zip" in v["problems"][0]


def test_optional_parts_and_pruning(station):
    (station / "library").mkdir(exist_ok=True)
    (station / "library" / "ref.png").write_bytes(b"\x89PNG ref")
    s = bk.create_backup(station, user="eng", include=list(bk.DEFAULT) + ["library", "results"])
    with zipfile.ZipFile(s["path"]) as z:
        names = set(z.namelist())
    assert "files/library/ref.png" in names and "db/results.jsonl" in names
    with pytest.raises(ServiceError):
        bk.create_backup(station, include=["nonsense"])
    for _ in range(4):
        bk.create_backup(station, reason="daily", keep=2)
    daily = sorted(p.name for p in (station / "backups").glob("*-daily.zip"))
    assert len(daily) == 2
    assert len(list((station / "backups").glob("*-manual.zip"))) == 1               # other kinds are not pruned


def test_extra_folder_copy(station, tmp_path):
    extra = tmp_path / "usb"
    s = bk.create_backup(station, extra_dir=str(extra), keep=3)
    assert (extra / s["name"]).is_file() and s["extra_copy"]


class Audit:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def log(self, event, user, details):
        self.events.append((event, user, details))


def test_services_daily_backup_timer_and_audit(station):
    from clcvision.ops.services import OpsServices
    audit = Audit()
    ctx = SimpleNamespace(settings=SimpleNamespace(data_dir=station, station_id="s1"), audit=audit, station=None)
    ops = OpsServices(ctx)
    ops_settings.save(station, ops_settings.OpsSettings(backup_time="02:30", backup_keep=3))
    assert not ops.daily_due(dt.datetime(2026, 11, 25, 2, 0))
    assert ops.daily_due(dt.datetime(2026, 11, 25, 2, 31))
    s = ops.make_backup("system", reason="daily")
    assert not ops.daily_due(dt.datetime.now().replace(hour=23, minute=59))
    st = ops.backup_state()
    assert st["last"]["ok"] and st["last"]["name"] == s["name"] and st["daily"]["time"] == "02:30"
    assert st["daily"]["next"].endswith("02:30")
    assert [e for e, _u, _d in audit.events] == ["ops.backup"]
    out = ops.stage_restore(s["name"], "eng")
    assert out["restarting"] is False and bk.pending(station)                       # not under the watchdog
    assert [e for e, _u, _d in audit.events][-1] == "ops.restore_requested"
    bk.apply_pending(station)
    assert ops.audit_restore_result()["ok"] and audit.events[-1][0] == "ops.restore"
    changed = ops.update_settings({"keep_ok_days": 20}, "eng")
    assert changed.keep_ok_days == 20 and audit.events[-1][0] == "ops.settings"
    assert audit.events[-1][2]["changes"]["keep_ok_days"] == [30, 20]


def test_program_restore_cannot_drop_registered_checks(station):
    from clcvision.store.db import Store
    from tests.test_runtime_programs import required_clip_plan

    old = bk.create_backup(station, include=["programs"])
    store = Store(station / "clcvision.db")
    try:
        store.program_save(required_clip_plan(store.program_get(7, 2)))
    finally:
        store.close()
    assert not bk.preview(old["path"], station)["ok"]
    with pytest.raises(ServiceError, match="required checks"):
        bk.stage_restore(station, old["path"], user="eng", categories=["programs"])
