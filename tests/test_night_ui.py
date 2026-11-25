"""Night UI pass (2026-11-22, lane UI): quicker, clearer shop-floor screens without changing how parts are judged.

Casey: "the UI also sucks". The Run page gets a program picker in the sticky bar (engineers switch the trial program with
the existing POST /api/station/trial, lower roles see it read-only), long explanations move behind a "?" toggle, page
actions move into the page head, and a broken Insights program list is fixed. There is no JS engine in the venv, so most
checks are static; when node is on PATH the changed modules are syntax-checked and the picker's list logic is run.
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
JS = WEB / "static" / "js"
CSS = WEB / "static" / "css" / "shell.css"
CHANGED = ["ui.js", "page-run.js", "page-programs.js", "page-challenge.js", "page-insights.js", "page-library.js",
           "page-results.js", "page-setup.js", "page-cameras.js", "page-diagnostics.js"]
NODE = shutil.which("node")


def js(name: str) -> str:
    return (JS / name).read_text(encoding="utf-8")


def client_for(tmp_path: Path, role: str = "engineer") -> TestClient:
    client = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    client.cookies.set("clcv_user", quote(f"night.ui|{role}", safe=""))
    return client


# ------------------------------------------------------------------------------------------------ Run page picker
def test_run_bar_has_a_program_picker_that_starts_a_trial_with_the_existing_api() -> None:
    run = js("page-run.js")
    assert 'api("GET", "/api/programs"' in run                                   # the list the picker shows
    assert 'api("POST", "/api/station/trial", { number, revision })' in run       # the existing trial API, unchanged
    assert "const pick = programPicker(st, busy);" in run and 'slot.replaceChildren(pick)' in run   # night 2: own slot
    assert 'id="rb-pickslot"' in (WEB / "templates" / "run.html").read_text(encoding="utf-8")
    assert 'id: "rb-program"' in run and '"aria-label": "Program on the station"' in run
    assert 'p.state === "retired" || !(p.tools > 0)' in run                       # nothing that cannot run is offered


def test_picker_is_read_only_below_engineer_and_explains_why() -> None:
    run = js("page-run.js")
    body = run[run.index("function programPicker("):run.index("async function switchProgram(")]
    assert 'const eng = can("engineer");' in body
    assert 'sel.classList.add("locked");' in body and 'sel.setAttribute("aria-disabled", "true");' in body
    assert 'signIn("engineer")' in body                                           # click offers the switch-user dialog
    assert 'sel.addEventListener("change", () => switchProgram(sel));' in body    # only an engineer gets a live picker
    assert '"An inspection is running."' in body and 'st.mode !== "test"' in body  # disabled while busy / in Production
    assert "if (key === pickKey && pickNode) return pickNode;" in body              # live updates do not close an open list


def test_trigger_f5_and_sticky_bar_still_work() -> None:
    run = js("page-run.js")
    html = (WEB / "templates" / "run.html").read_text(encoding="utf-8")
    assert html.index('id="run-bar"') < html.index('id="run-judge"')          # night 2: top of the right column
    assert '<button class="btn primary big trigger" id="btn-trigger"' in html
    assert 'if (e.key !== "F5") return;' in run and 'document.getElementById("btn-trigger")' in run
    css = CSS.read_text(encoding="utf-8")
    bar = css[css.index(".run-bar {"):][:220]
    assert "position: sticky" in bar and "top: 0" in bar                       # sticks in the scrolling right column
    assert ".run-bar select.rb-pick" in css


def test_check_bars_fit_the_card_at_1366() -> None:
    css = CSS.read_text(encoding="utf-8")
    night = css[css.index("Night UI pass"):]
    assert ".trow { grid-template-columns: 96px minmax(0, 1.1fr) minmax(0, 1fr); }" in night
    assert ".trow .vbar { min-width: 40px; }" in night


# ------------------------------------------------------------------------------------------------ help toggle
def test_help_toggle_is_shared_and_closes_on_escape() -> None:
    ui = js("ui.js")
    assert "export function helpTip(label, ...content)" in ui and "export function helpTipRight(" in ui
    assert 'el("details", { class: "help" }' in ui
    assert 'if (e.key === "Escape")' in ui
    css = CSS.read_text(encoding="utf-8")
    assert "details.help .help-body { position: absolute;" in css                 # floats: never pushes the work down


@pytest.mark.parametrize("name,text", [
    ("page-challenge.js", "IATF 16949 clause 10.2.4 (error-proofing) requires"),
    ("page-programs.js", "Draft > verified > approved by Quality > active in production."),
    ("page-insights.js", "On each trigger, run every active program's locator"),
    ("page-setup.js", "Pictures are saved without compression in the library"),
    ("page-run.js", "Results are flagged TEST and never release a part."),
])
def test_long_explanations_sit_behind_the_help_toggle(name: str, text: str) -> None:
    src = js(name)
    at = src.index(text)
    opener = max(src.rfind("helpTip(", 0, at), src.rfind("helpTipRight(", 0, at))
    assert opener != -1, f"{name}: text is not inside a help toggle"
    assert src.count("(", opener, at) - src.count(")", opener, at) >= 1, f"{name}: help call closed before the text"


def test_challenge_reaction_plan_stays_visible_when_production_is_blocked() -> None:
    src = js("page-challenge.js")
    banner = src[src.index("Challenge required: production is blocked"):][:200]
    assert "s.reaction_plan" in banner


# ------------------------------------------------------------------------------------------------ page heads
def test_primary_actions_move_into_the_page_head() -> None:
    assert 'mount("page-actions", helpTipRight("How a program reaches production"' in js("page-programs.js")
    lib = js("page-library.js")
    assert 'mount("page-actions", cap, up);' in lib and '"Capture from camera"' in lib
    assert "captureForm(), uploadForm()" not in lib                                 # no longer at the bottom-left
    assert 'mount("page-actions", el("a", { class: "btn", id: "csv"' in js("page-results.js")


def test_camera_state_buttons_say_what_they_do() -> None:
    cams = js("page-cameras.js")
    assert 'button("Mark " + s,' in cams and 'button("> " + s,' not in cams


def test_insights_reads_the_program_list_the_api_returns(tmp_path: Path) -> None:
    src = js("page-insights.js")
    assert "progs.items || progs.programs" in src
    items = client_for(tmp_path).get("/api/programs").json()["items"]               # the shape the page now reads
    assert items and {"number", "revision", "name", "state", "tools", "active_revision"} <= set(items[0])


# ------------------------------------------------------------------------------------------------ server side
def test_pages_render_with_the_short_footer_and_its_help(tmp_path: Path) -> None:
    client = client_for(tmp_path, "technician")
    for path in ("/run", "/programs", "/library", "/results", "/challenge", "/insights", "/setup"):
        html = client.get(path).text
        assert "not authenticated" in html and 'class="help"' in html, path
        assert 'id="page-actions"' in html or path == "/run", path


def test_trial_api_the_picker_uses_needs_an_engineer(tmp_path: Path) -> None:
    calls: list[tuple[int, int, str]] = []
    ctx = build_fake_context(data_dir=tmp_path)
    ctx.station.set_trial = lambda number, revision, user: calls.append((number, revision, user))   # the fake has none
    client = TestClient(create_app(ctx, version="test"))
    client.cookies.set("clcv_user", quote("night.ui|technician", safe=""))
    denied = client.post("/api/station/trial", json={"number": 118, "revision": 3})
    assert denied.status_code >= 400 and denied.json()["error"] == "forbidden" and not calls
    client.cookies.set("clcv_user", quote("night.ui|engineer", safe=""))
    r = client.post("/api/station/trial", json={"number": 118, "revision": 3})
    assert r.status_code == 200, r.text
    assert calls == [(118, 3, "night.ui")] and "mode" in r.json()


# ------------------------------------------------------------------------------------------------ with node
@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("name", CHANGED)
def test_changed_modules_parse(name: str, tmp_path: Path) -> None:
    copy = tmp_path / (Path(name).stem + ".mjs")
    copy.write_text(js(name), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_picker_list_logic(tmp_path: Path) -> None:
    run = js("page-run.js")
    code = run[run.index("const progLabel = "):run.index("function programPicker(")]
    progs = {"items": [
        {"number": 117, "revision": 13, "name": "LH", "state": "draft", "tools": 7, "active": False, "active_revision": 12},
        {"number": 118, "revision": 3, "name": "RH", "state": "verified", "tools": 7, "active": False, "active_revision": None},
        {"number": 301, "revision": 4, "name": "old", "state": "retired", "tools": 7, "active": False, "active_revision": None},
        {"number": 400, "revision": 1, "name": "empty", "state": "draft", "tools": 0, "active": False, "active_revision": None}]}
    harness = ("let progs = " + json.dumps(progs) + ";\n" + code +
               "\nconst cur = { number: 117, revision: 12, name: 'LH', state: 'active' };"
               "\nconsole.log(JSON.stringify({ idle: pickChoices(cur, false).map((c) => c.number + ':' + c.revision + ':' + c.state),"
               " trial: pickChoices({ number: 118, revision: 3, name: 'RH', state: 'verified' }, true).map((c) => c.number + ':' + c.revision),"
               " label: progLabel(cur) }));\n")
    script = tmp_path / "pick.mjs"
    script.write_text(harness, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["idle"] == ["117:13:draft", "117:12:active", "118:3:verified"]     # retired and check-less programs left out
    assert out["trial"] == ["117:13", "118:3"]                                    # no stale "active" row during a trial
    assert out["label"] == "No.117 rev 12  LH  (active)"


def test_no_template_literals_in_changed_modules() -> None:
    for name in CHANGED:
        assert "\x60" not in js(name), name
    assert not re.search(r"\bconsole\.log\(", js("page-run.js"))


def test_the_programs_list_shows_a_trial_as_trial_not_as_active(tmp_path, monkeypatch):
    # During a set-up trial the station runs a draft; GET /api/programs marked it ACTIVE (night UI lane finding).
    from fastapi.testclient import TestClient
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    from clcvision.web.routes import programs as programs_route
    ctx = build_fake_context(data_dir=tmp_path)
    client = TestClient(create_app(ctx, version="test"))
    first = client.get("/api/programs").json()["items"][0]
    key = (first["number"], first["revision"])
    monkeypatch.setattr(programs_route, "active_program_key", lambda c: key)
    monkeypatch.setattr(ctx.station, "trial", lambda: {"number": key[0], "revision": key[1]}, raising=False)
    body = client.get("/api/programs").json()
    row = next(r for r in body["items"] if (r["number"], r["revision"]) == key)
    assert row["trial"] is True and body["trial"] == {"number": key[0], "revision": key[1]}
    assert row["active"] == (row["state"] == "active")           # 'active' means approved and activated again
    js = (Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "js" / "page-programs.js").read_text(encoding="utf-8")
    assert '"TRIAL")' in js
