"""Inspect workspace routes (lane MAP): analyse -> part map artifacts, identify, program plan, make a draft program;
roles and audit. Fake station context, synthetic pictures."""
from __future__ import annotations

import cv2
import pytest
from fastapi.testclient import TestClient

from clcvision.inspect import get_captures, get_jobs
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.fixtures.inspect import synth

TECH = {"Cookie": "clcv_user=Tina%7Ctechnician"}
ENG = {"Cookie": "clcv_user=Eve%7Cengineer"}
OPS = {"Cookie": "clcv_user=Op%7Coperator"}


@pytest.fixture(scope="module")
def app_ctx(tmp_path_factory):
    ctx = build_fake_context(data_dir=tmp_path_factory.mktemp("map"))
    return TestClient(create_app(ctx, version="test")), ctx


def _upload(client, img, title="part.png"):
    ok, buf = cv2.imencode(".png", img)
    r = client.post("/api/inspect/captures/upload", headers=TECH, files={"file": (title, buf.tobytes(), "image/png")},
                    data={"title": title})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _wait(ctx, job_id):
    job = get_jobs(ctx).wait(job_id, 60)
    assert job is not None and job.state == "done", job.view() if job else None
    return job.view()["result"]


@pytest.fixture(scope="module")
def analysed(app_ctx):
    client, ctx = app_ctx
    cid = _upload(client, synth.make_part(0))
    r = client.post("/api/inspect/analyze", headers=TECH, json={"capture_id": cid, "polygon": synth.region(),
                                                                 "options": {"sensitivity": 0.5}})
    assert r.status_code == 200, r.text
    res = _wait(ctx, r.json()["job_id"])
    return cid, res


def test_page_and_menu(app_ctx):
    client, _ = app_ctx
    r = client.get("/inspect", headers=TECH)
    assert r.status_code == 200 and "page-inspect.js" in r.text and "inspect.css" in r.text
    assert 'href="/inspect"' in r.text
    r = client.get("/inspect", headers=OPS)
    assert r.status_code == 200 and 'data-locked="run-mode"' in r.text


def test_analyze_writes_partmap_artifacts(app_ctx, analysed):
    client, ctx = app_ctx
    cid, res = analysed
    assert res["capture_id"] == cid and "4 clips" in res["summary"] and res["timings_ms"]["total"] > 0
    pm = client.get(f"/api/inspect/captures/{cid}/partmap", headers=TECH).json()
    assert pm["capture"] == cid and pm["version"] == 1 and len(pm["features"]) == res["features"]
    meta = client.get(f"/api/inspect/captures/{cid}", headers=TECH).json()
    assert {"partmap.json", "partmap-overlay.png"} <= set(meta["artifacts"])
    r = client.get(f"/api/inspect/captures/{cid}/artifact/partmap-overlay.png", headers=TECH)
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"


def test_analyze_refusals(app_ctx):
    client, ctx = app_ctx
    cid = _upload(client, synth.make_part(1))
    assert client.post("/api/inspect/analyze", headers=OPS, json={"capture_id": cid}).status_code in (403, 409)
    assert client.post("/api/inspect/analyze", headers=TECH, json={"capture_id": "c-missing"}).status_code in (400, 404)
    assert client.post("/api/inspect/analyze", headers=TECH,
                       json={"capture_id": cid, "polygon": [[0, 0], [1, 1]]}).status_code == 400
    assert client.get(f"/api/inspect/captures/{cid}/partmap", headers=TECH).status_code == 404
    r = client.post("/api/inspect/identify", headers=TECH, json={"capture_id": cid})
    assert r.status_code == 409 and "Analyse" in r.json()["action"]


