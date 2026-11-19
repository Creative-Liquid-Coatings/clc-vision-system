import math
import sqlite3

import numpy as np
import pytest

from clcvision.model.geometry import Pose2D
from clcvision.model.program import Program
from clcvision.model.results import InspectionResult, Overlay, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.store.codec import inspection_result_from_dict, to_jsonable
from clcvision.store.db import KV_ACTIVE_PROGRAM, SCHEMA_VERSION, Store


def _result(iid: int, total=TotalStatus.NG, *, is_test=False, program=7, ts="2026-11-18T15:00:00.000+00:00",
             source="trigger") -> InspectionResult:
    pose = Pose2D(120.5, 64.25, math.radians(12.5), 4.0)
    tools = [ToolResult("locator", ToolStatus.OK, values={"score": np.float32(0.93)}, pose=pose, time_ms=1.5),
             ToolResult("clip", ToolStatus.NG, values={"area": np.int64(3), "nil": float("nan"), "arr": np.arange(3)},
                        reason=1, message="clip missing", action="check clip 1",
                        overlays=[Overlay("polygon", [[1.0, 2.0], [3.0, 4.0]], "clip", "ng")])]
    return InspectionResult(
        inspection_id=iid, part_seq=41, program_number=program, program_revision=2, program_signature=-1166534977,
        variant=3, total=total, tools=tools, first_fail="clip", reason_code=201,
        camera_serials={"main": "SN0001"}, settings_hashes={"main": "abc"}, timings_ms={"cycle": 12.5},
        started_at=ts, finished_at=ts, is_test=is_test, evidence={"main": "C:/x/1_main.png"}, source=source)


def test_migration_sets_user_version_and_is_idempotent(tmp_path):
    db = tmp_path / "clcvision.db"
    s = Store(db)
    assert s.schema_version() == SCHEMA_VERSION
    s.kv_set("k", {"a": 1})
    s.close()
    s2 = Store(db)
    assert s2.schema_version() == SCHEMA_VERSION and s2.kv_get("k") == {"a": 1}
    s2.close()


def test_newer_schema_is_refused(tmp_path):
    db = tmp_path / "clcvision.db"
    Store(db).close()
    con = sqlite3.connect(db)
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    con.commit()
    con.close()
    with pytest.raises(RuntimeError, match="Refusing"):
        Store(db)


def test_wal_mode(tmp_path):
    s = Store(tmp_path / "x.db")
    assert s._one("PRAGMA journal_mode")[0].lower() == "wal"
    s.close()


def test_result_round_trip_including_from_dict(tmp_path):
    s = Store(tmp_path / "x.db")
    iid = s.allocate_result_id()
    r = _result(iid)
    s.add_result(r)
    back = s.get_result(iid)
    assert back.total == TotalStatus.NG and back.reason_code == 201 and back.part_seq == 41
    assert back.tools[1].status == ToolStatus.NG and back.tools[1].values["area"] == 3
    assert back.tools[1].values["nil"] is None and back.tools[1].values["arr"] == [0, 1, 2]
    assert back.tools[1].overlays[0].points == [[1.0, 2.0], [3.0, 4.0]]
    pose = back.tools[0].pose
    assert pose.x == 120.5 and pose.scale == 4.0 and math.isclose(pose.theta, math.radians(12.5))
    assert to_jsonable(back.to_dict()) == to_jsonable(r.to_dict())
    again = inspection_result_from_dict(back.to_dict())
    assert to_jsonable(again.to_dict()) == to_jsonable(r.to_dict())
    s.close()


def test_from_dict_fails_closed_on_unknown_status():
    d = _result(1).to_dict()
    d["total"] = 99
    d["tools"][0]["status"] = 42
    r = inspection_result_from_dict(d)
    assert r.total == TotalStatus.NOT_EVALUATED and r.tools[0].status == ToolStatus.ERROR


def test_result_ids_are_monotonic_and_survive_reopen(tmp_path):
    db = tmp_path / "x.db"
    s = Store(db)
    a, b = s.allocate_result_id(), s.allocate_result_id()
    assert b == a + 1
    s.close()
    s = Store(db)
    assert s.allocate_result_id() == b + 1
    s.close()


def test_duplicate_result_id_is_rejected(tmp_path):
    s = Store(tmp_path / "x.db")
    s.add_result(_result(5))
    with pytest.raises(sqlite3.IntegrityError):
        s.add_result(_result(5))
    s.close()


def test_query_filters(tmp_path):
    s = Store(tmp_path / "x.db")
    s.add_result(_result(1, TotalStatus.OK, ts="2026-11-18T10:00:00.000+00:00"))
    s.add_result(_result(2, TotalStatus.NG, ts="2026-11-18T11:00:00.000+00:00"))
    s.add_result(_result(3, TotalStatus.NG, is_test=True, ts="2026-11-18T12:00:00.000+00:00", source="replay"))
    s.add_result(_result(4, TotalStatus.NOT_EVALUATED, program=9, ts="2026-11-18T13:00:00.000+00:00"))
    ids = lambda rs: [r.inspection_id for r in rs]  # noqa: E731
    assert ids(s.query_results()) == [4, 3, 2, 1]
    assert ids(s.query_results(filters={"total": "NG"})) == [3, 2]
    assert ids(s.query_results(filters={"total": [1, 3]})) == [4, 1]
    assert ids(s.query_results(filters={"program": 9})) == [4]
    assert ids(s.query_results(filters={"is_test": False, "total": "NG"})) == [2]
    assert ids(s.query_results(filters={"source": "replay"})) == [3]
    assert ids(s.query_results(filters={"since": "2026-11-18T11:00:00+00:00",
                                        "until": "2026-11-18T12:30:00Z"})) == [3, 2]
    assert ids(s.query_results(limit=2, offset=1)) == [3, 2]
    assert s.count_results({"total": "NG"}) == 2
    s.close()


def test_kv_update_is_atomic_read_modify_write(tmp_path):
    s = Store(tmp_path / "x.db")
    for _ in range(5):
        s.kv_update("c", lambda v: (v or 0) + 1, 0)
    assert s.kv_get("c") == 5 and s.kv_get("missing", "dflt") == "dflt"
    s.close()


def test_one_active_revision_per_number_enforced_by_database(tmp_path):
    s = Store(tmp_path / "x.db")
    s.program_save(Program(number=3, revision=1, name="a", state="active"))
    with pytest.raises(sqlite3.IntegrityError):
        s.program_save(Program(number=3, revision=2, name="a", state="active"))
    s.program_save(Program(number=3, revision=2, name="a", state="approved"))
    assert s.program_active(3).revision == 1 and s.program_latest(3).revision == 2
    meta = s.program_meta(3, 2)
    assert meta["sha256"] == Program(number=3, revision=2, name="a").content_sha256()
    s.close()


def test_transaction_rolls_back_everything(tmp_path):
    s = Store(tmp_path / "x.db")
    with pytest.raises(ValueError):
        with s.transaction():
            s.kv_set(KV_ACTIVE_PROGRAM, 4)
            s.kv_set("other", 1)
            raise ValueError("boom")
    assert s.kv_get(KV_ACTIVE_PROGRAM) is None and s.kv_get("other") is None
    s.close()


def test_audit_table_is_append_only(tmp_path):
    s = Store(tmp_path / "x.db")
    s.audit_append("t", "u", "e", "{}", lambda prev: "h" * 64)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        with s.transaction() as c:
            c.execute("UPDATE audit SET user = 'mallory'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        with s.transaction() as c:
            c.execute("DELETE FROM audit")
    s.close()
