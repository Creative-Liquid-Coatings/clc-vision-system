"""controller-style pass, lane SETUP (2026-11-25): Program Studio as a setting navigator, controller-style program list, /setup
in the navigator look.

1. Studio: a step bar (1 Image capture .. 6 Test run) that only navigates (no lock), the left tool list T001... with type
   icons, the right tool settings in tabs Region | Detection | Judgement | Output, the add-tool palette grouped by
   category, the judgement table and the test run over stored pictures. Every Studio function keeps its element.
2. The T number is the PLC check number (plc/export.py check_map, engine reason code = check x 100 + reason).
3. Programs: No.000 numbers, one state cell, last change; the night-2 main action + More menu is kept.
4. /setup: the same 6-step logic, now with a one-line state per step.
The venv has no JS engine: the checks are static; with node on PATH the new modules are syntax-checked.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "clcvision" / "web"
STATIC = WEB / "static"
NODE = shutil.which("node")
NEW_JS = ["studio/icons.js", "studio/navigator.js", "studio/tools.js", "studio/studio.js", "studio/canvas.js", "studio/store.js",
          "js/page-programs.js", "js/page-setup.js"]


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def tpl(name: str) -> str:
    return (WEB / "templates" / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i + len(start))]


def client_for(tmp_path: Path, role: str = "engineer") -> TestClient:
    client = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    client.cookies.set("clcv_user", quote(f"nav.setup|{role}", safe=""))
    return client


# ------------------------------------------------------------------------------------------------ 1. Studio layout
def test_studio_template_has_the_navigator_and_keeps_every_function() -> None:
    html = tpl("studio.html")
    for needed in ('id="st-steps"', 'id="st-steppanel"', 'id="st-judge"', 'id="st-testrun"', 'data-tab="tools"', 'id="st-tools"',
                   'id="tab-library"', 'id="tab-regression"', 'id="reg-count"', 'id="st-viewport"', 'id="st-canvasbar"',
                   'id="st-results"', 'id="st-props"', 'id="st-banners"', 'id="rv-rev"', 'id="rv-number"', 'id="rv-dirty"'):
        assert needed in html, needed
    for btn in ("btn-autodetect", "btn-settings", "btn-undo", "btn-redo", "btn-save", "btn-verify", "btn-approve", "btn-activate", "btn-diff"):
        assert f'id="{btn}"' in html, btn                                      # save / verify / approve / activate / diff / teach paths
    # the tool list sits on the left, the settings on the right, the image in the centre
    left, centre, right = html.index('class="st-left'), html.index('class="st-centre"'), html.index('class="st-right"')
    assert left < html.index('id="st-tools"') < centre < html.index('id="st-viewport"') < right < html.index('id="st-props"')


def test_steps_are_navigation_not_a_wizard_lock() -> None:
    nav = src("studio/navigator.js")
    labels = re.findall(r'\{ n: (\d), label: "([^"]+)"', nav)
    assert labels == [("1", "Image capture"), ("2", "Master image"), ("3", "Position adjustment"), ("4", "Tool settings"),
                      ("5", "Judgement / output"), ("6", "Test run")]
    bar = between(nav, "export function renderSteps(host)", "\n}\n")
    assert "disabled" not in bar and 'onclick: () => setStep(s.n)' in bar      # every step is always one click away
    step = between(nav, "export function setStep(n", "\n}\n")
    assert "return" not in step.split("S.step = n;")[0].split("Math.min(6")[1]   # no guard before the step changes
    assert 'u.searchParams.set("step", String(n));' in step                     # deep link ?step=N
    assert "e.altKey" in nav and "/^[1-6]$/.test(e.key)" in nav                # Alt+1..6
    studio = src("studio/studio.js")
    assert 'setStep(initialStep(), { quiet: true });' in studio
    assert 'on("step", () => { renderAll(); canvas.render(); });' in studio
    apply = between(studio, "function applyStep()", "\n}\n")
    assert '$("st-judge").hidden = n !== 5;' in apply and '$("st-testrun").hidden = n !== 6;' in apply


def test_test_run_and_master_use_existing_contracts_only() -> None:
    nav = src("studio/navigator.js")
    run = between(nav, "async function runTest()", "\n}\n")
    assert 'api("POST", "/api/studio/run", { program, images }, { quiet: true })' in run   # stores nothing
    assert "first_fail" in run and "total_name" in run
    assert re.findall(r'api\("(?:GET|POST|PUT|DELETE)", "([^"]+)"', nav) == ["/api/studio/run"]
    # the master image is the first picture of the program's OK regression set (versioned with the program)
    master = between(nav, "function masterPanel()", "\n}\n")
    assert 'commit("register master image"' in master and "ok: [cur, ...ok]" in master


# ------------------------------------------------------------------------------------------------ 2. T numbers = PLC checks
def test_tool_numbers_follow_program_order_like_the_plc_check_map() -> None:
    icons = src("studio/icons.js")
    assert 'export function toolNo(i) { return "T" + String(i + 1).padStart(3, "0"); }' in icons
    from clcvision.plc.export import check_map
    from clcvision.web.fakes import demo_program
    rows = check_map(demo_program())
    assert [(r["check"], r["fail_mask_bit"]) for r in rows] == [(i + 1, i) for i in range(len(rows))]
    out = between(src("studio/tools.js"), "function outputSection(t, idx, dis)", "\n}\n")
    assert '"Res.FailMask bit " + (n - 1)' in out and '"Res.CheckStatus[" + (n - 1) + "]"' in out
    assert "n * 100" in out                                                    # engine: reason code = check x 100 + reason
    assert "(first[0] + 1) * 100" in (ROOT / "clcvision" / "engine" / "executor.py").read_text(encoding="utf-8")


def test_every_engine_tool_type_has_a_palette_group_icon_and_plain_line() -> None:
    icons = src("studio/icons.js")
    groups = re.findall(r'\{ key: "(\w+)", label: "([^"]+)", cats: \[([^\]]*)\]', icons)
    assert [g[1] for g in groups][:6] == ["Position adjustment", "Presence / Area", "Measure", "Read", "Colour", "Image quality"]
    cats = {c.strip().strip('"') for g in groups for c in g[2].split(",") if c.strip()}
    # the built-in tool modules (read from source, so tools other tests register at run time do not matter)
    types, categories = [], set()
    for py in sorted((ROOT / "clcvision" / "tools").glob("*.py")):
        text = py.read_text(encoding="utf-8")
        types += re.findall(r'^\s+TYPE\s*=\s*"([^"]+)"', text, re.M)
        categories |= set(re.findall(r'^\s+CATEGORY\s*=\s*"([^"]+)"', text, re.M))
    assert len(types) >= 19 and categories
    assert categories <= cats, categories - cats
    for t in types:
        assert '"' + t + '": "' in icons, t                                     # one plain line per tool type


# ------------------------------------------------------------------------------------------------ 3. Tool list and settings
def test_tool_list_rows_show_number_icon_flags_and_last_result() -> None:
    tools = src("studio/tools.js")
    row = between(tools, "function toolRow(t, i, ed)", "\n}\n")
    for part in ("toolNo(i)", "toolIcon(t.type, info.category, info.label)", "resultChip(st)", '"toggle gating"', "moveBy(t.id, -1)",
                 "moveBy(t.id, 1)", 'row.addEventListener("drop"'):
        assert part in row, part
    assert "statusClass(st)" in between(tools, "function resultChip(st)", "\n}\n")


def test_settings_tabs_map_the_existing_fields() -> None:
    tools = src("studio/tools.js")
    assert re.findall(r'\["(\w+)", "(\w+)", "', between(tools, "const TABS = [", "];")) == [
        ("region", "Region"), ("detection", "Detection"), ("judgement", "Judgement"), ("output", "Output")]
    body = between(tools, "const body = { region:", "[tab]();")
    for section in ("setupSection(t, dis)", "roiSection(t, dis)", "paramsSection(t, info, dis)", "judgeFlags(t, dis)", "limitBars(t, info)",
                    "limitsSection(t, info, dis)", "liveSection(t)", "outputSection(t, idx, dis)", "reasonsSection(t, dis)"):
        assert section in body, section
    bar = between(tools, "function limitBar(t, n)", "\n}\n")
    assert "barGeometry(c)" in bar and "valueBar(c)" in bar and '"lo " + f(c.lo)' in bar and '"hi " + f(c.hi)' in bar
    live = between(tools, "export function renderPropsLive(host)", "\n}\n")
    assert "[data-live-lbar]" in live                                          # the bars follow every run


def test_add_tool_palette_groups_the_catalogue() -> None:
    tools = src("studio/tools.js")
    pal = between(tools, "export function openPalette(anchor, only)", "\n}\n")
    assert "paletteGroups(only)" in pal and 'class: "add-palette"' in pal and "Math.min(window.innerHeight - h - 8" in pal
    item = between(tools, "export function paletteItem(ty, after)", "\n}\n")
    assert "addTool(ty)" in item and "plainText(ty)" in item and "toolIcon(ty.type, ty.category)" in item
    assert 'e.key === "Escape"' in tools


def test_canvas_labels_windows_with_the_tool_number() -> None:
    canvas = src("studio/canvas.js")
    assert 'import { toolNo } from "./icons.js";' in canvas
    assert "toolNo(ti) +" in canvas and 'dimOthers && !sel ? "dim" : ""' in canvas


def test_navigator_css_uses_tokens() -> None:
    css = src("studio/studio.css")
    night = css[css.index("Setting navigator (controller-style pass"):]
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", night)                       # theme tokens only
    for rule in (".st-steps-list", ".st-step-n", ".add-palette", ".pal-group", ".jb-scale", ".tr-tile", ".pf-tabs", ".tl-icon"):
        assert rule in night, rule


# ------------------------------------------------------------------------------------------------ 4. Programs and /setup
def test_program_list_is_controller_style_and_keeps_the_more_menu() -> None:
    prog = src("js/page-programs.js")
    assert 'const progNo = (n) => "No." + String(n).padStart(3, "0");' in prog
    cols = between(prog, "const columns = (withRevs) => [", "\n];")
    assert re.findall(r'label: "([^"]*)"', cols) == ["No.", "Name", "State", "Rev", "Last change", "Checks", "Signature", ""]
    assert "stateBadge(p.state), activeCell(p)" in cols
    assert 'menuButton("More", rest.map((x) => x.node(false))' in prog        # night-2 main action + More
    assert '<link rel="stylesheet" href="/static/css/setup.css">' in tpl("programs.html")


def test_setup_keeps_its_six_step_logic_with_a_state_line() -> None:
    setup = src("js/page-setup.js")
    assert 'const STEPS = [[1, "Set image"], [2, "Capture masters"], [3, "Teach position"], [4, "Add checks"], [5, "Verify"], [6, "Release workflow"]];' in setup
    bar = between(setup, "function stepBar()", "\n}\n")
    assert "disabled: !reachable(n)" in bar and "stepState(n)" in bar
    assert "function reachable(n) {" in setup
    css = src("css/setup.css")
    assert ".qs-steps .qs-t small" in css and "clip-path: polygon(" in css
    assert 'class="qs-setup-chip"' in tpl("setup.html")


@pytest.mark.parametrize("role", ["engineer", "technician"])
def test_pages_render(tmp_path: Path, role: str) -> None:
    client = client_for(tmp_path / role, role)
    studio = client.get("/programs/117/studio")
    assert studio.status_code == 200 and 'id="st-steps"' in studio.text and "/static/studio/studio.js" in studio.text
    assert client.get("/programs").status_code == 200 and client.get("/setup").status_code == 200
    for rel in ("studio/icons.js", "studio/navigator.js"):
        assert client.get("/static/" + rel).status_code == 200


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("rel", NEW_JS)
def test_changed_modules_parse(rel: str, tmp_path: Path) -> None:
    copy = tmp_path / (Path(rel).stem + ".mjs")
    copy.write_text(src(rel), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
