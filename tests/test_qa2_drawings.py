"""QA2 (2026-11-25): Drawings page fixes found in early integration QA - plain refusals for empty / lone files,
a malformed picture id is "not found" (was an internal error), a whole-picture comparison says how to fix a
wrong fit, and the upload dialog form is styled although it lives outside the page root."""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.inspect import get_captures
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.fixtures.drawings import synth

TECH = {"Cookie": "clcv_user=Tina%7Ctechnician"}
ENG = {"Cookie": "clcv_user=Eve%7Cengineer"}
STATIC = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static"


@pytest.fixture()
def app_ctx(tmp_path):
    ctx = build_fake_context(data_dir=tmp_path)
    return TestClient(create_app(ctx, version="test")), ctx


def upload(client, files, headers=ENG):
    return client.post("/api/drawings", files=[("file", (n, d, "application/octet-stream")) for n, d in files],
                       headers=headers)


def wait_job(client, job_id, timeout=60.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["state"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_empty_file_is_named_not_no_file_received(app_ctx):
    client, _ctx = app_ctx
    r = upload(client, [("empty.svg", b"")])
    assert r.status_code == 422
    body = r.json()
    assert "empty.svg" in body["message"] and "empty" in body["message"] and body["action"]
    assert "No file received" not in body["message"]


def test_lone_cad_json_explains_the_npz(app_ctx):
    client, _ctx = app_ctx
    r = upload(client, [("PT01356769.json", b'{"part_number": "PT01356769"}')])
    assert r.status_code == 422
    body = r.json()
    assert "3D CAD" in body["message"] and ".npz" in body["action"]


def test_garbage_dxf_in_plain_words(app_ctx):
    client, _ctx = app_ctx
    r = upload(client, [("x.dxf", b"this is not a drawing\nat all\n")])
    assert r.status_code == 422
    msg = r.json()["message"]
    assert "not a readable DXF" in msg and "group code" not in msg


def test_malformed_capture_id_is_not_found_not_internal(app_ctx):
    client, _ctx = app_ctx
    did = upload(client, [("plate.dxf", synth.dxf(synth.plate()))]).json()["id"]
    r = client.post("/api/inspect/compare", json={"capture_id": "nope", "drawing_id": did}, headers=TECH)
    assert r.status_code == 404 and r.json()["error"] == "not_found"
    assert client.get("/api/inspect/captures/nope/measured.json").status_code == 404


def test_whole_picture_compare_says_how_to_fix_a_wrong_fit(app_ctx):
    client, ctx = app_ctx
    did = upload(client, [("plate.svg", synth.svg(synth.plate()))]).json()["id"]
    m = synth.transform(4.0, 10.0, False, 0, 0)
    m[:, 2] = np.array([400.0, 300.0]) - m[:, :2] @ np.array([60.0, 40.0])
    cid = get_captures(ctx).create(synth.render(synth.plate(), m, size=(800, 600)), kind="upload", px_per_mm=4.0)["id"]
    j = wait_job(client, client.post("/api/inspect/compare", json={"capture_id": cid, "drawing_id": did},
                                     headers=TECH).json()["job_id"])
    assert j["state"] == "done", j
    rep = client.get(f"/api/inspect/captures/{cid}/artifact/drawing-compare.json").json()
    assert any("Draw area" in w for w in rep["warnings"])
    # with a drawn area the hint is not needed
    poly = [[50, 30], [750, 30], [750, 570], [50, 570]]
    j = wait_job(client, client.post("/api/inspect/compare", json={"capture_id": cid, "drawing_id": did,
                                                                   "polygon": poly}, headers=TECH).json()["job_id"])
    rep = client.get(f"/api/inspect/captures/{cid}/artifact/drawing-compare.json").json()
    assert j["state"] == "done" and not any("Draw area" in w for w in rep["warnings"])


def test_upload_dialog_form_is_styled_outside_the_page_root():
    css = (STATIC / "css" / "drawings.css").read_text(encoding="utf-8")
    # the dialog is appended to <body>: a rule scoped to .page-drawings would never match it
    assert "\n.dw-form {" in css and ".page-drawings .dw-form" not in css
