"""Lane QA3 (first full end-to-end pass): regressions for the fixes made during the pass.

* the short /api/health (monitoring, no sign-in) said green while the bound camera was lost;
* the image viewer said "missing or unreadable ... check the evidence store" for pictures the retention clean-up removed:
  it now asks GET /api/ops/retention/removed/{id}, which must answer without sign-in (operators open old pictures);
* Studio step panels printed the text "null" (replaceChildren with a null entry);
* the 'Build a full program' tour started on the Programs list (all steps "not on the screen");
* report subtitles read "14:00-05:00 to 22:00-05:00" (ISO offsets) and repeated the range;
* program numbers in Studio / wizard toasts and dialogs are written No.012;
* the Run screen camera chip covered the Last button at 1366x768.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clcvision.ops import forget, get_ops

STATIC = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static"
NODE = shutil.which("node")


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


@pytest.fixture()
def app(tmp_path):
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    a = create_app(build_fake_context(data_dir=tmp_path), version="9.1.2")
    yield a
    forget(a.state.ctx)


def _status_with(app, monkeypatch, **status):
    st = app.state.ctx.station
    real = st.status

    def fake():
        out = dict(real())
        out.update(status)
        return out

    monkeypatch.setattr(st, "status", fake)


def test_short_health_reports_a_lost_camera(app, monkeypatch):
    _status_with(app, monkeypatch, state="NOT_READY", not_ready_reasons=[
        {"code": 2001, "text": "Camera UVC-1 lost 230 s ago: unplugged", "action": "Check the cable."},
        {"code": 4002, "text": "No PLC heartbeat", "action": ""}])
    h = TestClient(app).get("/api/health").json()
    assert h["level"] == "yellow"
    assert "Camera UVC-1 lost 230 s ago: unplugged" in h["problems"]
    assert "No PLC heartbeat" not in h["problems"]                    # only the camera reasons (2xxx) are added
    assert "cameras" not in h and "process" not in h                  # still the short answer


def test_short_health_reports_fault_red_and_stays_green_when_ready(app, monkeypatch):
    assert TestClient(app).get("/api/health").json()["level"] in ("green", "yellow")
    _status_with(app, monkeypatch, state="FAULT", not_ready_reasons=[])
    h = TestClient(app).get("/api/health").json()
    assert h["level"] == "red" and any("FAULT" in p for p in h["problems"])
    w = TestClient(app).get("/api/health?from=watchdog").json()      # the watchdog probe stays cheap
    assert "level" not in w


def test_retention_note_answers_without_sign_in(app):
    from clcvision.ops import janitor
    ops = get_ops(app.state.ctx)
    c = janitor._db(ops.data_dir)
    c.execute("INSERT OR REPLACE INTO removed(inspection_id, role, day, rule, at, bytes) VALUES (41, 'main', "
              "'2026-10-01', 'ok_days', '2026-11-01T02:30:00', 1234)")
    c.commit()
    c.close()
    r = TestClient(app).get("/api/ops/retention/removed/41")
    assert r.status_code == 200
    assert r.json()["text"].startswith("Picture removed by retention (2026-11-01")
    assert TestClient(app).get("/api/ops/retention/removed/42").status_code in (404, 409)


def test_viewers_ask_for_the_retention_note():
    ov = src("js/overlay.js")
    assert '"/api/ops/retention/removed/"' in ov and "export async function missingText(" in ov
    assert ov.count("missingText(") >= 3                               # defined + both viewers
    assert "The result record stays" in ov


def test_step_panel_drops_null_entries():
    nav = src("studio/navigator.js")
    assert "host.replaceChildren(head(n), ...body.filter((x) => x !== null && x !== undefined && x !== false));" in nav
    assert "host.replaceChildren(head(n), ...body);" not in nav


RAW_NO = re.compile(r'"(?:[Ss]aved |Approve |Make |Verification - )?[Pp]rogram "\s*\+\s*(?:p|r|x|data\.program|S\.boot)\.number')


@pytest.mark.parametrize("rel", ["studio/studio.js", "studio/dialogs.js", "js/auto-program.js"])
def test_program_numbers_are_written_no_012(rel):
    t = src(rel)
    assert not RAW_NO.search(t), RAW_NO.search(t)
    assert 'padStart(3, "0")' in t


def test_run_camera_chip_shrinks_in_its_slot():
    css = src("css/run.css")
    assert ".rv-device .dev-pick, .rv-device .dev-chip { min-width: 0; max-width: 100%; }" in css
    assert "@media (max-width: 1500px) { .rv-device { max-width: 190px; } }" in css


def _fn(text: str, start: str) -> str:
    i = text.index(start)
    j = text.index("\n}\n", i) + 3
    return text[i:j].replace("export function", "function").replace("export async function", "async function")


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_report_subtitle_span(tmp_path):
    code = _fn(src("js/page-reports.js"), "export function localSpan(")
    harness = code + "\nconsole.log(JSON.stringify([localSpan('2026-11-25T14:00-05:00', '2026-11-25T22:00-05:00'),"
    harness += " localSpan('2026-11-24T22:00:00-05:00', '2026-11-25T06:00:00-05:00'), localSpan('2026-11-18T15:21Z', '2026-11-25T15:21Z')]));\n"
    script = tmp_path / "span.mjs"
    script.write_text(harness, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["2026-11-25 14:00 to 22:00", "2026-11-24 22:00 to 2026-11-25 06:00",
                                       "2026-11-18 15:21 to 2026-11-25 15:21"]


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_tour_page_detection(tmp_path):
    code = _fn(src("js/help.js"), "function onTourPage(")
    harness = ("let PAGE = 'programs'; let IDX = { byId: new Map([['page.studio', { match: '^/programs/\\\\d+/studio' }]]) };\n"
               "const location = { pathname: '/programs' };\n" + code +
               "\nconst auto = { page: 'programs', path: '/auto-program', topic: 'feature.auto-program' };\n"
               "const studio = { page: 'studio', path: '/programs/{active}/studio', topic: 'page.studio' };\n"
               "const out = [onTourPage(auto, '/auto-program')];\n"
               "location.pathname = '/auto-program'; out.push(onTourPage(auto, '/auto-program'));\n"
               "location.pathname = '/programs/117/studio'; out.push(onTourPage(studio, '/programs/12/studio'));\n"
               "location.pathname = '/run'; PAGE = 'run'; out.push(onTourPage({ page: 'run', path: '/run', topic: 'page.run' }, '/run'));\n"
               "console.log(JSON.stringify(out));\n")
    script = tmp_path / "tour.mjs"
    script.write_text(harness, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [False, True, True, True]


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("rel", ["js/overlay.js", "js/help.js", "js/page-reports.js", "js/auto-program.js", "js/ui.js",
                                 "js/page-inspect.js", "js/page-cameras.js", "js/page-plc.js", "js/device-picker.js",
                                 "js/page-run.js", "studio/navigator.js", "studio/studio.js", "studio/dialogs.js",
                                 "js/page-diagnostics.js", "js/ptz-panel.js"])
def test_changed_modules_parse(rel, tmp_path):
    copy = tmp_path / (Path(rel).stem + ".mjs")
    copy.write_text(src(rel), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


# ------------------------------------------------------------------------------------------ fixes from the helpers' runs
def test_act_shows_plain_errors_but_not_api_errors_twice():
    ui = src("js/ui.js")
    assert 'if (err && !(err instanceof ApiError) && err.name !== "AbortError") toast(err.message || String(err), "error");' in ui
    assert "ApiError } from \"/static/js/common.js\"" in ui


def test_inspect_fixes():
    ins = src("js/page-inspect.js")
    assert 'throw new Error("Type a program name first.")' in ins                    # no false "Draft program saved"
    assert 'toast("Type a program name first.", "error")' not in ins
    assert "short(r.total_name || r.total_status" in ins                            # OK / NG, not 1 / 2
    assert 'if (!S.kinds.size) { toast("Tick at least one thing to look for.", "error"); return; }' in ins
    assert 'j.state === "cancelled"' in ins


def test_live_deep_link_needs_a_technician():
    assert 'if (want && !load.opened && can("technician")) {' in src("js/page-cameras.js")


def test_help_panel_has_no_null_paragraphs():
    h = src("js/help.js")
    assert "function put(node, ...kids)" in h
    assert "panelBody.replaceChildren(\n    h(\"div\", { class: \"help-kind\" }" not in h
    assert 'put(main, h("div", { class: "help-kind" }, kindLabel(t.kind))' in h


def test_device_menu_is_placed_fixed_and_inspect_chip_fits():
    assert 'Object.assign(menu.style, { position: "fixed"' in src("js/device-picker.js")
    assert ".ins-col .dev-pick, .ins-col .dev-chip { max-width: 100%; min-width: 0; }" in src("css/inspect.css")


def test_run_judgement_help_opens_to_the_left():
    run = src("js/page-run.js")
    assert 'helpTipRight("", "Click a tool to mark it on the image' in run


def test_plc_request_challenge_sends_the_part(app):
    plc = src("js/page-plc.js")
    assert 'b("Request challenge", "request_challenge", () => ({ part: chal.value.trim() }))' in plc
    c = TestClient(app)
    c.cookies.set("clcv_user", "Pat|engineer")
    st = c.post("/api/station/mode", json={"mode": "test"})
    assert st.status_code in (200, 409)
    r = c.post("/api/plc/virtual", json={"action": "start", "params": {}})
    assert r.status_code == 200, r.text
    snap = c.get("/api/plc").json()
    assert snap["virtual_plc"]["running"] is True                                 # the fake panel no longer stays "Stopped"


def test_deep_inspect_title_and_snapshot_size_header():
    routes = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "routes"
    assert 'f"Deep inspect of {' in (routes / "ptz.py").read_text(encoding="utf-8")
    assert "Scour of" not in (routes / "ptz.py").read_text(encoding="utf-8")
    assert 'headers["X-Frame-Size"] = f"{frame.image.shape[1]}x{frame.image.shape[0]}"' in (routes / "cameras.py").read_text(encoding="utf-8")


def test_inspect_drawing_tab_words_and_no_404_probe():
    ins = src("js/page-inspect.js")
    assert 'const has = JSON.stringify(S.cap.artifacts || []).includes("drawing-compare.json");' in ins
    # the 3D note says how long it takes and how to make it fast (SPEED3: the compare starts from Identify's pose)
    assert 'cad3d: "3D CAD"' in ins and "Run Identify first" in ins and "a few seconds" in ins and "(about 15-20 s)" not in ins


def test_disk_texts_have_no_nested_brackets():
    from clcvision.ops import disk
    crit = disk.evaluate(int(50e9), int(2000e9))
    warn = disk.evaluate(int(150e9), int(2000e9))
    ok = disk.evaluate(int(1000e9), int(2000e9))
    assert crit["level"] == "critical" and "%))" not in crit["text"] and crit["text"].endswith("GB free of 2000 GB, 2.5 %).")
    assert warn["level"] == "warn" and warn["text"] == "Disk space is getting low: 150.0 GB free of 2000 GB, 7.5 %."
    assert ok["text"] == "Disk OK: 1000.0 GB free of 2000 GB, 50.0 %."


# ------------------------------------------------------------------- continuation after merging CAM2 and SPEED2
def test_diagnostics_has_the_save_pictures_after_switch():
    js = src("js/page-diagnostics.js")
    # the state comes with the station status; a station without the setting is never asked (no 409 per refresh)
    assert 'typeof st.evidence_after !== "boolean"' in js and "Not available on this station." in js
    assert 'api("POST", "/api/station/evidence-after", { on: want })' in js
    assert 'api("GET", "/api/station/evidence-after"' not in js
    assert 'can("engineer") ? {} : { disabled: true, why: needRole("engineer") }' in js
    assert 'confirmBox("Save pictures after the result?"' in js and "pictures_pending" in js
    topic = (STATIC.parents[1] / "help" / "content" / "pages" / "diagnostics.md").read_text(encoding="utf-8")
    assert "### Save pictures after the result" in topic


def test_evidence_after_route_and_status(app, monkeypatch):
    st = app.state.ctx.station
    state = {"on": False}
    monkeypatch.setattr(st, "evidence_after", lambda: state["on"], raising=False)

    def set_after(on, user):
        state["on"] = bool(on)
        return {"evidence_after": state["on"]}

    monkeypatch.setattr(st, "set_evidence_after", set_after, raising=False)
    _status_with(app, monkeypatch, evidence_after=False, pictures_pending=0)
    c = TestClient(app)
    c.post("/api/me", json={"name": "Tess", "role": "technician"})
    assert c.post("/api/station/evidence-after", json={"on": True}).status_code in (403, 409)
    assert state["on"] is False
    c.post("/api/me", json={"name": "Erin", "role": "engineer"})
    assert c.post("/api/station/evidence-after", json={"on": True}).json()["evidence_after"] is True
    assert state["on"] is True
    d = c.get("/api/diagnostics").json()
    assert d["station"]["evidence_after"] is False      # status() is patched above; the page reads this key


def test_ptz_live_picture_does_not_poll_a_locked_page_and_backs_off():
    js = src("js/ptz-panel.js")
    assert "if (document.body.dataset.locked || document.hidden) { S.liveTimer = setTimeout(tick, 2000); return; }" in js
    assert "Math.min(10000, 1500 * S.liveFails)" in js


def test_fast_locator_field_reads_as_a_switch():
    js = src("studio/dialogs.js")
    assert '"Find big position patterns faster"' in js and "0.1 px" not in js


def test_old_scour_titles_are_shown_as_deep_inspect():
    ins = src("js/page-inspect.js")
    assert 'replace(/^Scour of /, "Deep inspect of ")' in ins
    assert "c.title || c.id))) :" not in ins and "capTitle(S.cap) + \" - \" + S.cap.width" in ins
