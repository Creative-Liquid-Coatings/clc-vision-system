"""OPSFIX (QA4-B m4): Copy to No.___ (a new DRAFT rev 1, never with the approval) and Retire / Bring back
(hidden from the keypad, trial and activate lists, kept on disk with results, never the active program)."""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.test_runtime_fakes import Rig, make_program

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def rig(tmp_path):
    r = Rig(tmp_path, mode="test")                        # No.007 rev 1 is approved and active
    yield r
    r.close()


def _events(rig, name):
    return [e for e in rig.audit.recent(500) if e["event"] == name]


# ------------------------------------------------------------------ copy
def test_copy_makes_a_draft_rev1_without_the_approval(rig):
    src = rig.programs.get(7)
    assert src.state == "active" and src.approved_by
    copy = rig.programs.copy_to(7, src.revision, 70, "eng2", "Fascia 7 LH")
    assert (copy.number, copy.revision, copy.state) == (70, 1, "draft")
    assert copy.approved_by is None and copy.approved_at is None and copy.author == "eng2"
    assert copy.name == "Fascia 7 LH"
    assert copy.notes.startswith(f'Copied from No.007 rev {src.revision} ("Fascia 7") by eng2 on ')
    assert [t.name for t in copy.tools] == [t.name for t in src.tools]
    stored = rig.programs.get(70)
    assert stored.state == "draft" and rig.programs.integrity(70, 1)["ok"]
    assert rig.programs.get(7).state == "active"           # the source is untouched
    ev = _events(rig, "program.copy")[0]
    assert ev["user"] == "eng2" and ev["details"]["from_number"] == 7 and ev["details"]["number"] == 70


def test_copy_default_name_and_refusals(rig):
    copy = rig.programs.copy_to(7, 1, 71, "eng")
    assert copy.name == "Fascia 7 (copy)"
    with pytest.raises(ServiceError) as e:
        rig.programs.copy_to(7, 1, 71, "eng")
    assert e.value.code == "number-taken" and "No.071 is already used" in e.value.message
    with pytest.raises(ServiceError) as e:
        rig.programs.copy_to(7, 1, 0, "eng")
    assert e.value.code == "invalid-number"
    with pytest.raises(ServiceError):
        rig.programs.copy_to(7, 99, 72, "eng")             # no such revision


def test_a_copy_must_be_approved_again_before_it_can_be_activated(rig):
    rig.programs.copy_to(7, 1, 73, "eng")
    with pytest.raises(ServiceError):
        rig.programs.activate(73, 1, "eng")


# ------------------------------------------------------------------ retire / bring back
def test_retire_refuses_the_active_program_and_a_trial(rig):
    with pytest.raises(ServiceError) as e:
        rig.programs.retire(7, "eng")
    assert e.value.code == "program-in-use" and "active program" in e.value.message
    d = rig.programs.save_draft(make_program(8), "eng")
    rig.station.set_trial(8, d.revision, "eng")
    with pytest.raises(ServiceError) as e:
        rig.programs.retire(8, "eng")
    assert "on trial" in e.value.message


def test_retire_and_bring_back(rig):
    d = rig.programs.save_draft(make_program(8), "eng")
    rig.programs.verify(8, d.revision, "eng")
    before = rig.programs.get(8).state
    done = rig.programs.retire(8, "eng", "line ended")
    assert done.state == "retired" and rig.programs.is_retired(8)
    assert rig.programs.get(8).state == "retired"
    assert 8 in rig.programs.retired() and rig.programs.retired()[8]["by"] == "eng"
    with pytest.raises(ServiceError) as e:                     # never activated, never on trial
        rig.programs.activate(8, d.revision, "eng")
    assert e.value.code == "program-retired" and "Bring it back" in e.value.action
    with pytest.raises(ServiceError) as e:
        rig.station.set_trial(8, d.revision, "eng")
    assert e.value.code == "program-retired"
    with pytest.raises(ServiceError) as e:
        rig.programs.retire(8, "eng")
    assert e.value.code == "already-retired"
    ev = _events(rig, "program.retire")[0]
    assert ev["user"] == "eng" and ev["details"]["why"] == "line ended"

    back = rig.programs.bring_back(8, "eng")
    assert back.state == before and not rig.programs.is_retired(8)
    assert 8 not in rig.programs.retired()
    assert _events(rig, "program.bring_back")[0]["user"] == "eng"
    rig.station.set_trial(8, d.revision, "eng")                # usable again


