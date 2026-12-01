"""Lane FIX2: web-side QA3 items - Studio's source picture is copied in the open (QA3-B #9), one GET /api/health
(lane OPS request), the wizard's main button stays in view (QA3-A #5), the camera chip shows a lost camera."""
from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import cv2
import pytest
from fastapi.testclient import TestClient

from clcvision.inspect import get_jobs
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from clcvision.web.routes.studio import SOURCE_COLLECTION, _load_program
from tests.fixtures.inspect import synth

TECH = {"Cookie": "clcv_user=Tina%7Ctechnician"}
ENG = {"Cookie": "clcv_user=Eve%7Cengineer"}
QUAL = {"Cookie": "clcv_user=Quinn%7Cquality"}
STATIC = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static"


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    ctx = build_fake_context(data_dir=tmp_path_factory.mktemp("fix2web"))
    client = TestClient(create_app(ctx, version="test"))
    ok, buf = cv2.imencode(".png", synth.make_part(0))
    cid = client.post("/api/inspect/captures/upload", headers=TECH, files={"file": ("p.png", buf.tobytes(), "image/png")},
                      data={"title": "p.png"}).json()["id"]
    r = client.post("/api/inspect/analyze", headers=TECH, json={"capture_id": cid, "polygon": synth.region(),
                                                                "options": {"sensitivity": 0.5}})
    assert get_jobs(ctx).wait(r.json()["job_id"], 60).state == "done"
    out = client.post("/api/inspect/make-program", headers=ENG, json={"capture_id": cid, "name": "Bracket", "verify_orientation": False}).json()
    return client, ctx, cid, out


def _events(ctx, name):
    return [e for e in ctx.audit.recent(500) if e["event"] == name]


# ------------------------------------------------------------------ 4. Studio's source picture
def test_make_program_copies_the_source_picture_in_the_open(made):
    client, ctx, cid, out = made
    assert out["source_image_id"]
    meta = ctx.library.get(out["source_image_id"])
    assert cid in (meta.get("filename") or out["source_image_id"])
    copied = _events(ctx, "studio.source_copied")
    assert len(copied) == 1 and copied[0]["details"]["capture"] == cid and copied[0]["user"] == "Eve"
    assert "Copy of Inspect picture" in copied[0]["details"]["note"]


def test_reading_a_program_never_copies(made):
    client, ctx, cid, out = made
    prog = copy.deepcopy(_load_program(ctx, out["number"], None))
    ok, buf = cv2.imencode(".png", synth.make_part(2))
    cid2 = client.post("/api/inspect/captures/upload", headers=TECH, files={"file": ("q.png", buf.tobytes(),
                                                                                    "image/png")},
                       data={"title": "q.png"}).json()["id"]
    prog.number, prog.revision, prog.notes = out["number"] + 70, 1, ""
    prog.resources = {**(prog.resources or {}), "source_capture": cid2}
    saved = ctx.programs.save_draft(prog, "Eve")
    n_lib, n_audit = len(ctx.library.list(SOURCE_COLLECTION)), len(_events(ctx, "studio.source_copied"))
    for who in (QUAL, TECH, ENG):
        data = client.get(f"/api/studio/programs/{saved.number}", headers=who).json()
        assert data["source_capture_id"] == cid2 and data["source_image_id"] is None
    assert len(ctx.library.list(SOURCE_COLLECTION)) == n_lib and len(_events(ctx, "studio.source_copied")) == n_audit
    # the explicit copy: refused for a technician (Studio's EDIT_ROLES are engineer and quality), audited, only once
    assert client.post(f"/api/studio/programs/{saved.number}/source-image", headers=TECH).status_code >= 400
    first = client.post(f"/api/studio/programs/{saved.number}/source-image", headers=ENG).json()
    again = client.post(f"/api/studio/programs/{saved.number}/source-image", headers=ENG).json()
    assert first["copied"] is True and again["copied"] is False and again["source_image_id"] == first["source_image_id"]
    assert len(_events(ctx, "studio.source_copied")) == n_audit + 1
    assert client.get(f"/api/studio/programs/{saved.number}", headers=QUAL).json()["source_image_id"] == \
        first["source_image_id"]


def test_studio_asks_for_the_copy_only_when_it_may_edit():
    js = (STATIC / "studio" / "studio.js").read_text(encoding="utf-8")
    assert "data.source_capture_id && canEdit()" in js and '"/source-image"' in js


# ------------------------------------------------------------------ 10. one GET /api/health
def test_one_health_handler_and_route_errors_still_reported(tmp_path):
    ctx = build_fake_context(data_dir=tmp_path)
    app = create_app(ctx, version="test")
    assert ("GET", "/api/health") in app.state.route_paths              # answered by routes/health.py (lane OPS)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        app.openapi()                                              # no "Duplicate Operation ID" warning
    app.state.route_errors = [{"module": "x", "error": "boom"}]
    body = TestClient(app).get("/api/health?from=watchdog").json()
    assert body["ok"] is False and body["route_errors"] == [{"module": "x", "error": "boom"}]


def test_shell_health_is_the_fallback_when_the_health_module_failed(tmp_path, monkeypatch):
    import importlib

    import clcvision.web.app as appmod

    def broken(name):
        if name.endswith("routes.health"):
            raise ImportError("simulated: the health module does not import")
        return importlib.import_module(name)

    monkeypatch.setattr(appmod, "importlib", SimpleNamespace(import_module=broken))
    app = appmod.create_app(build_fake_context(data_dir=tmp_path), version="test")
    body = TestClient(app).get("/api/health").json()
    assert body["status"] == "degraded" and [e["module"] for e in body["route_errors"]] == ["health"]


# ------------------------------------------------------------------ 9. the wizard's main button stays in view
def test_wizard_action_row_is_sticky_and_the_camera_list_scrolls():
    css = (STATIC / "css" / "auto-program.css").read_text(encoding="utf-8")
    assert ".ap-panel > .ap-card:last-child:has(> .ap-row:only-child .btn.primary) { position: sticky; bottom: 0;" in css
    assert ".ap-cams { max-height:" in css and "@media (max-height: 820px)" in css


# ------------------------------------------------------------------ 6 / QA3-B #12: the camera chip
def test_device_rows_show_a_lost_camera_and_the_simulator_as_a_test_camera(monkeypatch):
    from clcvision.fleet import reconnect
    from clcvision.web.routes import cameras
    rows = [{"identity": {"serial": "A", "driver_id": "uvc"}, "binding": {"station": "s1", "role": "main"},
             "open": True, "reachable": True},
            {"identity": {"serial": "PTZSIM-01", "driver_id": "ptzsim"}, "reachable": True}]
    monkeypatch.setattr(cameras, "_camera_rows", lambda ctx: rows)
    monkeypatch.setattr(cameras, "station_id", lambda ctx: "s1")
    monkeypatch.setattr(reconnect, "lost_reason", lambda fleet, serial: ("lost", "x") if serial == "A" else None)
    out = {r["serial"]: r for r in cameras._device_rows(SimpleNamespace(fleet=object()))}
    assert out["A"]["status"] == "lost" and "lost - reconnecting" in out["A"]["status_text"]
    assert out["PTZSIM-01"]["kind"] == "test"
    js = (STATIC / "js" / "device-picker.js").read_text(encoding="utf-8")
    assert ".dev-chip.lost" in js and ".dev-dot.lost" in js
