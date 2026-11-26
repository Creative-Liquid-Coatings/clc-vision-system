"""Lane TIDYA helper h2 (2026-11-26): Inspect, Build a full program wizard and Drawings leftovers.

* QA3-A #5: every wizard step's main action row sticks to the bottom of the scrolling panel (class ap-actions);
* QA3-A #14: the wizard Review shows plain value names, whole numbers for counts, one limit per line, and the left-out
  reason without engine status words;
* QA3-A #16: Inspect tabs on one row (short words, full name as tooltip), the tools-bar title gives way, the Deep tab on
  an uploaded picture does not say "fixed camera", the Make program list hides raw tool types, the 3D compare result is
  a sentence (no raw keys) and the 3D time note says 30-60 s; a deep link to the Drawing tab shows the picture's compare;
* QA3-A #19: a failed "Zoom in and read" says what to do; a read shows "Read: ..." in green;
* QA3-A #21: "PTZ panorama" asks first (around the current view / full range) and the job says how many pictures;
* QA2 #22: the Make program left-out list uses plain names and readable reasons;
* route texts: "No.117 already exists." (scan); a selection that builds nothing is bad input (422).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import cv2
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "clcvision" / "web" / "static"
ROUTES = ROOT / "clcvision" / "web" / "routes"
NODE = shutil.which("node")


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def _fn(text: str, name: str) -> str:
    """Source of a top-level `function name(...) { ... }` (it ends at the first line that is just `}`)."""
    i = text.index("function " + name + "(")
    j = text.index("\n}\n", i)
    return text[i:j + 2]


def _const(text: str, name: str) -> str:
    """Source of a top-level `const name = ...;` (one statement, possibly over several lines)."""
    i = text.index("const " + name + " ")
    j = text.index(";\n", i)
    return text[i:j + 1]


def _node(code: str, tmp_path: Path) -> object:
    script = tmp_path / "probe.mjs"
    script.write_text(code, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _tidya_block(css: str) -> str:
    return css[css.index("/* TIDYA h2"):]


# ---------------------------------------------------------------------------------------------- wizard (auto-program)
def test_wizard_main_action_rows_stick_to_the_panel_bottom():
    ap = src("js/auto-program.js")
    assert ap.count('class: "ap-row ap-actions"') >= 6
    for label in ("Take the overview picture", "Next: plan the sites", "Next: capture and teach", "Next: save the draft"):
        assert label in ap
    css = src("css/auto-program.css")
    assert ".ap-panel .ap-actions { position: sticky; bottom: 0;" in css
    block = _tidya_block(css)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", block), "theme variables only"


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_wizard_review_values_are_plain_and_counts_whole(tmp_path):
    ap = src("js/auto-program.js")
    code = ("const fmtNum = (v, d) => Number(v).toFixed(d);\nconst S = { cap: { px_per_mm: null } };\n"
            + "\n".join(_const(ap, n) for n in ("VAL_NAME", "valName", "isWhole", "valNum")) + "\n"
            + _fn(ap, "plainWhy") + "\n" + _fn(ap, "lim") + "\n" + _fn(ap, "val") + "\n"
            + "console.log(JSON.stringify(["
              "val({ values: { count: 0 }, limits: { count: { lo: null, hi: 0 } } }),"
              "val({ values: { missing_pct: 0.594, extra_pct: 0.1 }, limits: { missing_pct: { lo: null, hi: 2 } } }),"
              "val({ values: { defect_area_px: 12.6 } }),"
              "lim({ missing_pct: { lo: null, hi: 2 }, defect_area_px: { lo: null, hi: 12.0 }, score: { lo: 0.912, hi: null } }),"
              "plainWhy('it failed on the good part itself (count out of limits: count = 13 outside <= 0 - 8 spots, 5 stains: "
              "largest 832.46 mm2 at the upper left (594, 408 px))')]));\n")
    out = _node(code, tmp_path)
    assert out[0] == "Count 0"                              # was "count 0.00"
    assert out[1] == "Missing % 0.59"                       # was "missing pct 0.59"
    assert out[2] == "Defect area (px) 13"
    assert out[3] == "Missing % <= 2; Defect area (px) <= 12; Match score >= 0.91"
    assert out[4] == "it failed on the good part itself (13 found, at most 0 allowed: 8 spots, 5 stains: largest 832.46 px\u00b2)"


def test_wizard_tolerance_one_limit_per_line():
    ap = src("js/auto-program.js")
    assert 'lim(r.limits).split("; ").filter(Boolean).map((t) => el("div", {}, t))' in ap
    assert 'padStart(3, "0")' in ap                          # No.012 (QA3 contract kept)


# ---------------------------------------------------------------------------------------------- Inspect
def test_inspect_tabs_one_row_and_title_gives_way():
    ins = src("js/page-inspect.js")
    assert '["deep", "Deep", "Deep inspect"]' in ins and '["program", "Program", "Make program"]' in ins
    assert 'title: tabEnabled(k) ? (full || "") : needRole("engineer")' in ins
    assert 'class: "muted small ins-title"' in ins and 'capTitle(S.cap) + " - " + S.cap.width' in ins
    css = src("css/inspect.css")
    assert ".ins-tabs { flex-wrap: nowrap; }" in css
    assert ".ins-tools .ins-title { flex: 1 1 0; min-width: 0; overflow: hidden; text-overflow: ellipsis;" in css
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", _tidya_block(css)), "theme variables only"


def test_inspect_texts():
    ins = src("js/page-inspect.js")
    assert "This picture was not taken with a PTZ camera: Deep inspect needs one. Analyse uses the full-resolution picture." in ins
    assert "Draw the area to scour" not in ins                                        # internal word
    assert "Open the close-up to check it is a code; if it is, try Deep inspect (Finest) over the label." in ins
    assert 'class: read ? "ins-read" : "ins-warn"' in ins and ".ins-read { font-size: 12px; color: var(--ok);" in src("css/inspect.css")
    assert "about 30-60 s" in ins and "a few seconds" in ins and "15-20 s" not in ins
    assert "+ r.tool_type))" not in ins and "title: toolWord(r.tool_type)" in ins       # no raw tool types in the list
    assert "S.compareFor !== S.cap.id" in ins                                          # deep link to the Drawing tab
    assert 'S.made.source_image_id ? el("div", { class: "ins-note" }, "Studio opens on this picture.")' in ins


def test_inspect_panorama_asks_first():
    ins = src("js/page-inspect.js")
    assert 'dialog("PTZ panorama", body, [no, full, around])' in ins
    assert '"Around the current view"' in ins and "{ around: true }" in ins
    assert '" pictures, " + aboutTime(n * PANO_S)' in ins
    ptz = (ROUTES / "ptz.py").read_text(encoding="utf-8")
    assert "around: bool = False" in ptz and '"pictures": pictures}' in ptz      # what the page relies on


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_inspect_compare_sentence_and_left_out_words(tmp_path):
    ins = src("js/page-inspect.js")
    code = ("const fmtNum = (v, d) => Number(v).toFixed(d);\n"
            + "\n".join(_const(ins, n) for n in ("TOOL_WORD", "toolWord", "DROP_NAME")) + "\n"
            + _fn(ins, "dropName") + "\n" + _fn(ins, "plainWhy") + "\n" + _fn(ins, "compareFacts") + "\n"
            + "console.log(JSON.stringify(["
              "compareFacts({ unit: 'mm', tolerance: 2, summary: { edges: 20, edges_out: 20, features: 7, found: 4, missing: 0, "
              "moved: 0, wrong_size: 0, extra: 0, not_seen: 3, out_of_view: 0, max_dev: 36.862, mean_dev: 10.207 } }),"
              "dropName({ id: 'hole_2_dia' }), dropName({ id: 'clip_model' }), dropName({ id: 'x', name: 'Surface defects' }),"
              "plainWhy('did not pass on the source picture: NG count out of limits: count = 9 outside <= 0 - 9 scratches: "
              "longest 128.3 mm', false),"
              "plainWhy('ERROR Circle not measurable (edge coverage too low): coverage 49 % < 60 %', true),"
              "toolWord('quality.image'), toolWord('surface.scratch')]));\n")
    out = _node(code, tmp_path)
    assert out[0] == "Edges outside \u00b12 mm: 20 of 20 (worst 36.9 mm, mean 10.2 mm); holes and sites found 4 of 7 (3 not seen)."
    assert out[1:4] == ["Hole 2 diameter", "Clip template", "Surface defects"]
    assert out[4] == "failed on its own picture: 9 found, at most 0 allowed: 9 scratches: longest 128.3 px"
    assert out[5] == "Circle not measurable (edge coverage too low): coverage 49 % < 60 %"
    assert out[6:] == ["Image quality gate", "Surface check"]


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("rel", ["js/page-inspect.js", "js/auto-program.js", "js/page-drawings.js"])
def test_changed_modules_parse(rel, tmp_path):
    copy = tmp_path / (Path(rel).stem + ".mjs")
    copy.write_text(src(rel), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def test_drawings_compare_cancel_says_cancelling():
    # QA3-A #11 (web side): already in place (lane CADFIX) - kept
    dw = src("js/page-drawings.js")
    assert dw.count('"Cancelling... (finishes the current step)"') >= 2


# ---------------------------------------------------------------------------------------------- routes
def test_bad_selection_is_bad_input():
    for name in ("inspect_map.py", "auto_program.py"):
        assert 'ServiceError("bad-selection"' in (ROUTES / name).read_text(encoding="utf-8")
    from clcvision.runtime.services import ServiceError
    from clcvision.web.routes import _common
    if not hasattr(_common, "refusal_status"):
        pytest.skip("status mapping not in this tree")
    assert _common.refusal_status(ServiceError("bad-selection", "x")) == 422


def test_scan_program_number_in_use_says_no_117(tmp_path):
    from clcvision.acquisition.synthetic import render_part_with_truth
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    ctx = build_fake_context(data_dir=tmp_path)
    img, _ = render_part_with_truth(3)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    image_id = ctx.library.add(buf.tobytes(), "part.png", "scan-test", "ok", "e.ng")["id"]
    client = TestClient(create_app(ctx, version="test"))
    client.cookies.set("clcv_user", quote("e.ng|engineer", safe=""))
    r = client.post("/api/scan", json={"image_ids": [image_id], "program": {
        "number": 5, "name": "x", "cameras": [{"role": "main", "nominal_mm_per_px": 0.25}], "tools": []}})
    assert r.status_code == 200, r.text
    again = client.post(f"/api/scan/{r.json()['scan_id']}/program", json={"name": "dup", "number": 117})
    assert again.status_code == 409
    assert "No.117 already exists." in again.text and "Program number" not in again.text
