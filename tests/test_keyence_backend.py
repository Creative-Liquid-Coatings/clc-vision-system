"""Lead backend for the controller-style pass (2026-11-25): result filters reach the database, the not-OK filter,
result counts, history thumbnails and "Clear statistics"."""
from __future__ import annotations

from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.model.status import TotalStatus
from clcvision.store.db import _result_where
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from clcvision.web.routes._trend import tool_stats
from clcvision.web.routes.results import build_filters
from tests.test_runtime_aim import make_station, ptz_program, world  # noqa: F401 (fixture)

ENG = {"Cookie": "clcv_user=Jarvis%7Cengineer"}
OPS = {"Cookie": "clcv_user=Op%7Coperator"}


def test_the_program_filter_reaches_the_database():
    # the web layer sent "program_number", the database reads "program": the filter was ignored on the station
    where, params = _result_where(build_filters(None, 12, None, None, None, None, None))
    assert "program = ?" in where and 12 in params


def test_not_ok_means_every_judgement_but_ok():
    f = build_filters("not_ok", None, None, None, None, None, None)
    assert sorted(f["total"]) == sorted(int(s) for s in TotalStatus if s != TotalStatus.OK)
    where, params = _result_where(f)
    assert any(w.startswith("total IN") for w in where) and int(TotalStatus.OK) not in params


@pytest.fixture()
def client(tmp_path):
    return TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))


def test_counts_add_up_and_not_ok_holds_no_ok(client):
    n = lambda q: client.get("/api/results?count=1&limit=1" + q, headers=ENG).json()["total_count"]   # noqa: E731
    assert isinstance(n(""), int) and n("") == n("&total=OK") + n("&total=NOT_OK")
    bad = client.get("/api/results?total=NOT_OK&limit=100", headers=ENG).json()["items"]
    assert all(r["total_name"] != "OK" for r in bad)


def test_history_thumbnails_are_small_jpegs(client):
    one = next(r for r in client.get("/api/results?limit=50", headers=ENG).json()["items"] if r.get("roles"))
    role = one["roles"][0]
    r = client.get(f"/api/results/{one['id']}/thumb/{role}.jpg?w=200", headers=ENG)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    img = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None and img.shape[1] <= 200
    assert client.get(f"/api/results/{one['id']}/thumb/{role}.jpg?w=200", headers=ENG).content == r.content


def test_clear_statistics_starts_a_new_window_engineer_only(client):
    newest = client.get("/api/results?limit=1", headers=ENG).json()["items"][0]
    prog, rev = newest["program_number"], newest["program_revision"]
    before = client.get(f"/api/stats/tools?program={prog}&revision={rev}", headers=ENG).json()
    assert before["count"] >= 1 and before["cleared"] is None
    assert client.post("/api/stats/clear", json={"program": prog}, headers=OPS).status_code >= 400   # role refused
    assert client.get(f"/api/stats/tools?program={prog}&revision={rev}", headers=ENG).json()["cleared"] is None
    r = client.post("/api/stats/clear", json={"program": prog}, headers=ENG)
    assert r.status_code == 200 and r.json()["cleared"]["by"] == "Jarvis"
    after = client.get(f"/api/stats/tools?program={prog}&revision={rev}", headers=ENG).json()
    assert after["count"] == 0 and after["cleared"]["after_id"] >= newest["id"]


def test_the_station_keeps_the_clear_marker_and_the_sql_window_follows_it(make_station):
    rig = make_station(world(), ptz_program())
    res = rig.station.trigger(user="alice")
    mark = rig.station.clear_stats(res.program_number, "eng")
    assert mark["after_id"] == res.inspection_id and mark["by"] == "eng"
    assert rig.station.stats_cleared(res.program_number)["after_id"] == res.inspection_id
    assert rig.station.count_results({"program": res.program_number}) >= 1
    prog = rig.programs.get(res.program_number, res.program_revision)
    ctx = SimpleNamespace(station=rig.station)
    assert tool_stats(ctx, prog, prog.revision, 50)["count"] == 0
    rig.station.trigger(user="alice")
    assert tool_stats(ctx, prog, prog.revision, 50)["count"] == 1


def test_bare_studio_opens_the_program_on_the_station(client):
    r = client.get("/studio", headers=ENG, follow_redirects=False)
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc == "/programs" or (loc.startswith("/programs/") and "/studio?rev=" in loc)
    assert client.get("/studio", headers=ENG).status_code == 200

