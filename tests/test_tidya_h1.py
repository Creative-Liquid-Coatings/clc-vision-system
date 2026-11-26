"""Lane TIDYA helper h1 (Cameras + PTZ leftovers from QA / QA2 / QA3).

* QA2 #15: aiming at an unknown or malformed picture id is a plain 404 "That picture was not found." (not 409 ptz-error);
* QA2 #13 / QA3-B #11 / QA3-A #20: job words - a queued job names what it waits for in plain words ("a deep
  inspection", never the internal "scour"); the PTZ busy line uses the same words; the panel clears a busy refusal
  once the job is gone;
* QA1 #15: Live view and the PTZ panel back off when the camera sends no picture (no red console line every 2 s);
* QA1 #13: "Add network camera" keeps its dialog open with the reason when the address does not answer;
* QA3-B #22: Diagnostics texts without Python class names / socket wrappers;
* QA3-B #25: the focus meter shows a grey, empty bar and "No detail: picture too dark" on a black picture;
* QA1 #17: Imaging health and Drivers are one under the other below 1700 px.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition.registry import DriverRegistry
from clcvision.acquisition.replay import SyntheticDriver
from clcvision.fleet import FleetServiceImpl
from clcvision.inspect.jobs import JobManager, job_words
from clcvision.ptz.sim import PtzSimDriver, SimOptics
from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context
from clcvision.web.routes.ptz import job_label

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "clcvision" / "web" / "static"
NODE = shutil.which("node")
SER = "PTZSIM-01"


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "1")
    settings = SimpleNamespace(data_dir=tmp_path / "fleet", station_id=STATION, allow_weak_production=False)
    drv = PtzSimDriver(time_scale=25, width=320, height=180, fps=60, optics=SimOptics(width=320, height=180))
    reg = DriverRegistry(settings, drivers=[drv, SyntheticDriver()])
    ctx = build_fake_context(data_dir=tmp_path / "app")
    fleet = FleetServiceImpl(settings, reg, audit=ctx.audit)
    ctx.fleet = fleet
    fleet.discover()
    client = TestClient(create_app(ctx, version="test"))
    client.cookies.set("clcv_user", quote("Tech|technician", safe=""))
    yield SimpleNamespace(ctx=ctx, client=client)
    fleet.close_all()


# ---------------------------------------------------------------------------------------------- API
@pytest.mark.parametrize("cid", ["nope", "../../etc", "c20991231-000000-zzzzzz"])
def test_aim_at_unknown_picture_is_a_plain_404(env, cid) -> None:
    r = env.client.post(f"/api/ptz/{SER}/aim", json={"capture_id": cid, "x": 10, "y": 10})
    assert r.status_code == 404, r.text
    body = r.json()
    assert body["message"] == "That picture was not found."
    assert "404" not in body["message"] and "ptz-error" not in json.dumps(body)


def test_busy_line_uses_plain_job_words() -> None:
    assert job_label("scour") == "deep inspection"
    assert job_label("ptz-calibrate") == "calibration"
    assert job_label("zoom-read") == "close-up read"
    assert "scour" not in job_label("scour")


def test_queued_job_says_what_it_waits_for_in_plain_words() -> None:
    jm = JobManager(workers=1)
    gate = threading.Event()
    first = jm.submit("scour", lambda ctx: gate.wait(5), user="Casey")
    try:
        for _ in range(100):                     # the worker picks the first job up
            if first.state == "running":
                break
            threading.Event().wait(0.02)
        second = jm.submit("ptz-calibrate", lambda ctx: None, user="Eve")
        text = second.view(with_result=False)["text"]
        assert second.state == "queued"
        assert text.startswith("Waiting for a deep inspection (Casey, running)"), text
        assert "scour" not in text
        assert job_words(SimpleNamespace(kind="ptz-link-test")) == "a camera link test"
    finally:
        gate.set()
        jm.wait(first.id, 5)


def test_device_chip_shows_a_dead_network_camera_as_not_answering(tmp_path, monkeypatch) -> None:
    from clcvision.acquisition.netcam import NetCamDriver
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "1")
    settings = SimpleNamespace(data_dir=tmp_path / "fleet", station_id=STATION, allow_weak_production=False)
    (tmp_path / "fleet").mkdir(parents=True)
    netcam = NetCamDriver(tmp_path / "fleet" / "network_cameras.json")
    entry = netcam.add("http://127.0.0.1:9/h1-dead.jpg", "H1 dead")
    ctx = build_fake_context(data_dir=tmp_path / "app")
    fleet = FleetServiceImpl(settings, DriverRegistry(settings, drivers=[SyntheticDriver(), netcam]), audit=ctx.audit)
    ctx.fleet = fleet
    try:
        fleet.discover()
        client = TestClient(create_app(ctx, version="test"))
        client.cookies.set("clcv_user", quote("Op|operator", safe=""))
        devs = {d["serial"]: d for d in client.get("/api/cameras/devices").json()["devices"]}
        dead = devs[entry["serial"]]
        assert dead["status"] == "offline" and dead["status_text"] == "not answering", dead
        assert "relay" not in dead["status_text"]
        others = [d for s, d in devs.items() if s != entry["serial"]]
        assert others and all(d["status"] != "offline" for d in others)      # a working camera stays ready
    finally:
        fleet.close_all()
    js = src("js/device-picker.js")
    assert ".dev-dot.absent, .dev-dot.lost, .dev-dot.offline {" in js


def test_save_to_program_without_that_role_is_bad_input(env) -> None:
    from clcvision.web.routes import cameras as cam_routes
    src_py = Path(cam_routes.__file__).read_text(encoding="utf-8")
    start = src_py.index("def save_to_program")
    part = src_py[start:src_py.index("@router", start)]
    assert 'raise refuse("role_not_in_program"' in part and "status=422" in part


# ---------------------------------------------------------------------------------------------- JS contracts
def test_ptz_panel_clears_busy_refusals_and_backs_off() -> None:
    js = src("js/ptz-panel.js")
    # a refusal because a job runs is a state line: render() clears it once the job is gone (QA2 #13)
    assert 'const BUSY_CODES = ["ptz-job-running", "camera-busy", "station-busy"]' in js
    assert "if (err && BUSY_CODES.includes(err.code || err.error)) S.stateMsg = text;" in js
    assert 'else if (S.stateMsg && status.textContent === S.stateMsg) { say(""); S.stateMsg = ""; }' in js
    # an unknown camera is not polled again; other failures back off (QA1 #15)
    assert "if (err && err.status === 404) S.gone = true;" in js
    assert "if (S.dead || S.gone) return;" in js
    assert "Math.min(12000, POLL_MS * 2 ** S.fails)" in js
    # job labels in words, never the raw kind
    assert 'scour: "Deep inspection"' in js and "watchJob(d.job.id, jobLabel(d.job))" in js
    # the running job's bar + Cancel come right after the panel head (QA2 #7: below the fold at 1366x768)
    head = js.index('el("div", { class: "ptz-head row gap-s" }')
    assert head < js.index("        jobBox, status,\n        live, map, mapNote,") < js.index("calBtn, panoBtn, panoArea, snapBtn)]")
    assert "dialog .ptz-job { position: sticky; top: 0;" in src("css/ptz.css")
    # Calibrate stays an engineer action (QA2 #16) and the map warns outside the reach (QA3-B #9)
    assert 'disabled: !ENG(), why: needRole("engineer")' in js
    assert "outside what the camera can reach" in js
    # never a 409 test for a role refusal
    assert not re.search(r"status\s*[!=]==?\s*409", js)


def test_live_view_backs_off_and_stops_on_refusal() -> None:
    js = src("js/page-cameras-live.js")
    assert "retrying every 2 s" not in js
    assert "const retryIn = () => Math.min(15000, 2000 * 2 ** Math.min(fails - 1, 3));" in js
    assert 'halted = res.status === 403 || b.error === "forbidden" || res.status === 404;' in js
    assert "if (!paused && !fails) measure();" in js            # no assist polls while there is no picture
    assert "if (paused || stop || fails) return;" in js          # nor controls polls
    assert "clearTimeout(liveTimer);" in js
    assert not re.search(r"status\s*[!=]==?\s*409", js)


def test_add_network_camera_keeps_the_dialog_open_when_dead() -> None:
    js = src("js/page-cameras-live.js")
    start = js.index("export function addNetworkCamera")
    body = js[start:js.index("export function openLive")]
    assert "Added, but no picture yet" in body and "Remove it from the list" in body
    dead = body[body.index("if (r.reachable) {"):]
    assert dead.index("dlg.close();") < dead.index("return;")   # closes only on a picture
    assert '"/api/cameras/network/" + encodeURIComponent(r.serial)' in body


def test_focus_meter_dark_picture() -> None:
    js = src("js/page-cameras-live.js")
    assert "const dark = r.mean !== null && r.mean !== undefined && Number(r.mean) < 5;" in js
    assert "No detail: picture too dark." in js
    assert "if (!dark) H.peak = Math.max(H.peak, r.focus);" in js
    css = src("css/cameras.css")
    assert ".meter-bar.dark { background: var(--idle-bg); border-color: var(--idle); }" in css


def test_cameras_lower_tables_stack_below_1700() -> None:
    assert 'class: "grid-2 collapse-md cam-lower"' in src("js/page-cameras.js")
    css = src("css/cameras.css")
    assert ".grid-2.cam-lower { grid-template-columns: 1fr; }" in css
    assert "@media (min-width: 1700px) { .grid-2.cam-lower { grid-template-columns: 1fr 1fr; } }" in css


def test_new_css_uses_theme_variables_only() -> None:
    css = src("css/cameras.css")
    for line in css.splitlines():
        if "cam-lower" in line or "meter-bar.dark" in line or "focus-note" in line:
            assert not re.search(r"#[0-9a-fA-F]{3,6}\b|rgba?\(", line), line


def _plain_text_fn() -> str:
    js = src("js/page-cameras-live.js")
    start = js.index("export function plainText(s) {")
    end = js.index("\n}\n", start) + 3
    return js[start:end].replace("export ", "")


@pytest.mark.skipif(NODE is None, reason="node not on PATH")
@pytest.mark.parametrize("raw, want", [
    ("ConnectionError: the RTSP stream did not open (address, path, user or password?)",
     "the RTSP stream did not open (address, path, user or password?)"),
    ("URLError: <urlopen error [WinError 10061] No connection could be made because the target machine actively "
     "refused it>", "Nothing answers at that address and port (the connection was refused)."),
    ("Last error: TimeoutError: no frame in 5 s", "Last error: no frame in 5 s"),
    ("Camera link OK.", "Camera link OK."),
    ("", ""),
])
def test_plain_text_strips_class_names(raw, want) -> None:
    code = _plain_text_fn() + "\nprocess.stdout.write(JSON.stringify(plainText(" + json.dumps(raw) + ")));"
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == want


def test_diagnostics_rows_use_plain_text() -> None:
    js = src("js/page-cameras-live.js")
    assert 'el("span", { class: "diag-text" }, plainText(c.text))' in js


def test_panorama_plan_only_counts_without_moving(env) -> None:
    """TIDYA: the panorama question shows exact picture counts (plan_only answers without a job or a move)."""
    before = env.client.get(f"/api/ptz/{SER}").json().get("pose")
    r = env.client.post(f"/api/ptz/{SER}/panorama", json={"around": True, "plan_only": True})
    assert r.status_code == 200, r.text
    around = r.json()["pictures"]
    assert around > 0 and "job_id" not in r.json()
    full = env.client.post(f"/api/ptz/{SER}/panorama", json={"plan_only": True}).json()["pictures"]
    assert full >= around
    assert env.client.get(f"/api/ptz/{SER}").json().get("pose") == before
    js = src("js/page-inspect.js")
    assert "plan_only: true" in js and "panoramaChoice(await panoramaCounts(serial))" in js
