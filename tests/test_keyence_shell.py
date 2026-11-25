"""Keyence pass (2026-11-25, lane SHELL): vision-controller chrome, RUN / SETUP behaviour and the image history.

Casey: "make our software look just like Keyence please - and act like it". The shell gets RUN / SETUP mode buttons, the
program as "No.012" with a number keypad (engineer+, POST /api/station/trial), a trigger counter and the processing time,
a vision-controller palette, a RUN-mode lock for operators (menu = Run + image history, setup pages show a lock screen
with "Sign in as Technician"), a kiosk screen, and the Results page becomes an image history (thumbnail grid with OK / NG
frames, filters, viewer with overlays + tool results, Left / Right, download). The browser behaviour is proven over the
DevTools protocol in the lane report; these checks pin the contracts and run the pure helpers with node when available.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

WEB = Path(__file__).resolve().parents[1] / "clcvision" / "web"
STATIC = WEB / "static"
TEMPLATES = WEB / "templates"
NODE = shutil.which("node")
ROLES = ["operator", "technician", "engineer", "quality", "admin"]
SETUP_PAGES = ["/programs", "/setup", "/cameras", "/insights", "/challenge", "/plc", "/diagnostics", "/library", "/audit",
               "/programs/117/studio"]
RUN_PAGES = ["/run", "/results", "/results/10042", "/why/10042"]
CHANGED_JS = ["js/shell.js", "js/page-results.js", "js/common.js", "js/ui.js"]


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory):
    return create_app(build_fake_context(data_dir=tmp_path_factory.mktemp("kshell")), version="9.9.9-k")


def client_as(app, role: str) -> TestClient:
    c = TestClient(app)
    c.cookies.set("clcv_user", quote("k.shell|" + role, safe=""))
    return c


def top_of(html: str) -> str:
    return between(html, '<header class="topbar"', "</header>")


# ------------------------------------------------------------------------------------------------ top bar
@pytest.mark.parametrize("role", ROLES)
def test_top_bar_has_run_setup_program_number_counter_and_time(app, role: str) -> None:
    html = client_as(app, role).get("/run").text
    top = top_of(html)
    assert "<b>Creative Liquid Coatings</b><small>Vision System</small>" in top           # the product name stays
    order = [top.index(x) for x in ('class="brand"', 'id="tb-run"', 'id="tb-setup"', 'id="tb-pnum"', 'id="tb-mode"',
                                    'id="tb-count"', 'id="tb-ms"', 'id="tb-state"', 'id="tb-clock"', 'id="tb-kiosk"',
                                    'id="tb-full"', 'id="tb-usermenu"')]
    assert order == sorted(order)
    run = between(top, 'id="tb-run"', "</a>")
    assert 'href="/run"' in run and 'aria-current="page"' in run and ">RUN" in run
    assert re.search(r'<button class="tb-pnum" id="tb-pnum" type="button" data-can-switch="' + ("1" if ROLES.index(role) >= 2 else "0") + '"', top)
    assert ">No.---</button>" in top                                                     # 3 digits before the status arrives
    if role == "operator":
        setup = between(top, 'id="tb-setup"', "</button>")
        assert 'aria-disabled="true"' in setup and "locked" in top[top.rindex("<", 0, top.index('id="tb-setup"')):top.index('id="tb-setup"')]
        assert "locked in RUN mode" in setup
    else:
        setup = top[top.rindex("<a", 0, top.index('id="tb-setup"')):]
        setup = setup[:setup.index("</a>")]
        assert ('href="/programs"' if ROLES.index(role) >= 2 else 'href="/cameras"') in setup


def test_setup_is_lit_on_setup_pages_and_run_on_the_run_page(app) -> None:
    c = client_as(app, "engineer")
    top = top_of(c.get("/programs").text)
    assert re.search(r'class="tb-modebtn m-setup on" id="tb-setup"', top) and 'class="tb-modebtn m-run" id="tb-run"' in top
    top = top_of(c.get("/results").text)
    assert 'class="tb-modebtn m-run" id="tb-run"' in top and 'class="tb-modebtn m-setup" id="tb-setup"' in top


def test_shell_js_shows_no_numbers_counter_and_setup_target() -> None:
    shell = src("js/shell.js")
    top = between(shell, "export function renderTopbar(st)", "\n}\n")
    assert '$("tb-pnum").textContent = p ? progNo(p.number) : "No.---";' in top
    assert 'ts.programs.map((e) => progNo(e.number)).join(" / ")' in top               # IDENTIFY set in 3 digits too
    assert "renderMeter(st);" in top and "setSetupHref(p);" in top
    common = src("js/common.js")
    meter = between(common, "export function triggerCount(st) {", "\n}\n")            # one counter for top bar and Run
    assert "[st.counters, st.test_counters]" in meter                                  # every trigger, not only production
    assert "triggerCount(st)" in shell and "triggerCount(st)" in src("js/page-run.js")
    href = between(shell, "function setSetupHref(p) {", "\n}\n")
    assert '"/programs/" + p.number + "/studio"' in href and 'can("engineer")' in href
    assert '$("tb-ms").textContent = fmtNum(ms, 0) + " ms";' in between(shell, "function setCycle(ms) {", "\n}\n")


def test_common_pad3_and_prog_no() -> None:
    common = src("js/common.js")
    assert "export function pad3(n) {" in common and 'export const progNo = (n) => "No." + pad3(n);' in common


# ------------------------------------------------------------------------------------------------ keypad
def test_keypad_uses_the_existing_trial_endpoint_and_locks_lower_roles() -> None:
    shell = src("js/shell.js")
    kp = between(shell, "function openKeypad() {", "\nwindow.clcvKeypad")
    assert kp.count('api("POST", "/api/station/trial", { number: c.number, revision: c.revision })') == 1
    assert 'api("GET", "/api/programs", undefined, { quiet: true })' in kp
    assert 'window.dispatchEvent(new CustomEvent("clcv:status", { detail: st }));' in kp     # the Run page follows at once
    assert 'e.key === "Enter"' in kp and 'e.key === "Backspace"' in kp                         # hardware keyboard too
    assert 'if ($("tb-pnum").dataset.canSwitch === "1") $("tb-pnum").addEventListener("click", () => openKeypad());' in shell
    assert 'else lockButton($("tb-pnum"), "engineer", PICK_WHY);' in shell


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_keypad_entry_and_check(tmp_path: Path) -> None:
    shell = src("js/shell.js")
    code = shell[shell.index("export function keypadCheck("):shell.index("function openKeypad() {")].replace("export function", "function")
    progs = {"items": [
        {"number": 12, "revision": 3, "name": "Arch liner black", "state": "draft", "tools": 6},
        {"number": 118, "revision": 3, "name": "RH long", "state": "verified", "tools": 7},
        {"number": 7, "revision": 1, "name": "Old", "state": "retired", "tools": 4},
        {"number": 8, "revision": 1, "name": "Empty", "state": "draft", "tools": 0}]}
    test = {"mode": "test", "active_program": {"number": 118, "revision": 3}}
    harness = ("const pad3 = (n) => String(Number(n)).padStart(3, '0');\nconst progNo = (n) => 'No.' + pad3(n);\n" + code +
               "\nconst L = " + json.dumps(progs) + ";\nconst T = " + json.dumps(test) + ";\n"
               "let d = ''; const typed = [];\nfor (const k of ['1', '2', '3', '4', 'BS', 'C', '0', '1', '2', 'x']) { d = keypadType(d, k); typed.push(d); }\n"
               "const c = (s, st) => { const r = keypadCheck(s, L, st); return [r.ok, r.text]; };\n"
               "console.log(JSON.stringify({ typed, empty: c('', T), none: c('999', T), draft: c('12', T), same: c('118', T),"
               " retired: c('7', T), notools: c('8', T), prod: c('12', { mode: 'production' }), busy: c('12', { mode: 'test', busy: true }),"
               " loading: keypadCheck('12', null, T).ok, pick: keypadCheck('12', L, T).revision }));\n")
    script = tmp_path / "kp.mjs"
    script.write_text(harness, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["typed"] == ["1", "12", "123", "234", "23", "", "0", "1", "12", "12"]          # digits shift in from the right
    assert out["empty"][0] is False and "000-999" in out["empty"][1]
    assert out["none"] == [False, "There is no program No.999 on this station."]
    assert out["draft"][0] is True and out["draft"][1].startswith("No.012 rev 3  Arch liner black.") and "Test mode" in out["draft"][1]
    assert out["same"][0] is False and "already on the station" in out["same"][1]
    assert out["retired"][0] is False and "retired" in out["retired"][1]
    assert out["notools"][0] is False and "no tools" in out["notools"][1]
    assert out["prod"][0] is False and "Production mode" in out["prod"][1]                 # as the Run-page picker
    assert out["busy"][0] is False and out["loading"] is False and out["pick"] == 3         # latest revision


# ------------------------------------------------------------------------------------------------ RUN-mode lock
@pytest.mark.parametrize("path", SETUP_PAGES)
def test_operator_sees_the_lock_screen_on_setup_pages(app, path: str) -> None:
    html = client_as(app, "operator").get(path).text
    assert 'data-locked="run-mode"' in html
    lock = between(html, '<section class="lock-screen"', "</section>")
    assert ">Sign in as Technician</button>" in lock and 'href="/run"' in lock and 'href="/results"' in lock
    assert '<script type="module" src="/static/js/shell.js"></script>' in html               # the shell still runs


@pytest.mark.parametrize("path", RUN_PAGES)
def test_operator_keeps_the_run_screen_and_the_image_history(app, path: str) -> None:
    html = client_as(app, "operator").get(path).text
    assert "data-locked" not in html and 'id="lock-screen"' not in html


@pytest.mark.parametrize("role", ROLES[1:])
def test_higher_roles_are_never_locked(app, role: str) -> None:
    html = client_as(app, role).get("/programs").text
    assert "data-locked" not in html and 'id="lock-screen"' not in html and 'class="nav-runmode"' not in html


def test_operator_menu_collapses_to_run_essentials(app) -> None:
    html = client_as(app, "operator").get("/run").text
    nav = between(html, '<nav class="nav"', "</nav>")
    marked = re.findall(r'<a href="(/[a-z]+)"[^>]*data-run="1"', nav)
    assert marked == ["/run", "/results"]
    assert 'title="Image history"' in nav and 'id="nav-signin"' in nav
    css = src("css/shell.css")
    assert 'body[data-role="operator"] .nav a:not([data-run]) { display: none; }' in css
    assert "body[data-locked] .main > :not(.lock-screen) { display: none !important; }" in css
    shell = src("js/shell.js")
    assert 'lockButton($("tb-setup"), "technician", SETUP_WHY);' in shell
    assert 'signIn("technician", "This setup screen needs a Technician or above.")' in shell


# ------------------------------------------------------------------------------------------------ kiosk
def test_kiosk_is_applied_before_paint_and_left_by_sign_in(app) -> None:
    html = client_as(app, "operator").get("/run").text
    head = between(html, "<head>", "</head>")
    kiosk = head.index('s.getItem("clcv_kiosk") === "1"')
    assert kiosk < head.index('href="/static/css/base.css"')
    assert 'if (location.pathname !== "/run") location.replace("/run");' in head
    assert 'id="kiosk-exit"' in html and 'id="tb-kiosk"' in html
    css = src("css/shell.css")
    assert "html[data-kiosk] { --top-h: 0px; --status-h: 0px; --nav-w: 0px; }" in css
    assert "html[data-kiosk] .topbar, html[data-kiosk] .nav, html[data-kiosk] .statusbar" in css
    shell = src("js/shell.js")
    exit_ = between(shell, '$("kiosk-exit").addEventListener("click", () => {', "\n});")
    assert 'signIn("technician", "Leaving the kiosk screen needs a Technician or above.")' in exit_
    after = between(shell, "(function kioskAfterSignIn() {", "})();")
    assert 'if (can("technician")) { setKiosk(false);' in after                           # an operator sign-in keeps it


# ------------------------------------------------------------------------------------------------ palette
def test_vision_controller_palette_tokens_in_both_themes() -> None:
    css = src("css/base.css")
    root = between(css, ":root {", "\n}")
    light = between(css, 'html[data-theme="light"] {', "\n}")
    for name in ("--bar", "--bar-2", "--bar-line", "--bar-text"):
        assert re.search(re.escape(name) + r":\s", root) and re.search(re.escape(name) + r":\s", light), name
    assert "--warn: #ffcc00;" in root and "--ok: #1fd65f;" in root and "--ng: #ff3b30;" in root
    assert "color: var(--bar-text); background: var(--bar);" in between(css, "table.t th {", "}")


def _hex_outside_variables(css: str) -> list[str]:
    body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    body = re.sub(r"--[\w-]+\s*:[^;]*;", "", body)
    return re.findall(r"#[0-9a-fA-F]{3,8}\b", body)


def test_history_css_uses_tokens_only() -> None:
    assert _hex_outside_variables(src("css/history.css")) == []
    assert not re.search(r"rgba?\(", src("css/history.css"))


# ------------------------------------------------------------------------------------------------ image history
def test_results_page_is_the_image_history(app) -> None:
    html = client_as(app, "engineer").get("/results").text
    assert "<title>Image history - Creative Liquid Coatings Vision System</title>" in html
    assert '<link rel="stylesheet" href="/static/css/history.css">' in html and "<h1>Image history</h1>" in html
    assert client_as(app, "engineer").get("/static/css/history.css").status_code == 200


def test_history_uses_existing_read_only_endpoints() -> None:
    js = src("js/page-results.js")
    assert not re.search(r'api\("(POST|PUT|DELETE|PATCH)"', js)                            # read-only page
    assert 'api("GET", "/api/results?" + query(true).toString()' in js
    assert '"/api/results/" + r.id + "/thumb/" + encodeURIComponent(role) + ".jpg?w=360"' in js and 'loading: "lazy"' in js   # small thumbnails (lead)
    assert 'api("GET", "/api/results/" + r.id, undefined, { quiet: true })' in js
    assert 'import { zoomViewer } from "/static/js/overlay.js";' in js
    assert 'e.key === "ArrowLeft"' in js and 'e.key === "ArrowRight"' in js
    assert 'download: base + ".png"' in js and 'download: base + "-overlay.jpg"' in js
    assert 'JUDGE = [["", "All"], ["NOT_OK", "NG only"], ["OK", "OK only"]]' in js
    for name in ('name: "program"', 'name: "since"', 'name: "until"', 'name: "q"', 'select("flag"'):
        assert name in js, name
    assert 'mount("page-actions", el("a", { class: "btn", id: "csv"' in js                     # CSV export kept


def test_results_api_filters_the_history_uses(app) -> None:
    c = client_as(app, "operator")
    ng = c.get("/api/results", params={"total": "NG", "limit": 48}).json()["items"]
    ok = c.get("/api/results", params={"total": "OK", "limit": 48}).json()["items"]
    assert ng and all(r["total_name"] == "NG" for r in ng)
    assert ok and all(r["total_name"] == "OK" for r in ok)
    assert c.get("/api/results", params={"since": "2099-01-01T00:00"}).json()["items"] == []
    first = c.get("/api/results", params={"limit": 1}).json()["items"][0]
    assert first["roles"] and c.get("/api/results/%d/overlay/%s.jpg" % (first["id"], first["roles"][0])).status_code == 200
    detail = c.get("/api/results/%d" % first["id"]).json()
    assert detail["images"][0]["image_url"].endswith(".png") and detail["tools"]


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_history_helpers(tmp_path: Path) -> None:
    js = src("js/page-results.js")
    code = between(js, "// ------------------------------------------------------------------------------------------------ pure helpers",
                   "// ------------------------------------------------------------------------------------------------ end of pure helpers")
    rows = [{"id": 10042, "part_seq": 4511, "program_number": 117, "first_fail": "clip1", "total_name": "NG", "source": "trigger"},
            {"id": 10041, "part_seq": 4510, "program_number": 117, "first_fail": None, "total_name": "OK", "source": "plc"},
            {"id": 9, "part_seq": 1, "program_number": 5, "first_fail": None, "total_name": "NOT_EVALUATED", "source": "trigger",
             "code": "26241A63034581AW000039"}]
    harness = ("const fmtNum = (v) => Number(v).toFixed(2);\nconst progNo = (n) => 'No.' + String(n).padStart(3, '0');\n"
               "const limitsText = (c) => c.lo + ' .. ' + c.hi;\n" + code +
               "\nconst R = " + json.dumps(rows) + ";\nconst m = (q) => R.filter((r) => matchText(r, q)).map((r) => r.id);\n"
               "console.log(JSON.stringify({ all: m(''), clip: m('clip1'), no: m('no.117'), two: m('ng 4511'), code: m('034581aw'), part: m('part 4510'),"
               " frames: ['OK', 'NG', 'NOT_EVALUATED', 'TEST', 'CHALLENGE_FAIL'].map(frameClass), short: shortTotal('NOT_EVALUATED'),"
               " steps: [stepIndex(0, -1, 48, true, 0), stepIndex(0, -1, 48, true, 48), stepIndex(47, 1, 48, true, 0), stepIndex(47, 1, 48, false, 0), stepIndex(3, 1, 48, false, 0)],"
               " tv: [toolValue({ checks: [{ name: 'a', value: 140, unit: 'px', lo: 1800, hi: 4200, valid: true, ok: false }] }),"
               " toolValue({ checks: [], values: { text: 'ABC123', n: 2 } }), toolValue({ checks: [], values: {}, message: 'Not executed' })] }));\n")
    script = tmp_path / "hist.mjs"
    script.write_text(harness, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["all"] == [10042, 10041, 9] and out["clip"] == [10042] and out["no"] == [10042, 10041]
    assert out["two"] == [10042] and out["code"] == [9] and out["part"] == [10041]
    assert out["frames"] == ["ok", "ng", "ne", "warn", "ng"] and out["short"] == "NOT EVAL"
    assert out["steps"] == [{"page": 0, "index": 0}, {"page": -1, "index": -1}, {"page": 1, "index": 0},
                            {"page": 0, "index": 47}, {"page": 0, "index": 4}]
    assert out["tv"] == [{"value": "140.00 px", "limits": "1800 .. 4200"}, {"value": "ABC123", "limits": ""},
                         {"value": "Not executed", "limits": ""}]


# ------------------------------------------------------------------------------------------------ hygiene
@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("rel", CHANGED_JS)
def test_changed_modules_parse(rel: str, tmp_path: Path) -> None:
    copy = tmp_path / (Path(rel).stem + ".mjs")
    copy.write_text(src(rel), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def test_no_template_literals_console_logs_or_vendor_names() -> None:
    for rel in CHANGED_JS:
        text = src(rel)
        assert "\x60" not in text and not re.search(r"\bconsole\.log\(", text), rel
    visible = src("js/shell.js") + src("js/page-results.js") + src("css/history.css") + (TEMPLATES / "shell.html").read_text(encoding="utf-8") \
        + (TEMPLATES / "results.html").read_text(encoding="utf-8")
    assert "keyence" not in visible.lower()
