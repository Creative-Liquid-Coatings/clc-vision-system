"""Lane FIX2, helper W: web polish items left open by QA3 (2026-11-25).

a. Audit DETAILS in words ("part CH-100, inspection 10050"), raw JSON in the tooltip;
b. the image viewer's server text names the retention (OK pictures after 30 days, NG after 180) or says plainly why;
c. Run image toolbar: the date no longer gives way (time only for today); the Statistics "%" stays on one line;
d. Studio step bar: short labels below 1500 px ("Position adj.", "Judge / output");
e. Reports: camera filter with the camera's name; a wrong custom range says what is wrong, no Retry, subtitle marked;
f. Health: read-only look of the settings for technicians;
g. route error texts write program numbers No.117;
h. /why/abc is a friendly 404 page and the /why title fits the result (a CHALLENGE PASS is not "Why it failed");
j. Run: no software trigger while a mode change is being sent.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from clcvision.model.results import InspectionResult
from clcvision.model.status import TotalStatus
from clcvision.ops import forget

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "clcvision" / "web"
STATIC = WEB / "static"
NODE = shutil.which("node")


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def route(name: str) -> str:
    return (WEB / "routes" / name).read_text(encoding="utf-8")


def _fn(text: str, start: str) -> str:
    i = text.index(start)
    j = text.index("\n}\n", i) + 3
    return text[i:j].replace("export function", "function")


def _node(tmp_path: Path, code: str) -> object:
    script = tmp_path / "h.mjs"
    script.write_text(code, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.fixture()
def app(tmp_path):
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    a = create_app(build_fake_context(data_dir=tmp_path), version="test")
    yield a
    forget(a.state.ctx)


def as_role(app, role: str = "engineer") -> TestClient:
    c = TestClient(app)
    c.cookies.set("clcv_user", f"Casey|{role}")
    return c


# ------------------------------------------------------------------------------------------------ a. audit details
@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_audit_details_in_words(tmp_path):
    code = _fn(src("js/page-audit.js"), "export function detailsText(")
    out = _node(tmp_path, code + "\nconsole.log(JSON.stringify([detailsText({ part: 'CH-100', inspection_id: 10050 }),"
                " detailsText({ from: 'test', to: 'production' }), detailsText({ ok: true, roles: ['main', 'side'], x: null }),"
                " detailsText({ changes: { keep_ok_days: [30, 20] } }), detailsText({})]));\n")
    assert out == ["part CH-100, inspection 10050", "from test, to production", "ok yes, roles main / side, x -",
                   "changes (keep ok days 30 / 20)", ""]


def test_audit_keeps_raw_json_in_the_tooltip():
    a = src("js/page-audit.js")
    assert 'el("span", { class: "audit-details", title: JSON.stringify(e.details || {}) }, detailsText(e.details || {}) || "-")' in a
    assert 'el("code", {}, JSON.stringify(e.details || {}))' not in a


# ------------------------------------------------------------------------------------------------ b. evidence text
def _result(total: TotalStatus, started: str, iid: int = 7) -> InspectionResult:
    return InspectionResult(inspection_id=iid, part_seq=1, program_number=117, program_revision=12, program_signature=0,
                            variant=0, total=total, started_at=started)


def test_missing_text_names_the_retention(tmp_path):
    from clcvision.web.routes.results import missing_text
    ctx = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path))
    now = dt.datetime(2026, 11, 25, 12, 0, tzinfo=dt.timezone.utc)
    old_ok = missing_text(ctx, _result(TotalStatus.OK, "2026-10-01T10:00:00+00:00"), "main", now=now)
    assert "older than the retention: OK pictures are removed after 30 days, NG pictures after 180 days" in old_ok
    assert "missing or unreadable" not in old_ok and "inspection 7 (camera 'main')" in old_ok
    young_ng = missing_text(ctx, _result(TotalStatus.NG, "2026-10-01T10:00:00+00:00"), "side", now=now)   # 55 days < 180
    assert young_ng.startswith("The picture of inspection 7 (camera 'side') could not be read from the disk.")
    old_ng = missing_text(ctx, _result(TotalStatus.NG, "2026-01-01T10:00:00+00:00"), "main", now=now)
    assert "older than the retention" in old_ng


def test_missing_text_prefers_the_retention_ledger(tmp_path):
    from clcvision.ops import janitor
    from clcvision.web.routes.results import missing_text
    c = janitor._db(tmp_path)
    c.execute("INSERT INTO removed(inspection_id, role, day, rule, at, bytes) VALUES (7, 'main', '2026-10-01', 'ok_days', "
              "'2026-11-01T02:30:00', 10)")
    c.commit()
    c.close()
    ctx = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path))
    text = missing_text(ctx, _result(TotalStatus.OK, "2026-10-01T10:00:00+00:00"), "main")
    assert text.startswith("Picture removed by retention (2026-11-01). The result record stays")


def test_evidence_route_says_why_the_picture_is_missing(app):
    ctx = app.state.ctx
    r = ctx.station.result(10042)
    Path(r.evidence["main"]).unlink()
    res = as_role(app).get("/api/results/10042/image/main.png")
    assert res.status_code == 404
    msg = res.json()["message"]
    assert msg.startswith("The picture of inspection 10042 (camera 'main') could not be read from the disk.")
    assert "missing or unreadable" not in route("results.py")
    assert "missing or unreadable" not in route("insights.py")


# ------------------------------------------------------------------------------------------------ c. run toolbar / stats
@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_run_bar_time_is_short(tmp_path):
    code = _fn(src("js/page-run.js"), "export function barTime(")
    out = _node(tmp_path, code + "\nconst now = new Date(2026, 10, 25, 17, 0, 0);\n"
                "console.log(JSON.stringify([barTime(new Date(2026, 10, 25, 16, 50, 45).toISOString(), now),"
                " barTime(new Date(2026, 10, 24, 16, 50, 45).toISOString(), now), barTime(new Date(2025, 0, 2, 3, 4, 5).toISOString(), now),"
                " barTime('', now), barTime('x', now)]));\n")
    assert out == ["16:50:45", "11-24 16:50", "2025-01-02 03:04", "-", "x"]
    run = src("js/page-run.js")
    assert 'el("span", { class: "muted small tnum rv-time", title: fmtTime(r.finished_at || r.started_at) }, barTime(r.finished_at || r.started_at))' in run


def test_statistics_percent_stays_on_one_line():
    css = src("css/run.css")
    assert ".st-counters .counter .n { font-size: 20px; white-space: nowrap; }" in css
    assert ".rv-info > .rv-time { flex: 0 0 auto; white-space: nowrap; }" in css             # the time never gives way
    assert ".rv-info > .rv-test, .rv-info > .rv-histtag { order: 2; flex: 0 1 auto; min-width: 22px;" in css   # tags give way
    assert "@media (max-width: 1500px) { .rv-info > .rv-test, .rv-info > .rv-histtag { display: none; } }" in css
    assert 'Object.assign(badge("TEST"), { className: "badge " + statusClass("TEST") + " rv-test" })' in src("js/page-run.js")
    assert "text-overflow: ellipsis" not in css[css.index(".rv-info > .rv-time"):css.index("\n", css.index(".rv-info > .rv-time"))]


# ------------------------------------------------------------------------------------------------ d. studio step labels
def test_studio_step_labels_fit_at_1366():
    nav = src("studio/navigator.js")
    assert 'short: "Position adj." }' in nav and 'short: "Judge / output" }' in nav
    assert 'el("span", { class: "st-lbl-l" }, s.label), el("span", { class: "st-lbl-s" }, s.short || s.label)' in nav
    css = src("studio/studio.css")
    assert ".st-lbl-s { display: none; }" in css
    assert "@media (max-width: 1500px) { .st-lbl-l { display: none; } .st-lbl-s { display: inline; } }" in css


# ------------------------------------------------------------------------------------------------ e. reports
@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_reports_camera_label_and_range_check(tmp_path):
    rep = src("js/page-reports.js")
    code = _fn(rep, "export function cameraLabel(") + _fn(rep, "export function rangeProblem(")
    out = _node(tmp_path, code + "\nconsole.log(JSON.stringify([cameraLabel({ serial: 'UVC-c2', name: 'HD Camera', roles: ['label', 'main'] }),"
                " cameraLabel({ serial: 'UVC-c2', roles: ['main'] }), cameraLabel({ serial: 'S1', name: 'S1', roles: [] }),"
                " rangeProblem('2026-11-25T10:00', '2026-11-24T10:00'), rangeProblem('', ''), rangeProblem('2026-11-25T10:00', ''),"
                " rangeProblem('2024-01-01T00:00', '2026-01-01T00:00'), rangeProblem('2026-11-24T10:00', '2026-11-25T10:00')]));\n")
    assert out[:3] == ["HD Camera - UVC-c2 (label, main)", "UVC-c2 (main)", "S1"]
    assert out[3].startswith("To (2026-11-24 10:00) is not after From (2026-11-25 10:00)")
    assert out[4:] == ["Pick a From and a To time.", "Pick a To time.", "The range is longer than 400 days: pick a shorter range.", ""]


def test_reports_bad_range_has_no_retry_and_marks_the_subtitle():
    rep = src("js/page-reports.js")
    assert 'if (err && err.code === "reports_bad_input") {' in rep
    assert 'setSub("No report: " + err.message, true);' in rep and 'setSub("Report not loaded", true);' in rep
    assert 'if (bad) { setSub("Custom range not valid: " + bad, true); return; }' in rep
    assert 'sub.classList.toggle("rp-sub-bad", !!bad);' in rep
    assert "#rp-sub.rp-sub-bad { color: var(--ng); }" in src("css/reports.css")


def test_reports_summary_names_the_cameras(app):
    c = as_role(app, "technician")
    cams = c.get("/api/reports/summary?period=last_7_days").json()["options"]["cameras"]
    assert cams and all(x.get("name") and x["name"] != x["serial"] for x in cams)
    assert {x["serial"]: x["name"] for x in cams}.get("40123456") == "ST1-MAIN"
    bad = c.get("/api/reports/summary?period=custom&since=2026-11-25T10:00&until=2026-11-24T10:00")
    assert bad.json()["error"] == "reports_bad_input" and bad.json()["message"] == "The end of the period is before its start."


def test_camera_names_survive_a_broken_fleet():
    from clcvision.web.routes.reports import camera_names

    class Broken:
        def cameras(self):
            raise RuntimeError("no fleet")
    assert camera_names(SimpleNamespace(fleet=Broken())) == {}
    fleet = SimpleNamespace(cameras=lambda: [{"serial": "UVC-1", "name": "HD Camera"}, {"serial": "X", "name": "X", "model": "M"},
                                            {"identity": {"serial": "G", "user_id": "ST1-MAIN"}}])
    assert camera_names(SimpleNamespace(fleet=fleet)) == {"UVC-1": "HD Camera", "X": "M", "G": "ST1-MAIN"}


# ------------------------------------------------------------------------------------------------ f. health read-only
def test_health_settings_read_only_for_technicians():
    js = src("js/page-health.js")
    assert 'class: "hl-form" + (edit ? "" : " hl-ro")' in js and 'readonly: edit ? null : ""' in js
    assert "Read only: changing these needs an engineer (switch user, top right)." in js
    css = src("css/health.css")
    assert ".hl-form.hl-ro input:disabled { background: transparent; border-color: transparent;" in css


def test_health_settings_say_can_edit_by_role(app):
    assert as_role(app, "technician").get("/api/ops/settings").json()["can_edit"] is False
    assert as_role(app, "engineer").get("/api/ops/settings").json()["can_edit"] is True


# ------------------------------------------------------------------------------------------------ g. No.117 in route errors
RAW_PROGRAM = re.compile(r'f"[^"]*[Pp]rogram \{(?:number|program|program\.number|int\(number\)|int\(program\))\}')


@pytest.mark.parametrize("name", ["studio.py", "programs.py", "insights.py", "auto_program.py", "trend.py"])
def test_route_errors_write_no_012(name):
    t = route(name)
    hits = [m.group(0) for m in RAW_PROGRAM.finditer(t) if "studio_title" not in t[max(0, m.start() - 30):m.start()]]
    assert hits == [], hits


def test_program_errors_read_no_998(app):
    c = as_role(app)
    assert c.get("/api/studio/programs/998").json()["message"] == "Program No.998 does not exist."
    assert c.get("/api/programs/998/revisions").json()["message"] == "Program No.998 does not exist."
    assert c.get("/api/stats/tools?program=998").json()["message"] == "Program No.998 does not exist."
    assert c.get("/api/insights/baselines?program=998").json()["message"] == "Program No.998 not found."


# ------------------------------------------------------------------------------------------------ h. /why
def test_why_with_a_word_is_a_friendly_page(app):
    r = as_role(app).get("/why/abc", headers={"Accept": "text/html"})
    assert r.status_code == 404 and r.headers["content-type"].startswith("text/html")
    assert "There is no inspection &#39;abc&#39;. Inspection numbers are whole numbers" in r.text
    assert '"invalid_request"' not in r.text


def test_why_title_fits_the_result(app):
    from clcvision.web.routes.insights import why_title
    assert why_title("CHALLENGE_PASS") == "Challenge part caught: what was found"
    assert why_title("OK") == "Why it passed" and why_title("NG") == "Why it failed" and why_title(None) == "Why it failed"
    c = as_role(app)
    assert app.state.ctx.station.result(10003).total == TotalStatus.CHALLENGE_PASS
    page = c.get("/why/10003").text
    assert '<h1 id="why-title">Challenge part caught: what was found</h1>' in page and "Why it failed" not in page
    assert '<h1 id="why-title">Why it failed</h1>' in c.get("/why/10042").text
    assert '<h1 id="why-title">Why it failed</h1>' in c.get("/why").text


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_why_page_titles_match_the_server(tmp_path):
    from clcvision.web.routes.insights import WHY_TITLES
    why = src("js/page-why.js")
    i = why.index("export const WHY_TITLES")
    j = why.index("\n", why.index("export function whyTitle("))
    code = why[i:j].replace("export ", "")
    out = _node(tmp_path, code + "\nconsole.log(JSON.stringify([WHY_TITLES, whyTitle('NG')]));\n")
    assert out == [WHY_TITLES, "Why it failed"]
    assert 'if (h1) h1.textContent = whyTitle(r.total_name);' in why


# ------------------------------------------------------------------------------------------------ j. F5 during a mode switch
def test_no_trigger_while_the_mode_change_is_sent():
    run = src("js/page-run.js")
    assert "let modeBusy = false;" in run
    assert ': modeBusy ? "Switching the mode..."' in run
    assert "modeBusy = true; render();" in run and "finally { modeBusy = false; if (!st) render(); }" in run
    assert "if (running || modeBusy || (status && status.busy)) { e.preventDefault(); return; }" in run


# ------------------------------------------------------------------------------------------------ every changed module parses
@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("rel", ["js/page-audit.js", "js/page-run.js", "js/page-reports.js", "js/page-health.js",
                                 "js/page-why.js", "studio/navigator.js"])
def test_changed_modules_parse(rel, tmp_path):
    copy = tmp_path / (Path(rel).stem + ".mjs")
    copy.write_text(src(rel), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
