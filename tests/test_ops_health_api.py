"""Health page and operations API: the short /api/health without sign-in, details and pages by role, backups and
restore for engineers only, the watchdog's state, cameras with lost/back numbers, and the logs."""
from __future__ import annotations

import json
import logging
import os
import re

import pytest
from fastapi.testclient import TestClient

from clcvision.ops import forget, get_ops
from clcvision.ops import health as health_mod
from clcvision.ops import logs as ops_logs


@pytest.fixture()
def app(tmp_path):
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    a = create_app(build_fake_context(data_dir=tmp_path), version="9.1.2")
    yield a
    forget(a.state.ctx)


def client(app, role: str | None) -> TestClient:
    c = TestClient(app)
    if role:
        c.cookies.set("clcv_user", f"Pat|{role}")
    return c


def test_short_health_needs_no_sign_in_and_says_little(app):
    r = client(app, None).get("/api/health")
    assert r.status_code == 200
    h = r.json()
    assert h["ok"] is True and h["status"] == "ok" and h["version"] == "9.1.2" and h["route_errors"] == []
    assert h["level"] in ("green", "yellow", "red") and "uptime_s" in h and "restarts" in h and "station_id" in h
    assert "cameras" not in h and "errors_log" not in h and "process" not in h
    w = client(app, None).get("/api/health?from=watchdog").json()                # the watchdog's cheap probe
    assert w["ok"] and "level" not in w


@pytest.mark.parametrize(("role", "allowed"), [(None, False), ("operator", False), ("technician", True),
                                               ("engineer", True), ("quality", True), ("admin", True)])
def test_details_for_technicians_and_above(app, role, allowed):
    r = client(app, role).get("/api/health?detail=1")
    assert (r.status_code == 200) is allowed
    if allowed:
        h = r.json()
        for key in ("uptime_s", "version", "commit", "supervisor", "process", "disk", "retention", "pictures",
                    "database", "cameras", "plc", "errors_log", "jobs", "backup", "station", "level", "problems"):
            assert key in h, key
        assert h["process"]["pid"] == os.getpid() and h["process"]["threads"] >= 1


def test_health_page_and_menu_by_role(app):
    page = client(app, "technician").get("/health")
    assert page.status_code == 200 and "page-health.js" in page.text and "health.css" in page.text
    nav = re.findall(r'href="(/[a-z-]*)"', page.text)
    assert "/health" in nav and nav.index("/health") == nav.index("/diagnostics") + 1
    op = client(app, "operator").get("/health").text
    assert 'href="/health"' not in op and "/static/js/page-health.js" not in op or "data-locked" in op
    assert "ops-banner.js" in client(app, "operator").get("/run").text            # the disk banner is on every page


def test_backups_and_settings_need_an_engineer(app):
    tech = client(app, "technician")
    assert tech.get("/api/ops/settings").status_code == 200
    assert tech.post("/api/ops/settings", json={"changes": {"keep_ok_days": 10}}).status_code == 409
    assert tech.get("/api/ops/backups").status_code == 409
    assert tech.post("/api/ops/backups", json={}).status_code == 409
    assert tech.post("/api/ops/retention/run").status_code == 409
    eng = client(app, "engineer")
    s = eng.get("/api/ops/settings").json()
    assert s["can_edit"] and s["settings"]["keep_ng_days"] == 180 and s["labels"]["keep_ok_days"]
    bad = eng.post("/api/ops/settings", json={"changes": {"keep_ok_days": 400, "keep_ng_days": 100}})
    assert bad.status_code == 409 and "at least as long" in bad.json()["message"]
    assert eng.post("/api/ops/settings", json={"changes": {"keep_ok_days": 20}}).json()["settings"]["keep_ok_days"] == 20
    run = eng.post("/api/ops/retention/run").json()
    assert run["trigger"] == "manual" and run["removed_results"] == 0


