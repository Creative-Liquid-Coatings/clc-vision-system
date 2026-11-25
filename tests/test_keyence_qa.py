"""Keyence pass (2026-11-25, lane QA): end-to-end walk of the merged controller-style build in headless Edge.

The walk (research/.../keyence-2026-11-25/lane-qa/REPORT.md) found front-end problems that are fixed here; these tests
pin the fixes: a compact Run screen right column (judgement and Result tab in view at 1366x768 in every station state),
one way to name program revisions ("No.117 rev 12"), tool numbers on what a whole-image tool found, the fake station's
Test counters and live preview, plain camera texts, and no vendor name in anything the browser receives.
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

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "clcvision" / "web"
STATIC = WEB / "static"
NODE = shutil.which("node")


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def func_src(text: str, start: str) -> str:
    """Source of one top-level function / const arrow starting at 'start' (up to the next blank line at column 0)."""
    i = text.index(start)
    j = text.find("\n\n", i)
    return text[i:j if j > 0 else len(text)]


def run_node(tmp_path: Path, code: str) -> dict:
    script = tmp_path / "qa.mjs"
    script.write_text(code, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# ---------------------------------------------------------------------- no vendor name a user can see
def test_no_vendor_name_in_anything_the_browser_or_api_docs_show():
    hits = []
    for folder in (STATIC, WEB / "templates", WEB / "routes"):
        for path in folder.rglob("*"):
            if path.is_file() and path.suffix in {".js", ".css", ".html", ".py", ".json", ".svg", ".txt"}:
                for no, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if re.search(r"keyence", line, re.IGNORECASE):
                        hits.append(f"{path.relative_to(ROOT)}:{no}: {line.strip()[:80]}")
    assert not hits, "vendor name visible to users:\n" + "\n".join(hits)


def test_watch_folder_example_name_is_neutral():
    add = src("js/page-cameras-add.js")
    assert 'txt("e.g. Line 3 vision PC pictures")' in add


# ---------------------------------------------------------------------- Run screen: compact right column
def test_run_banners_are_one_line_strips_with_details_on_click():
    run = src("js/page-run.js")
    assert "function trialStrip(st)" in run and "function reasonStrip(kind, chip, title, reasons, alert)" in run
    assert 'el("details", { class: "run-strip rs-reasons " + kind' in run          # details open on click
    assert '"TRIAL"' in run and '"NOT READY"' in run and '"CHECK SETUP"' in run and '"FAULT"' in run
    assert 'return reasonStrip("info", "CHECK SETUP", "Before the next test", reasons, false);' in run
    assert '"TRIAL: P"' not in run and 'class: "next-step" }, el("div", { class: "grow" }, el("div", { class: "b-title" }, "Before the next test")' not in run
    assert "stripOpen = d.open" in run                                                  # stays open across status updates
    css = src("css/run.css")
    for rule in (".run-strip {", "details.run-strip > summary {", ".run-strip .rs-txt {", "@media (max-height: 860px)"):
        assert rule in css
    assert "text-overflow: ellipsis" in css.split(".run-strip .rs-txt {", 1)[1].split("}", 1)[0]


def test_run_css_uses_theme_variables_only_in_the_new_rules():
    css = src("css/run.css")
    block = css.split("QA pass (2026-11-25)", 1)[1]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", block), "hard-coded colour in the QA rules"


def test_firstfail_action_keeps_the_full_text_in_a_tooltip():
    assert 'el("div", { class: "ff-act", title: (f && f.action) || r.action || "" }' in src("js/page-run.js")


# ---------------------------------------------------------------------- program names
def test_program_revisions_read_no_000_rev_n_everywhere():
    common = src("js/common.js")
    assert 'export const progRev = (n, rev) => progNo(n) + (rev === null || rev === undefined ? "" : " rev " + rev);' in common
    bad = []
    for path in (STATIC / "js").glob("*.js"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r'"[^"\n]*\bP" \+ [\w.]*number|" r" \+ [\w.]*revision', text):
            bad.append(f"{path.name}: {m.group(0)}")
    assert not bad, bad


@pytest.mark.skipif(NODE is None, reason="node not on PATH")
def test_prog_rev_and_run_labels(tmp_path):
    common, run = src("js/common.js"), src("js/page-run.js")
    code = "\n".join([
        func_src(common, "export function pad3(n)").replace("export ", "").split("\n// QA pass")[0],   # pad3 + progNo
        "const progRev = (n, rev) => progNo(n) + (rev === null || rev === undefined ? \"\" : \" rev \" + rev);",
        "const has = (v) => v !== null && v !== undefined && v !== \"\";",
        func_src(run, "const progLabel"),
        "console.log(JSON.stringify({ a: progRev(7, 3), b: progRev(117, null), c: progLabel({ number: 12, revision: 4, name: 'RH', state: 'draft' }) }));",
    ])
    out = run_node(tmp_path, code)
    assert out == {"a": "No.007 rev 3", "b": "No.117", "c": "No.012 rev 4  RH  (draft)"}


# ---------------------------------------------------------------------- tool numbers on the image
@pytest.mark.skipif(NODE is None, reason="node not on PATH")
def test_whole_image_tool_number_goes_on_what_it_found(tmp_path):
    ov = src("js/overlay.js")
    assert "if (opts.numbers) drawNumber(g, t, index, scale, placed, width, height);" in ov
    code = "\n".join([
        "function circleParams(p) { return p.length >= 2 ? [p[0][0], p[0][1], p[1][0]] : null; }",
        func_src(ov, "function overlayBox(o)"),
        func_src(ov, "function toolBox(overlays, width, height)"),
        func_src(ov, "function numberPos(box, scale)"),
        "const whole = { kind: 'polygon', points: [[0, 0], [1000, 0], [1000, 800], [0, 800]] };",
        "const code = { kind: 'polygon', points: [[400, 300], [430, 300], [430, 330], [400, 330]] };",
        "const big = { kind: 'polygon', points: [[100, 100], [600, 100], [600, 500], [100, 500]] };",
        "console.log(JSON.stringify({",
        "  read: toolBox([whole, code], 1000, 800), onlyWhole: toolBox([whole], 1000, 800), none: toolBox([], 1000, 800),",
        "  smallPos: numberPos(toolBox([whole, code], 1000, 800), 1), bigPos: numberPos(toolBox([big], 1000, 800), 1),",
        "  cornerPos: numberPos(toolBox([whole], 1000, 800), 1) }));",
    ])
    out = run_node(tmp_path, code)
    assert out["read"] == [400, 300, 430, 330]                 # the code it read, not the image corner
    assert out["onlyWhole"] == [0, 0, 1000, 800]               # a whole-image window keeps its corner
    assert out["none"] is None
    assert out["smallPos"] == [400, 295]                       # just above a small mark, not over it
    assert out["bigPos"] == [103, 120] and out["cornerPos"] == [3, 20]


# ---------------------------------------------------------------------- cameras: plain texts
@pytest.mark.skipif(NODE is None, reason="node not on PATH")
def test_camera_card_address_and_errors_are_plain(tmp_path):
    add = src("js/page-cameras-add.js")
    assert 'shortAddress(c.address))]' in add and "plainError(c.status_text)" in add
    code = "\n".join([
        func_src(add, "export const plainError").replace("export ", ""),
        func_src(add, "export function shortAddress(addr)").replace("export ", ""),
        "console.log(JSON.stringify({",
        "  usb: shortAddress('\\\\\\\\?\\\\usb#vid_32e4&pid_9230&mi_00#7&fakeelp&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\\\\global'),",
        "  ip: shortAddress('192.168.10.21'), none: shortAddress(''),",
        "  err: plainError('ConnectionError: the RTSP stream did not open'), keep: plainError('Camera 1 does not answer.') }));",
    ])
    out = run_node(tmp_path, code)
    assert out == {"usb": "USB 32E4:9230", "ip": "192.168.10.21", "none": "-",
                   "err": "the RTSP stream did not open", "keep": "Camera 1 does not answer."}


def test_live_view_settings_have_plain_names():
    live = src("js/page-cameras-live.js")
    for raw, plain in (("AcquisitionFrameRate", "Frame rate"), ("GevSCPSPacketSize", "Packet size"), ("PixelFormat", "Pixel format"),
                       ("TriggerSource", "Trigger input"), ("DeviceLinkThroughputLimit", "USB bandwidth limit")):
        assert f'{raw}: "{plain}"' in live


# ---------------------------------------------------------------------- fake station: Test counters, live preview
@pytest.fixture()
def client(tmp_path):
    ctx = build_fake_context(tmp_path)
    with TestClient(create_app(ctx)) as c:
        c.cookies.set("clcv_user", "Casey|engineer")
        yield c, ctx


def test_fake_station_reports_test_counters_like_the_real_one(client):
    c, ctx = client
    st = c.get("/api/station/status").json()
    assert "test_counters" in st and st["test_counters"]["total"] == 0
    before = st["counters"]["total"] + st["test_counters"]["total"]
    assert c.post("/api/station/mode", json={"mode": "test"}).status_code == 200
    assert c.post("/api/station/trigger", json={}).status_code == 200
    st = c.get("/api/station/status").json()
    assert st["counters"]["total"] + st["test_counters"]["total"] == before + 1     # the trigger counter moves in Test mode


def test_fake_fleet_has_a_live_preview(client):
    c, ctx = client
    serial = next(iter(ctx.fleet.discover())).identity.serial
    r = c.get(f"/api/cameras/live/{serial}.jpg?w=320")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
