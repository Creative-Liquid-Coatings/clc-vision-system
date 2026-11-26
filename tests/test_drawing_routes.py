"""Drawings routes and roles (2026-11-25, lane DRAW): store, compare job, measured drawing, page and menu."""
from __future__ import annotations

import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.inspect import get_captures
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.fixtures.drawings import synth

TECH = {"Cookie": "clcv_user=Tina%7Ctechnician"}
ENG = {"Cookie": "clcv_user=Eve%7Cengineer"}
OPS = {"Cookie": "clcv_user=Op%7Coperator"}


@pytest.fixture()
def app_ctx(tmp_path):
    ctx = build_fake_context(data_dir=tmp_path)
    return TestClient(create_app(ctx, version="test")), ctx


def wait_job(client, job_id, timeout=60.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["state"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def upload(client, name, data, headers=ENG, **form):
    return client.post("/api/drawings", files=[("file", (name, data, "application/octet-stream"))], data=form,
                       headers=headers)


def part_picture(ctx, px_per_mm=None, drop_hole=None, angle=15.0):
    m = synth.transform(4.0, angle, False, 0, 0)
    m[:, 2] = np.array([400.0, 300.0]) - m[:, :2] @ np.array([60.0, 40.0])
    img = synth.render(synth.plate(), m, size=(800, 600), drop_hole=drop_hole)
    return get_captures(ctx).create(img, kind="upload", user="t", title="plate", px_per_mm=px_per_mm)["id"]


def test_upload_list_preview_delete_and_roles(app_ctx):
    client, ctx = app_ctx
    data = synth.dxf(synth.plate())
    assert upload(client, "plate.dxf", data, headers=TECH).status_code in (403, 409)
    assert upload(client, "plate.dxf", data, headers=OPS).status_code in (403, 409)
    r = upload(client, "plate.dxf", data, title="Plate A")
    assert r.status_code == 200, r.text
    meta = r.json()
    assert meta["format"] == "dxf" and meta["title"] == "Plate A" and meta["summary"]["holes"] == 2
    items = client.get("/api/drawings").json()["items"]
    assert [x["id"] for x in items] == [meta["id"]]
    d = client.get(f"/api/drawings/{meta['id']}").json()
    assert d["meta"]["id"] == meta["id"] and d["model"]["outline"] == "L001"
    pv = client.get(f"/api/drawings/{meta['id']}/preview.svg")
    assert pv.status_code == 200 and pv.headers["content-type"].startswith("image/svg+xml") and b"dw-outline" in pv.content
    assert client.get(f"/api/drawings/{meta['id']}/file").content == data
    assert client.get("/api/drawings/d20990101-000000-000000").status_code == 404
    assert client.get("/api/drawings/../x").status_code == 404
    assert client.delete(f"/api/drawings/{meta['id']}", headers=TECH).status_code in (403, 409)
    assert client.delete(f"/api/drawings/{meta['id']}", headers=ENG).json() == {"deleted": meta["id"]}
    assert client.get("/api/drawings").json()["items"] == []
    events = [e["event"] for e in ctx.audit.recent(20)] if hasattr(ctx.audit, "recent") else None
    if events is not None:
        assert "drawing.upload" in events and "drawing.delete" in events


def test_refused_files_say_what_to_do(app_ctx):
    client, _ctx = app_ctx
    r = upload(client, "drawing.pdf", b"%PDF-1.4 xxx")
    assert r.status_code == 422 and "PDF" in r.json()["message"] and "DXF" in r.json()["action"]
    r = upload(client, "x.dxf", b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n")
    assert r.status_code == 422 and r.json()["action"]
    assert client.get("/api/drawings").json()["items"] == []


def test_compare_job_writes_artifacts(app_ctx):
    client, ctx = app_ctx
    did = upload(client, "plate.svg", synth.svg(synth.plate())).json()["id"]
    cid = part_picture(ctx, px_per_mm=4.0, drop_hole=0)
    body = {"capture_id": cid, "drawing_id": did, "tolerance_mm": 0.5}
    assert client.post("/api/inspect/compare", json=body, headers=OPS).status_code in (403, 409)
    r = client.post("/api/inspect/compare", json=body, headers=TECH)
    assert r.status_code == 200, r.text
    j = wait_job(client, r.json()["job_id"])
    assert j["state"] == "done", j
    res = j["result"]
    assert res["verdict"] == "NG" and res["summary"]["missing"] == 1 and "drawing-compare.json" in res["artifacts"]
    meta = client.get(f"/api/inspect/captures/{cid}").json()
    assert "drawing-compare.json" in meta["artifacts"] and "drawing-overlay.png" in meta["artifacts"]
    rep = client.get(f"/api/inspect/captures/{cid}/artifact/drawing-compare.json").json()
    assert rep["drawing"] == did and rep["scale"]["source"] == "capture" and rep["scale"]["px_per_mm"] == 4.0
    assert client.get(f"/api/inspect/captures/{cid}/artifact/drawing-overlay.png").content[:4] == b"\x89PNG"
    bad = client.post("/api/inspect/compare", json={**body, "drawing_id": "d20990101-000000-000000"}, headers=TECH)
    assert bad.status_code == 404
    poly = client.post("/api/inspect/compare", json={**body, "polygon": [[1, 2]]}, headers=TECH)
    assert poly.status_code == 422


def test_compare_job_failure_has_an_action(app_ctx):
    client, ctx = app_ctx
    did = upload(client, "plate.dxf", synth.dxf(synth.plate())).json()["id"]
    cid = get_captures(ctx).create(np.full((300, 400, 3), 128, np.uint8), kind="upload")["id"]
    j = wait_job(client, client.post("/api/inspect/compare", json={"capture_id": cid, "drawing_id": did},
                                     headers=TECH).json()["job_id"])
    assert j["state"] == "failed" and j["error"]["message"] and j["error"]["action"]


def test_measured_drawing_exports(app_ctx):
    client, ctx = app_ctx
    cid = part_picture(ctx, px_per_mm=4.0, angle=0.0)
    dxf = client.get(f"/api/inspect/captures/{cid}/measured.dxf")
    assert dxf.status_code == 200 and b"AC1009" in dxf.content and "attachment" in dxf.headers["content-disposition"]
    svg = client.get(f"/api/inspect/captures/{cid}/measured.svg")
    assert svg.status_code == 200 and b"<svg" in svg.content
    m = client.get(f"/api/inspect/captures/{cid}/measured.json").json()
    assert m["units"] == "mm" and m["overall"]["width"] == pytest.approx(120.0, abs=0.5) and len(m["holes"]) == 2
    assert "measured-drawing.json" in client.get(f"/api/inspect/captures/{cid}").json()["artifacts"]
    area = "100,60;700,60;700,540;100,540"
    ma = client.get(f"/api/inspect/captures/{cid}/measured.json", params={"area": area}).json()
    assert ma["region"] == [[100, 60], [700, 60], [700, 540], [100, 540]] and len(ma["holes"]) == 2
    assert client.get(f"/api/inspect/captures/{cid}/measured.dxf", params={"area": "1,2;3"}).status_code == 422
    # a part map, when present, is the source (and a newer part map refreshes the cached drawing)
    cap = get_captures(ctx)
    pm = {"version": 1, "outline": [[100, 100], [500, 100], [500, 400], [100, 400]], "features": [], "px_per_mm": 4.0}
    time.sleep(0.05)
    cap.save_json(cid, "partmap", pm)
    m2 = client.get(f"/api/inspect/captures/{cid}/measured.json").json()
    assert m2["source"] == "part map" and m2["overall"]["width"] == pytest.approx(100.0, abs=0.01)
    assert client.get("/api/inspect/captures/c20990101-000000-000000/measured.dxf").status_code == 404


def test_cad_library_import_and_step_refusal(app_ctx, tmp_path, monkeypatch):
    from tests.test_drawing_cad import SITES, archive
    client, _ctx = app_ctx
    lib = tmp_path / "cadlib"
    lib.mkdir()
    raw, meta = archive("BRK-1", "LH", False)
    (lib / "BRK-1.npz").write_bytes(raw)
    (lib / "BRK-1.json").write_bytes(meta)
    (lib / "cad_feature_sites.json").write_bytes(SITES)
    monkeypatch.setenv("CLCV_CAD_DIR", str(lib))
    assert client.get("/api/drawings/cad-library").json()["part_numbers"] == ["BRK-1"]
    assert client.post("/api/drawings/import-cad", json={"part_number": "BRK-1"}, headers=TECH).status_code in (403, 409)
    r = client.post("/api/drawings/import-cad", json={"part_number": "BRK-1"}, headers=ENG)
    assert r.status_code == 200 and r.json()["format"] == "cad3d" and r.json()["hand"] == "LH"
    assert client.post("/api/drawings/import-cad", json={"part_number": "NOPE"}, headers=ENG).status_code == 422
    multi = client.post("/api/drawings", headers=ENG, files=[("file", ("BRK-1.npz", raw, "application/octet-stream")),
                                                             ("file", ("BRK-1.json", meta, "application/json"))])
    assert multi.status_code == 200 and multi.json()["part_number"] == "BRK-1"
    step = upload(client, "part.step", b"ISO-10303-21;\nHEADER;\nENDSEC;")
    assert step.status_code == 200 and step.json()["format"] == "step"
    r = client.post("/api/inspect/compare", json={"capture_id": "c20990101-000000-000000", "drawing_id": step.json()["id"]},
                    headers=TECH)
    assert r.status_code == 404                           # the capture is checked first
    cid = get_captures(_ctx).create(np.full((60, 80, 3), 9, np.uint8))["id"]
    r = client.post("/api/inspect/compare", json={"capture_id": cid, "drawing_id": step.json()["id"]}, headers=TECH)
    assert r.status_code == 422 and ".npz" in r.json()["action"]


def test_page_and_menu(app_ctx):
    client, _ctx = app_ctx
    page = client.get("/drawings", headers=ENG)
    assert page.status_code == 200 and "page-drawings.js" in page.text and "drawings.css" in page.text
    assert 'href="/drawings"' in page.text
    tech = client.get("/run", headers=TECH).text
    assert 'href="/drawings"' in tech                      # TIDYA (QA2 #20): technicians may compare, so they see the menu entry
    assert 'href="/drawings"' in client.get("/run", headers={"Cookie": "clcv_user=Al%7Cadmin"}).text
    js = (client.get("/static/js/page-drawings.js")).text
    assert "`" not in js and "/api/inspect/compare" in js