def test_backup_download_preview_and_restore_through_the_api(app):
    eng = client(app, "engineer")
    made = eng.post("/api/ops/backups", json={}).json()
    name = made["name"]
    listing = eng.get("/api/ops/backups").json()
    assert listing["backups"][0]["name"] == name and "programs" in listing["parts"]
    dl = eng.get(f"/api/ops/backups/{name}/download")
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    assert eng.get("/api/ops/backups/..%5Cclcvision.db/download").status_code in (404, 409)
    assert eng.get("/api/ops/backups/nope.zip/preview").status_code in (404, 409)
    pv = eng.get(f"/api/ops/backups/{name}/preview").json()
    assert pv["ok"] and "programs" in pv["available"]
    no = eng.post(f"/api/ops/backups/{name}/restore", json={"confirm": "yes"})
    assert no.status_code == 409 and "RESTORE" in no.json()["message"]
    out = eng.post(f"/api/ops/backups/{name}/restore", json={"confirm": "RESTORE", "parts": ["settings"]}).json()
    assert out["restarting"] is False and "Restart the station" in out["message"] and out["categories"] == ["settings"]
    assert eng.get("/api/ops/backups").json()["pending_restore"]["backup"] == name
    assert eng.post("/api/ops/restore/cancel").json()["cancelled"] is True
    up = eng.post("/api/ops/backups/upload", files={"file": ("my backup.zip", dl.content, "application/zip")}).json()
    assert up["ok"] and up["name"].startswith("uploaded-")
    junk = eng.post("/api/ops/backups/upload", files={"file": ("x.txt", b"no", "text/plain")})
    assert junk.status_code == 409


def test_pin_and_removed_note(app):
    from clcvision.ops import janitor
    tech = client(app, "technician")
    assert tech.post("/api/ops/retention/pin", json={"inspection_id": 41}).json()["pinned"] is True
    assert 41 in janitor.load_pins(get_ops(app.state.ctx).data_dir)
    assert client(app, "operator").post("/api/ops/retention/pin", json={"inspection_id": 41}).status_code == 409
    assert tech.get("/api/ops/retention/removed/41").status_code in (404, 409)


def test_supervisor_state_is_shown(app, tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "supervisor.json").write_text(json.dumps({"pid": os.getpid(), "restarts": 2, "requested_restarts": 1,
                                                      "recent_restarts": [{"at": "x", "at_epoch": 4e9, "reason": "server exited (code 1)",
                                                                           "requested": False}]}), encoding="utf-8")
    h = client(app, "technician").get("/api/health?detail=1").json()
    assert h["supervisor"]["running"] is True and h["supervisor"]["restarts"] == 2
    assert any(p["area"] == "Restarts" for p in h["problems"])
    short = client(app, None).get("/api/health").json()
    assert short["restarts"] == 2 and short["supervised"] is True


def test_cameras_section_shows_lost_and_back_numbers(app):
    from clcvision.fleet import reconnect
    ctx = app.state.ctx
    bindings = ctx.fleet.bindings()
    if not bindings:
        pytest.skip("the fake context has no bound camera")
    b = bindings[0]
    e = reconnect.tracker(ctx.fleet).entry(b.serial, b.key)
    e.update(state="lost", lost_since=1.0, reason="cable", losses=3, down_total_s=12.5)
    cams = health_mod.cameras_view(ctx)
    cam = next(c for c in cams if c["serial"] == b.serial)
    assert cam["state"] == "lost" and cam["losses"] == 3 and cam["down_total_s"] == 12.5 and cam["error"] == "cable"


def test_logs_rotate_and_keep_the_last_errors(tmp_path):
    lg = logging.getLogger("clcvision.test_ops")
    path = tmp_path / "logs" / ops_logs.LOG_NAME
    path.parent.mkdir(parents=True)
    path.write_text("2026-11-25 10:00:00,123 ERROR clcvision.x: boom one\n"
                    "2026-11-25 10:00:01,000 INFO clcvision.x: fine\n"
                    "2026-11-25 10:00:02,000 WARNING clcvision.y: careful\n", encoding="utf-8")
    if ops_logs._ring is None:
        got = ops_logs.recent_errors(tmp_path, 5)
        assert [g["message"] for g in got] == ["careful", "boom one"]
    ring = ops_logs.RingHandler(size=3)
    lg.addHandler(ring)
    try:
        for i in range(5):
            lg.error("err %d", i)
        lg.info("not kept")
    finally:
        lg.removeHandler(ring)
    assert [r["message"] for r in ring.recent(10)] == ["err 4", "err 3", "err 2"]
    assert ops_logs.crash_dumps(tmp_path)["dumps"] == 0


def test_client_disconnect_noise_is_not_an_alarm():
    noise = {"level": "ERROR", "logger": "asyncio", "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)"}
    real = {"level": "ERROR", "logger": "clcvision.web", "message": "internal error on /api/run"}
    assert health_mod._noise(noise) and not health_mod._noise(real)
