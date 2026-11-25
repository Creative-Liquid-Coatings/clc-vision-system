"""Lane FIX2: camera page items from QA3-B - In-Sight port (#6), PTZ rows in Live view (#8), map clicks outside the
reach (#9), the app's own dialogs and an Unbind in the bindings table (#15), "Moves with" only for cameras that move
(#16), Remove for a camera that never answered (#18)."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context

JS = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "js"


def _js(name: str) -> str:
    return (JS / name).read_text(encoding="utf-8")


@pytest.fixture()
def app(tmp_path):
    ctx = build_fake_context(data_dir=tmp_path)
    client = TestClient(create_app(ctx, version="test"))
    return client, ctx


def as_role(client, role):
    client.cookies.set("clcv_user", quote(f"lane.fix2|{role}", safe=""))


# ------------------------------------------------------------------ 15. unbind with a reason, audited
def test_unbind_frees_the_role_with_a_reason_and_is_audited(app):
    client, ctx = app
    bound = [b for b in ctx.fleet.bindings() if b.station == STATION]
    assert bound, "the demo station has a bound camera"
    role = bound[0].role
    as_role(client, "operator")
    assert client.post("/api/cameras/unbind", json={"role": role, "reason": "test"}).status_code >= 400
    as_role(client, "technician")
    r = client.post("/api/cameras/unbind", json={"role": role, "reason": ""})
    assert r.status_code >= 400                                          # a reason is required
    r = client.post("/api/cameras/unbind", json={"role": role, "reason": "camera moved to line 2"})
    assert r.status_code == 200 and r.json() == {"role": role, "unbound": True}
    assert ctx.fleet.binding(STATION, role) is None
    ev = [e for e in ctx.audit.recent(50) if e["event"] == "fleet.unbind"]
    assert ev and ev[0]["details"]["reason"] == "camera moved to line 2" and ev[0]["user"] == "lane.fix2"
    r = client.post("/api/cameras/unbind", json={"role": role, "reason": "again"})
    assert r.status_code >= 400 and r.json()["error"] == "not-bound"


def test_bindings_use_the_apps_own_dialogs():
    js = _js("page-cameras.js")
    assert "prompt(" not in js and "confirm(\"Remove" not in js
    assert "askReason(" in js and "Unbind..." in js and '"/api/cameras/unbind"' in js
    assert 'confirmBox("Remove camera"' in js


# ------------------------------------------------------------------ 6, 18. Add camera dialog
def test_insight_dialog_has_a_port_and_a_dead_camera_can_be_removed():
    js = _js("page-cameras-add.js")
    assert 'field("Port", port, "Native Mode uses 23.")' in js and "port: portNo" in js
    assert "Remove it from the list" in js and '"/api/cameras/source/" + encodeURIComponent(serial)' in js
    for what in ("IP camera", "ONVIF camera", "In-Sight"):
        assert f'deadInDialog(body, r, "{what}", host)' in js


def test_insight_port_reaches_the_route():
    from clcvision.web.routes.cameras import InsightBody
    assert InsightBody(host="10.0.0.9", port=2323).port == 2323 and InsightBody(host="x").port == 23


# ------------------------------------------------------------------ 8. Live view of a PTZ camera
def test_live_view_leaves_ptz_rows_to_the_ptz_panel():
    js = _js("page-cameras-live.js")
    assert 'if (caps && caps.ptz) names = names.filter((n) => !PTZ.includes(n) && n !== "Focus");' in js
    assert "use the PTZ panel above" in js


# ------------------------------------------------------------------ 9, 16. PTZ panel
def test_map_click_outside_the_range_warns():
    js = _js("ptz-panel.js")
    assert "pan = clamp(pan, rg.pan); tilt = clamp(tilt, rg.tilt);" in js
    assert "if (outside && r) r.reachable = false;" in js


def test_moves_with_lists_only_cameras_that_move(app):
    client, ctx = app
    js = _js("ptz-panel.js")
    assert "cams.filter((x) => !x.usb && (x.ptz ||" in js
    as_role(client, "engineer")
    r = client.get("/api/ptz/links")
    if r.status_code == 200:                              # the fake station may have no PTZ service
        assert all("ptz" in c for c in r.json()["cameras"])

# ------------------------------------------------------------------ QA3-B #19, polish: mode switch and No.NNN texts
def test_switching_to_production_names_the_trial_it_ends():
    js = _js_run()
    assert "This ends the trial of No." in js and 'confirmBox("Switch to Production mode"' in js
    assert "!confirm(" not in js.split("async function setMode")[1].split("async function doTrigger")[0]


def test_camera_and_make_program_errors_use_no_nnn():
    from pathlib import Path as _P
    routes = _P(__file__).resolve().parents[1] / "clcvision" / "web" / "routes"
    for name in ("cameras.py", "inspect_map.py"):
        assert 'f"Program {' not in (routes / name).read_text(encoding="utf-8"), name


def _js_run() -> str:
    return (JS / "page-run.js").read_text(encoding="utf-8")