def test_bring_back_returns_an_active_revision_as_approved(rig, tmp_path):
    # No.007 stops being the station's active program when No.009 is activated
    rig.activate(make_program(9))
    assert rig.programs.get(7).state in ("active", "approved")
    rig.programs.retire(7, "eng")
    back = rig.programs.bring_back(7, "eng")
    assert back.state == "approved" and rig.programs.integrity(7, back.revision)["ok"]


# ------------------------------------------------------------------ routes + page
@pytest.fixture()
def client(rig, tmp_path):
    ctx = build_fake_context(data_dir=tmp_path / "web")
    c = TestClient(create_app(dataclasses.replace(ctx, station=rig.station, programs=rig.programs), version="t"))
    return c


def _as(client, role, name="Casey"):
    client.cookies.set("clcv_user", f"{name}|{role}")


def test_routes_copy_retire_bring_back_need_an_engineer(client, rig):
    _as(client, "technician", "Tech")
    r = client.post("/api/programs/7/1/copy", json={"to": 74})
    assert r.status_code == 403
    _as(client, "engineer")
    r = client.post("/api/programs/7/1/copy", json={"to": 74, "name": "Copy A"})
    assert r.status_code == 200, r.text
    assert r.json()["number"] == 74 and r.json()["state"] == "draft" and "No.074 rev 1" in r.json()["message"]
    assert client.post("/api/programs/7/1/copy", json={"to": 74}).status_code in (400, 409)
    assert client.post("/api/programs/7/1/copy", json={"to": 1000}).status_code == 422

    assert client.post("/api/programs/7/retire").status_code in (400, 409)     # the active program
    r = client.post("/api/programs/74/retire", json={"why": "test"})
    assert r.status_code == 200 and r.json()["state"] == "retired"
    listed = [p["number"] for p in client.get("/api/programs").json()["items"]]
    assert 74 not in listed and client.get("/api/programs").json()["retired_hidden"] == 1
    every = {p["number"]: p for p in client.get("/api/programs?include_retired=1").json()["items"]}
    assert every[74]["state"] == "retired"
    assert client.post("/api/programs/74/1/activate").status_code in (400, 409)
    r = client.post("/api/programs/74/bring-back")
    assert r.status_code == 200 and r.json()["state"] == "draft"
    assert 74 in [p["number"] for p in client.get("/api/programs").json()["items"]]


def test_programs_page_offers_copy_retire_and_bring_back():
    js = (ROOT / "clcvision" / "web" / "static" / "js" / "page-programs.js").read_text(encoding="utf-8")
    for s in ('"Copy to No.___"', '"Retire"', '"Bring back"', "/copy", "/retire", "/bring-back",
              "include_retired=1", 'confirmBox("Copy program"', 'confirmBox("Retire program"',
              'confirmBox("Bring back program"'):
        assert s in js, s


def test_release_evidence_route_and_review_precondition(client, rig):
    p = rig.programs.save_draft(make_program(83), "Eng")
    rig.programs.verify(83, p.revision, "Eng")
    url = "/api/programs/83/1"
    _as(client, "operator", "Op")
    assert client.get(url + "/release").status_code == 403
    _as(client, "technician", "Tech")
    review = client.get(url + "/release").json()
    assert review["approval_ready"] and not review["can_approve"]
    _as(client, "quality", "QA")
    review = client.get(url + "/release").json()
    assert review["can_approve"] and len(review["report"]["images"]) >= 2
    assert client.post(url + "/approve", json={"expected_review": "0" * 64}).status_code >= 400
    response = client.post(url + "/approve", json={"expected_review": review["review_token"]})
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "approved"
    assert rig.programs.active(83) is None
