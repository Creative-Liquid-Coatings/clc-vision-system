"""Night 2 (2026-11-23, lane QA): the morning flow on the merged build, walked as a first-time user in headless Edge.

Casey's team plugs a new fixed USB camera in, sets up the white (Glacier White 2AW) and black (Midnight 1AW) RH arch liner
programs with the guided setup and inspects parts back to back. The walk (lane-qa/REPORT.md, serve_qa.py, steps/*.mjs)
found front-end problems that are fixed here; these tests pin the fixes. Static checks where the browser is needed, and the
pure helpers are run with node when it is on PATH.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

STATIC = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static"
NODE = shutil.which("node")
CHANGED_JS = ["js/shell.js", "js/overlay.js", "js/page-run.js", "js/page-setup.js", "js/page-cameras.js", "js/page-cameras-live.js"]


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    return text[text.index(start):text.index(end, text.index(start))]


def run_node(tmp_path: Path, code: str) -> dict:
    script = tmp_path / "qa.mjs"
    script.write_text(code, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# ------------------------------------------------------------------------------------------------ layout
def test_trigger_keeps_its_own_full_width_row() -> None:
    css = src("css/shell.css")
    # the station extras (Auto, Teach empty, Identify) shared the Trigger's row and squeezed it to "GGER" at 1366 x 768
    assert ".rb-trig { flex-wrap: wrap; }" in css
    assert ".run-bar .rb-trig .btn.trigger { flex: 1 1 100%; }" in css
    assert re.search(r"\.rb-extras \{[^}]*flex: 1 1 100%", css)


def test_pages_are_not_taller_than_the_window() -> None:
    css = src("css/shell.css")
    # .main's top margin collapsed through <body>: every page was 56 px taller than the window (the Run screen scrolled)
    assert "body { display: flow-root; }" in css
    assert "scroll-padding-bottom: calc(var(--status-h) + 8px)" in css      # focused controls never sit under the status bar


# ------------------------------------------------------------------------------------------------ camera status
def test_status_bar_shows_a_missing_camera_and_follows_binding_changes() -> None:
    shell = src("js/shell.js")
    assert '" - NOT CONNECTED"' in shell and 'classList.toggle("sb-bad", camBad)' in shell
    assert 'camBad = !cam || cam.reachable === false || !!cam.held;' in shell   # lane FIX: held by another program
    assert 'window.addEventListener("clcv:cameras", () => loadCamera());' in shell
    assert "if (Date.now() - camLoadedAt > 10000) loadCamera();" in shell      # a status event refreshes it within seconds
    assert "}, 15000);" in shell and "120000" not in shell
    assert 'window.dispatchEvent(new CustomEvent("clcv:cameras"));' in src("js/page-cameras.js")
    assert ".statusbar .sb-bad" in src("css/shell.css")


def test_live_view_of_a_disconnected_bound_camera_is_disabled_with_the_reason() -> None:
    cams = src("js/page-cameras.js")
    assert "const liveOk = (serial) => !!camOf(serial) && camOf(serial).reachable !== false;" in cams
    assert "disabled: !TECH() || !liveOk(b.serial)," in cams and 'needRole("technician") : liveWhy(b.serial), explain: true' in cams
    assert "is not connected: plug it in" in cams


def test_live_panel_frame_count_is_live() -> None:
    live = src("js/page-cameras-live.js")
    assert 'el("span", { class: "lv-frames tnum" }' in live
    assert 'fr.textContent = res.headers.get("X-Frame-Id");' in live


# ------------------------------------------------------------------------------------------------ guided setup
def test_setup_step1_shows_a_placeholder_not_a_broken_image() -> None:
    setup = src("js/page-setup.js")
    assert 'el("img", { id: "qs-live", class: "qs-live", alt: "Live camera picture", hidden: true })' in setup
    assert "function livePlaceholder(why)" in setup
    assert setup.count("livePlaceholder(") >= 4                              # no serial, HTTP error, exception + definition
    assert '"Plug the camera into the USB port."' in setup and '" and press Use for this station."' in setup
    css = src("css/setup.css")
    assert ".qs-liveph {" in css and ".qs-live[hidden], .qs-liveph[hidden] { display: none; }" in css


def test_save_and_run_switches_to_test_mode_and_warns_about_failing_masters() -> None:
    save = between(src("js/page-setup.js"), "function saveStep() {", "// ----")
    assert 'const badMasters = res.filter((r) => r.master && !r.ok);' in save
    assert '"Masters fail"' in save and '"Save anyway"' in save
    assert 'st.mode !== "test"' in save and 'api("POST", "/api/station/mode", { mode: "test" })' in save
    assert save.index("/api/station/mode") < save.index("/save\"")         # the trial needs Test mode: switch first
    assert "if (run && r.saved.trial && r.saved.trial.set) location.href" in save   # never open Run without the trial
    assert re.search(r"import \{[^}]*\bconfirmBox\b[^}]*\} from \"/static/js/ui.js\"", src("js/page-setup.js"))


# ------------------------------------------------------------------------------------------------ Run screen
def test_top_bar_names_the_identify_set() -> None:
    shell = src("js/shell.js")
    assert 'ts && ts.enabled && (ts.programs || []).length > 1' in shell and '"IDENTIFY"' in shell


def test_disabled_helper_tools_are_not_listed_as_checks() -> None:
    run = src("js/page-run.js")
    assert 'const list = (r.tools || []).filter((t) => t.status_name !== "DISABLED");' in run
    assert "list.map(checkRow)" in run


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("rel", CHANGED_JS)
def test_changed_modules_parse(rel: str, tmp_path: Path) -> None:
    copy = tmp_path / (Path(rel).stem + ".mjs")
    copy.write_text(src(rel), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_check_value_shows_what_an_operator_reads(tmp_path: Path) -> None:
    run = src("js/page-run.js")
    code = between(run, "const PRIMARY = ", "// The check a row shows")
    out = run_node(tmp_path, "const fmtNum = (v) => Number(v).toFixed(2);\n" + code + "\nconsole.log(JSON.stringify([" +
                   "valueText({ status_name: 'OK', values: { count: 1, texts: ['A', 'B'], text: '26241A63034581AW000039' } })," +
                   "valueText({ status_name: 'OK', values: { regions: 1, ocr_ms: 168.02, latest: '7/28/2026' } })," +
                   "valueText({ status_name: 'OK', values: { spots_used: 9, bare_spots: 0, glare_pct: 0, white_gain: 1, ocr_ms: 3 } })," +
                   "valueText({ status_name: 'NOT_EXECUTED', message: 'Not executed', values: {} })]));\n")
    assert out == ["26241A63034581AW000039", "7/28/2026", "spots_used 9.00, bare_spots 0.00", "Not executed"]


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_tile_names_the_program_that_judged_the_part(tmp_path: Path) -> None:
    run = src("js/page-run.js")
    line = run[run.index("const metaLine = "):run.index(";", run.index("cycle_ms) : \"\")", run.index("const metaLine = "))) + 1]
    out = run_node(tmp_path, "const has = (v) => v !== null && v !== undefined;\nconst ms = (v) => v + ' ms';\n" + line +
                   "\nconsole.log(JSON.stringify([metaLine({ id: 7, part_seq: 3, cycle_ms: 2270, program_number: 303, program_revision: 1 })," +
                   " metaLine({ id: 8, part_seq: 4, cycle_ms: null })]));\n")
    assert out == ["No.303 rev 1  -  #7  -  part 3  -  2270 ms", "#8  -  part 4"]   # program numbers as No.000 (QA pass)


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_overlay_labels_do_not_pile_up(tmp_path: Path) -> None:
    ov = src("js/overlay.js")
    code = between(ov, "function placeLabel(", "function drawOne(")
    out = run_node(tmp_path, code + "\nconst placed = [];\nconsole.log(JSON.stringify([" +
                   "placeLabel(placed, 'Midnight', 100, 100, 1), placeLabel(placed, 'Midnight', 104, 101, 1)," +
                   "placeLabel(placed, 'sticker_find', 100, 100, 1), placeLabel(placed, 'far', 900, 900, 1)," +
                   "placeLabel(null, 'x', 5, 6, 1)]));\n")
    assert out[0] == 100 and out[1] is None                                # the same text right there: written once
    assert out[2] is not None and out[2] < 100                             # another label moves up a line
    assert out[3] == 900 and out[4] == 6


def test_qa_pages_render(tmp_path: Path) -> None:
    c = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    for path in ("/run", "/setup", "/cameras"):
        r = c.get(path)
        assert r.status_code == 200 and "Creative Liquid Coatings" in r.text, path