def test_identify_plan_and_make_program(app_ctx, analysed):
    client, ctx = app_ctx
    cid, _ = analysed
    rows = client.get(f"/api/inspect/captures/{cid}/program-plan", headers=ENG).json()["rows"]
    assert rows[0]["tool_type"] == "quality.image" and any(r["kind"] == "clip" and r["default"] for r in rows)
    body = {"capture_id": cid, "name": "Inspect bracket", "verify_orientation": False}
    assert client.post("/api/inspect/make-program", headers=TECH, json=body).status_code in (403, 409)
    r = client.post("/api/inspect/make-program", headers=ENG, json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["state"] == "draft" and out["url"] == f"/programs/{out['number']}/studio?rev={out['revision']}"
    assert out["report"]["source_run"]["ok"]
    prog = next(p for p in ctx.programs.list() if p.number == out["number"])
    assert prog.state == "draft" and prog.name == "Inspect bracket"
    assert get_captures(ctx).meta(cid)["extra"]["program"]["number"] == out["number"]
    taken = client.post("/api/inspect/make-program", headers=ENG, json={**body, "number": out["number"]})
    assert taken.status_code == 409
    # identify: the program just made from this picture comes first
    r = client.post("/api/inspect/identify", headers=TECH, json={"capture_id": cid})
    res = _wait(ctx, r.json()["job_id"])
    assert res["candidates"][0]["number"] == out["number"] and not res["unknown"]
    assert client.get(f"/api/inspect/captures/{cid}/partmap", headers=TECH).json()["identify"]["candidates"]
    events = [e for e in ctx.audit.list() if e.get("event") == "inspect.make_program"] if hasattr(ctx.audit, "list") \
        else None
    if events is not None:
        assert events and events[-1]["details"]["number"] == out["number"]


def test_training_rejects_an_underconstrained_view_by_default(app_ctx, analysed):
    client, ctx = app_ctx
    cid, _ = analysed
    before = len(ctx.programs.list())
    r = client.post("/api/inspect/make-program", headers=ENG,
                    json={"capture_id": cid, "name": "Left or right"})
    assert r.status_code == 409 and "mounting holes" in r.json()["message"], r.text
    assert len(ctx.programs.list()) == before


def test_image_training_needs_no_drawing_and_pins_the_label(app_ctx, monkeypatch):
    client, ctx = app_ctx
    monkeypatch.setattr(synth, "HOLES", [*synth.HOLES, (650, 735, 21), (1150, 330, 19)])
    img = synth.make_part(0, fmt="DataMatrix", code="26241A63034581AW000039")
    cid = _upload(client, img)
    job = client.post("/api/inspect/analyze", headers=TECH, json={
        "capture_id": cid, "polygon": synth.region(), "options": {"sensitivity": 0.5}})
    _wait(ctx, job.json()["job_id"])
    res = client.post("/api/inspect/make-program", headers=ENG, json={"capture_id": cid, "name": "Handed panel"})
    assert res.status_code == 200, res.text
    draft = res.json()
    prog = ctx.programs.get(draft["number"], draft["revision"])
    assert "cad" not in prog.resources
    assert draft["report"]["orientation_training"]["status"] == "view_ready"
    assert all(t.type != "locate.cad" for t in prog.tools)
    checks = prog.resources["required_checks"]
    assert any(check["type"] == "code.read" for check in checks.values())
    assert checks["locator"]["fixed_params"]["orientation_required"] is True

    from clcvision.engine import execute
    from clcvision.model.status import ToolStatus
    from clcvision.cad.orientation import ORIENTATION_REASON

    size = img.shape[:2][::-1]
    move = cv2.getRotationMatrix2D(tuple(x / 2 for x in size), 3, 1)
    move[:, 2] += [18, -14]
    shifted = cv2.warpAffine(img, move, size)
    moved = next(t for t in execute(prog, {"main": shifted}).tools if t.tool_id == "locator")
    assert moved.status == ToolStatus.OK and moved.values["orientation_holes"] >= 3
    # Remove only the orientation evidence; the original outline and readable label remain.
    edited = img.copy()
    for site in draft["report"]["orientation_training"]["sites"]:
        x, y = [round(v) for v in site["xy"]]
        radius = round(site["radius"] * 1.5)
        cv2.circle(edited, (x, y), radius, tuple(int(v) for v in img[y, x + radius + 3]), -1)
    rejected = execute(prog, {"main": edited})
    loc = next(t for t in rejected.tools if t.tool_id == "locator")
    assert loc.status == ToolStatus.NG and loc.reason == ORIENTATION_REASON
    assert rejected.first_fail == "locator"
