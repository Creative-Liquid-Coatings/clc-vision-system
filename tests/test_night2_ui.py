"""Night 2 (2026-11-23, lane UI): the Creative Liquid Coatings Vision System looks and works like a Keyence controller.

Casey: "clean the UI - put a creative liquid coatings logo on the top left corner and call it Creative Liquid Coatings
Vision System ... closely match how Keyence is". The lane changes the shell (logo + wordmark, program, mode chip, station
lamp, clock, user, full screen, collapsible icon menu, status bar), the theme (dark industrial by default, light theme
for offices, remembered) and the Run screen (image hero with zoom/pan, judgement column, filmstrip), front end only.
There is no JS engine in the venv, so most checks are static; with node on PATH the changed modules are syntax-checked
and the pure Run-screen helpers are run. The browser behaviour (trigger, F5, picker, filmstrip, zoom) is proven over the
DevTools protocol in the lane report.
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
PRODUCT = "Creative Liquid Coatings Vision System"
SHARED_VARS = ["--bg", "--panel", "--panel-2", "--line", "--line-2", "--text", "--muted", "--faint", "--accent", "--accent-2",
               "--ok", "--ok-bg", "--ng", "--ng-bg", "--warn", "--warn-bg", "--fault", "--fault-bg", "--info", "--info-bg",
               "--idle", "--idle-bg", "--radius", "--shadow", "--font", "--mono", "--nav-w", "--top-h"]
CHANGED_JS = ["js/page-run.js", "js/overlay.js", "js/shell.js", "js/ui.js", "js/common.js"]
PAGES = {"/run": "Run", "/programs": "Programs", "/setup": "Set up a new part", "/cameras": "Cameras", "/results": "Image history",
         "/insights": "Insights", "/challenge": "Challenge parts", "/plc": "PLC / IO", "/diagnostics": "Diagnostics",
         "/library": "Image library", "/audit": "Audit trail"}


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def tpl(name: str) -> str:
    return (TEMPLATES / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> TestClient:
    c = TestClient(create_app(build_fake_context(data_dir=tmp_path_factory.mktemp("n2ui")), version="9.9.9-test"))
    c.cookies.set("clcv_user", quote("night2.ui|engineer", safe=""))
    return c


# ------------------------------------------------------------------------------------------------ branding
@pytest.mark.parametrize("path", sorted(PAGES))
def test_every_page_carries_the_product_name_logo_and_favicon(client: TestClient, path: str) -> None:
    html = client.get(path).text
    title = re.search(r"<title>(.*?)</title>", html, re.S).group(1).strip()
    assert title.endswith(" - " + PRODUCT), title                         # "<page> - Creative Liquid Coatings Vision System"
    assert "CLC Vision" not in title
    top = between(html, '<header class="topbar"', "</header>")
    brand = between(top, '<a class="brand"', "</a>")
    assert top.index('<a class="brand"') < top.index('id="tb-prog-wrap"')  # logo first: top left
    assert 'src="/static/img/clc-mark.png"' in brand and "clc-mark@2x.png 2x" in brand
    assert "<b>Creative Liquid Coatings</b><small>Vision System</small>" in brand
    assert '<link rel="icon" href="/static/img/favicon.png" type="image/png">' in html


def test_page_titles_use_the_page_name(client: TestClient) -> None:
    for path, name in PAGES.items():
        assert "<title>" + name + " - " + PRODUCT + "</title>" in client.get(path).text, path
    studio = client.get("/programs/117/studio").text
    assert re.search(r"<title>Program Studio - .+ - " + PRODUCT + "</title>", studio)
    missing = client.get("/no-such-page", headers={"accept": "text/html"})
    assert missing.status_code == 404 and "Page not found" in missing.text and 'class="err-page"' in missing.text


@pytest.mark.parametrize("asset", ["img/clc-mark.png", "img/clc-mark@2x.png", "img/favicon.png", "img/clc-logo.png"])
def test_logo_assets_are_served(client: TestClient, asset: str) -> None:
    r = client.get("/static/" + asset)
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"


# ------------------------------------------------------------------------------------------------ theme
def test_dark_theme_is_the_default_with_the_brief_colours_and_every_shared_variable() -> None:
    css = src("css/base.css")
    root = between(css, ":root {", "\n}")
    # Keyence pass (2026-11-25): the vision-controller palette - charcoal, white text, strong green / red, yellow warning
    for name, value in (("--bg", "#181b1f"), ("--panel", "#23272d"), ("--panel-2", "#2b3037"), ("--line", "#444b55"),
                        ("--text", "#f4f6f8"), ("--muted", "#a9b3bd"), ("--accent", "#3b8fe8"), ("--ok", "#1fd65f"),
                        ("--ng", "#ff3b30"), ("--warn", "#ffcc00")):
        assert name + ": " + value + ";" in root, name
    for name in SHARED_VARS:                                               # the contract the other lanes build on
        assert re.search(re.escape(name) + r":\s", root), name
    assert "color-scheme: dark;" in root
    light = between(css, 'html[data-theme="light"] {', "\n}")
    assert "color-scheme: light;" in light
    for name in ("--bg", "--panel", "--panel-2", "--line", "--line-2", "--text", "--muted", "--faint", "--accent", "--ok",
                 "--ok-bg", "--ng", "--ng-bg", "--warn", "--warn-bg", "--fault", "--fault-bg", "--info", "--info-bg", "--idle", "--idle-bg"):
        assert re.search(re.escape(name) + r":\s", light), name
    assert ".tile.ok { background: var(--ok-tile); }" in css and "--tile-text: #ffffff;" in root   # white on green / red


def _hex_outside_variables(css: str) -> list[str]:
    body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    body = re.sub(r"--[\w-]+\s*:[^;]*;", "", body)                       # variable definitions may hold colours
    return re.findall(r"#[0-9a-fA-F]{3,8}\b", body)


@pytest.mark.parametrize("rel", ["css/base.css", "css/shell.css", "studio/studio.css"])
def test_component_css_uses_the_tokens_not_hard_coded_colours(rel: str) -> None:
    # Allowed: white / black text and strokes on coloured or image surfaces, the dark text of the amber TEST chip and
    # the orange set-up rectangle drawn over a camera image.
    allowed = {"#fff", "#ffffff", "#000", "#1b1200", "#f97316", "#4cc36b", "#ff5a5a", "#c792ea", "#8a949d", "#6fb3ff", "#c9d3dc",
               "#ffb300", "#7fc8ff", "#1f5fa8", "#cfe3ff", "#ffe082", "#8d6e00", "#ffb3b3", "#b9f2c9"}   # Studio canvas strokes
    bad = [h for h in _hex_outside_variables(src(rel)) if h.lower() not in allowed]
    assert not bad, rel + ": " + ", ".join(bad)


def test_tabular_numerals_and_large_touch_targets() -> None:
    base = src("css/base.css")
    assert ".num, .mono, .counter .n, table.t td.num, .badge, .tnum { font-variant-numeric: tabular-nums; }" in base
    assert re.search(r"\.btn \{[^}]*min-height: 40px", base)
    assert re.search(r"\.btn\.big \{[^}]*min-height: 52px", base)
    shell = src("css/shell.css")
    assert re.search(r"\.nav a \{[^}]*min-height: 44px", base)
    assert re.search(r"\.run-bar \.btn\.trigger \{ flex: 1 1 auto; min-height: 64px", shell)
    assert re.search(r"\.ck \{[^}]*min-height: 40px", shell)


def test_light_theme_toggle_is_remembered_and_applied_before_paint() -> None:
    html = tpl("shell.html")
    head = between(html, "<head>", "</head>")
    script = head.index('s.getItem("clcv_theme") === "light" ? "light" : "dark"')
    assert script < head.index('href="/static/css/base.css"')              # no flash of the wrong theme
    assert '<html lang="en" data-theme="dark">' in html                    # dark by default
    assert 'id="tb-theme"' in html
    shell = src("js/shell.js")
    fn = between(shell, "export function setTheme(theme)", "\n}\n")
    assert 'docEl.setAttribute("data-theme", t);' in fn and 'store("clcv_theme", t);' in fn
    assert '$("tb-theme").addEventListener("click", () => setTheme(' in shell


# ------------------------------------------------------------------------------------------------ shell
def test_top_bar_has_program_mode_lamp_clock_user_and_full_screen(client: TestClient) -> None:
    html = client.get("/run").text
    top = between(html, '<header class="topbar"', "</header>")
    order = [top.index(x) for x in ('class="brand"', 'id="tb-pnum"', 'id="tb-mode"', 'id="tb-state"', 'id="tb-clock"',
                                    'id="tb-theme"', 'id="tb-full"', 'id="tb-usermenu"')]
    assert order == sorted(order)
    assert 'id="tb-name"' in top and 'value="night2.ui"' in top and 'id="tb-role"' in top   # the user switch still works
    shell = src("js/shell.js")
    mode = between(shell, "function setMode(mode)", "\n}\n")
    assert '"m-prod"' in mode and '"m-test"' in mode                       # PRODUCTION green, TEST amber
    css = src("css/shell.css")
    assert ".chip-mode.m-test { background: var(--chip-test);" in css and "--chip-test: #f59e0b;" in css
    assert ".chip-mode.m-prod { background: var(--chip-prod);" in css and "--chip-prod: #16a34a;" in css
    lamp = between(shell, "export function renderTopbar(st)", "\n}\n")
    assert 'if (state === "NOT_READY") cls = "s-ng";' in lamp and 'state = "BUSY"; cls = "s-info";' in lamp
    assert "renderTopbar.hold = setTimeout(show, 1500)" in lamp            # a PLC cycle does not flicker the lamp
    assert "setInterval(clock, 1000);" in shell
    assert "docEl.requestFullscreen()" in shell and "document.exitFullscreen()" in shell


def test_navigation_has_icons_and_collapses(client: TestClient) -> None:
    html = client.get("/programs").text
    nav = between(html, '<nav class="nav"', "</nav>")
    links = re.findall(r"<a href=\"(/[a-z]+)\"[^>]*><svg class=\"ni\" viewBox=\"0 0 24 24\" aria-hidden=\"true\"><path d=\"[^\"]+\"/></svg>([^<]+)</a>", nav)
    assert [x[1] for x in links] == ["Run", "Programs", "New part", "Inspect", "Cameras", "Results", "Insights", "Reports", "Challenge",
                                     "PLC / IO", "Diagnostics", "Health", "Library", "Drawings", "Audit"]
    assert 'class="active" aria-current="page"><svg' in nav and 'id="nav-collapse"' in nav
    assert 's.getItem("clcv_nav") === "collapsed"' in html
    shell = src("js/shell.js")
    assert 'store("clcv_nav", collapsed ? "collapsed" : null);' in shell
    assert 'html[data-nav="collapsed"] { --nav-w: var(--nav-w-collapsed); }' in src("css/shell.css")


def test_top_bar_follows_the_status_the_run_page_received() -> None:
    assert 'window.addEventListener("clcv:station", (e) => { if (e.detail) { window.clcvStatus = e.detail; renderTopbar(e.detail); } });' in src("js/shell.js")
    run = src("js/page-run.js")
    assert run.count('window.dispatchEvent(new CustomEvent("clcv:station", { detail: ') == 3     # load, trial, mode


def test_status_bar_shows_camera_trigger_cycle_and_version(client: TestClient) -> None:
    html = client.get("/results").text
    bar = between(html, '<footer class="statusbar"', "</footer>")
    for x in ('id="sb-cam-text"', 'id="sb-trigger-text"', 'id="sb-cycle-text"', "Station station-1", "Vision System 9.9.9-test",
              "not authenticated", 'class="help"'):
        assert x in bar, x
    shell = src("js/shell.js")
    assert 'api("GET", "/api/cameras", undefined, { quiet: true })' in shell
    assert '(mode === "production" ? "PLC" : mode === "test" ? "Software (F5) + PLC" : "-")' in shell
    assert 'window.addEventListener("clcv:image-size"' in shell and 'window.addEventListener("clcv:cycle"' in shell
    assert ".statusbar { position: fixed; left: 0; right: 0; bottom: 0; height: var(--status-h);" in src("css/shell.css")


def test_studio_and_main_leave_room_for_the_status_bar() -> None:
    assert "height: calc(100vh - var(--top-h) - var(--status-h) - 32px)" in src("studio/studio.css")
    assert ".main { padding-bottom: calc(var(--status-h) + 16px); }" in src("css/shell.css")
    assert "bottom: var(--status-h);" in between(src("css/base.css"), ".nav {", "}")


# ------------------------------------------------------------------------------------------------ Run screen layout
def test_run_screen_is_image_hero_with_judgement_column_and_filmstrip(client: TestClient) -> None:
    html = client.get("/run").text
    root = between(html, '<div id="root" class="page-run">', "</aside>")
    assert root.index('class="run-view"') < root.index('class="run-side"')     # image left, judgement right
    view = between(root, 'class="run-view"', "</section>")
    assert view.index('id="rv-stage"') < view.index('id="filmstrip"')          # filmstrip under the image
    side = root[root.index('class="run-side"'):]
    trig = side.index('id="btn-trigger"')
    assert trig < side.index('<div id="rb-extras" class="rb-extras"></div>') < side.index('id="rb-pickslot"') < side.index('id="run-judge"')
    for part in ('id="run-firstfail"', 'id="run-checks"', 'id="run-counters"'):
        assert part in side
    css = src("css/shell.css")
    assert ".page-run { display: grid; grid-template-columns: minmax(0, 1fr) clamp(360px, 29vw, 500px);" in css
    assert 'body[data-page="run"] .main { height: calc(100vh - var(--top-h));' in css


def test_run_page_updates_parts_instead_of_re_rendering_everything() -> None:
    run = src("js/page-run.js")
    assert "mount(root," not in run                                         # never the whole page
    assert "function changed(part, key) {" in run
    body = between(run, "function render() {", "\n}\n")
    for part in ("updateBar(", "updateBanners(", "updateJudge(", "updateFirstFail(", "updateChecks(", "updateCounters(",
                 "updateViewer(", "updateViewBar(", "updateFilm("):
        assert part in body, part
    viewer = between(run, "function updateViewer(st, r) {", "\n}\n")
    assert 'if (!changed("viewer", r.id + "/" + role)) return;' in viewer   # the image only when the result changes
    assert "viewer.show(img.image_url, r.tools, role)" in viewer
    film = between(run, "function updateFilm(recent) {", "\n}\n")
    assert "let n = filmNodes.get(r.id);" in film and "if (!same) strip.replaceChildren(...nodes);" in film
    item = between(run, "function filmItem(r) {", "\n}\n")
    assert '"/api/results/" + r.id + "/overlay/"' in item and 'loading: "lazy"' in item
    trig = between(run, "function updateTrigger(st, busy) {", "\n}\n")
    assert 'if (!changed("trigger", [busy, why].join("|"))) return;' in trig   # same element, updated in place
    assert 'onLive("status", (st) => { status = st; if (data) { data.status = st; render(); } });' in run


def test_trigger_f5_picker_and_extras_contracts_are_kept() -> None:
    run = src("js/page-run.js")
    assert 'if (e.key !== "F5") return;' in run
    trig = between(run, "function updateTrigger(st, busy) {", "\n}\n")
    assert 'if (!tech) lockButton(b, "technician", needRole("technician"));' in trig
    assert 'b.addEventListener("click", () => { if (!b.disabled && tech) doTrigger(b); });' in trig
    assert 'st.mode !== "test" ? "The software trigger works in Test mode; in Production mode the PLC triggers."' in trig
    assert 'api("POST", "/api/station/trigger", { test: false })' in run
    assert run.count('api("POST", "/api/station/trial"') == 1
    assert 'window.dispatchEvent(new CustomEvent("clcv:run-ready"));' in run
    assert '$("rb-extras")' not in run and 'getElementById("rb-extras")' not in run   # the slot is the lead's: never rebuilt here


def test_filmstrip_click_shows_a_result_without_touching_the_station() -> None:
    run = src("js/page-run.js")
    hist = between(run, "async function showHistory(id) {", "\n}\n")
    assert 'api("GET", "/api/results/" + id)' in hist and "POST" not in hist
    assert 'view = "hist"; hist = r;' in hist and "if (histWant !== id) return;" in hist
    bar = between(run, "function updateViewBar(st, r) {", "\n}\n")
    assert '"Back to live"' in bar and "backToLive()" in bar
    res = between(run, 'onLive("result", () => {', "\n});")
    assert 'if (view === "hist") newWhileHist = true;' in res                # a new part does not yank the view


def test_check_list_click_highlights_the_tool_on_the_image() -> None:
    run = src("js/page-run.js")
    row = between(run, "function checkRow(t) {", "\n}\n")
    assert "selectTool(selTool === t.tool_id ? null : t.tool_id, t.camera_role)" in row
    assert 'row.addEventListener("mouseenter", () => viewer.highlight(t.tool_id));' in row
    assert "vbar(c)" in row and "statusClass(t.status_name)" in row
    sel = between(run, "function selectTool(id, toolRole) {", "\n}\n")
    assert "viewer.highlight(selTool);" in sel and "role = toolRole" in sel


def test_live_view_uses_the_cameras_endpoint_only_in_test_mode() -> None:
    run = src("js/page-run.js")
    live = between(run, "async function startLive() {", "\n}\n")
    assert '"/api/cameras/live/" + encodeURIComponent(serial) + ".jpg?w=1280&t="' in live
    assert "running || (status && status.busy)" in live                    # paused while a part is inspected
    why = between(run, "function liveWhy(st) {", "\n}\n")
    assert 'if (st.mode !== "test")' in why and 'needRole("technician")' in why


def test_zoom_viewer_wheel_drag_double_click_and_no_blank_frames() -> None:
    ov = src("js/overlay.js")
    zv = ov[ov.index("export function zoomViewer("):]
    assert 'node.addEventListener("wheel",' in zv and "{ passive: false }" in zv
    assert 'node.addEventListener("pointerdown",' in zv and "node.setPointerCapture(e.pointerId);" in zv
    assert 'node.addEventListener("dblclick", (e) => { e.preventDefault(); fit(); });' in zv
    assert "new ResizeObserver(" in zv
    assert "await pre.decode();" in zv and "canvas.replaceChild(pre, img);" in zv
    assert 'canvas.style.width = nat.w * s + "px";' in zv                    # sized, not CSS-scaled: crisp overlays
    assert "if (!same || fitMode) fit(); else apply();" in zv                # zoom kept between parts


def test_run_screen_has_counters_yield_reasons_and_cycle_average() -> None:
    run = src("js/page-run.js")
    cnt = between(run, "function updateCounters(st) {", "\n}\n")
    for x in ('counter("Total"', 'counter("OK"', 'counter("NG"', 'counter("Yield"', '"Cycle last"', '"Average"', '"NG reasons"'):
        assert x in cnt, x
    assert 'if (!changed("counters", JSON.stringify([test, c, cyc, why]))) return;' in cnt


# ------------------------------------------------------------------------------------------------ with node
@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("rel", CHANGED_JS)
def test_changed_modules_parse(rel: str, tmp_path: Path) -> None:
    copy = tmp_path / (Path(rel).stem + ".mjs")
    copy.write_text(src(rel), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_counter_helpers_compute_cycle_average_and_top_reasons(tmp_path: Path) -> None:
    run = src("js/page-run.js")
    code = run[run.index("// Results of the current kind"):run.index("function updateCounters(st) {")]
    assert "function countRecent(list) {" in code
    recent = [
        {"id": 6, "total_name": "NG", "first_fail": "clip1", "cycle_ms": 150, "is_test": True, "challenge_part": None},
        {"id": 5, "total_name": "OK", "first_fail": None, "cycle_ms": 130, "is_test": True, "challenge_part": None},
        {"id": 4, "total_name": "NG", "first_fail": "clip1", "cycle_ms": 140, "is_test": True, "challenge_part": None},
        {"id": 3, "total_name": "NOT_EVALUATED", "first_fail": None, "cycle_ms": None, "is_test": True, "challenge_part": None},
        {"id": 2, "total_name": "NG", "first_fail": "edge", "cycle_ms": 120, "is_test": True, "challenge_part": None},
        {"id": 1, "total_name": "NG", "first_fail": "clip1", "cycle_ms": 999, "is_test": False, "challenge_part": None}]
    harness = ("const has = (v) => v !== null && v !== undefined;\nlet hist = null;\n"
               "let data = " + json.dumps({"recent": recent, "result": {"tools": [{"tool_id": "clip1", "name": "Clip 1 seated"}]}}) + ";\n"
               + code +
               "\nconsole.log(JSON.stringify({ cyc: cycleNow({}, true), prod: cycleNow({}, false), why: ngReasons(true), cnt: countRecent(sameKind(true)) }));\n")
    script = tmp_path / "cnt.mjs"
    script.write_text(harness, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["cyc"] == {"last": 150, "avg": 135, "n": 4}                   # TEST results only in Test mode
    assert out["prod"] == {"last": 999, "avg": 999, "n": 1}
    assert out["why"] == {"n": 5, "top": [["Clip 1 seated", 2], ["NOT EVALUATED", 1], ["edge", 1]]}
    cnt = out["cnt"]                                                         # Test mode without station test counters
    assert {k: cnt[k] for k in ("total", "ok", "ng", "not_evaluated", "yield_pct")} == {"total": 5, "ok": 1, "ng": 3, "not_evaluated": 1, "yield_pct": 20}


def test_no_template_literals_or_console_logs_in_changed_modules() -> None:
    for rel in CHANGED_JS:
        assert "\x60" not in src(rel), rel
    assert not re.search(r"\bconsole\.log\(", src("js/page-run.js") + src("js/shell.js") + src("js/overlay.js"))


@pytest.mark.parametrize("role", ["operator", "technician", "engineer", "quality", "admin"])
def test_run_page_renders_for_every_role(tmp_path: Path, role: str) -> None:
    c = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    c.cookies.set("clcv_user", quote("n2|" + role, safe=""))
    r = c.get("/run")
    assert r.status_code == 200 and 'data-role="' + role + '"' in r.text and 'id="btn-trigger"' in r.text
    assert c.get("/api/run").status_code == 200
