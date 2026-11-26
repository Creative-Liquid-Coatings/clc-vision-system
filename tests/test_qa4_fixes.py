"""Lane QA4 (final end-to-end pass, first one on the live station): regressions for the fixes made during the pass.

* the camera switcher refused the connected Cognex as "not connected" after a station restart: the fleet still carried
  an old look that missed it (reachable False, present unknown) although Live view streamed it at 6.6 fps; a camera
  that is open counts as connected, an unchecked one may be picked, and the menu can look again;
* the Image library printed "undefined x undefined" for pictures without a recorded size;
* the PLC / IO page ran 216 px off the window at 1366x768 (two grid columns grew to their longest text);
* the PTZ panel did not say how far the camera reaches (Casey: "understand the camera extents");
* the wizard glued the job title to the reason on live: "Identifying the partDraw the area round the part...";
* the wizard stopped dead when the build found the mirror twin ("Wrong part or wrong hand: found PT01356769 RH,
  expected PT01356768"): it now offers the found part in one click.
"""
from __future__ import annotations

import types
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static"


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def _ctx(bindings=()):
    fleet = types.SimpleNamespace(bindings=lambda: list(bindings))
    return types.SimpleNamespace(fleet=fleet, station=types.SimpleNamespace(status=lambda: {"mode": "test"}))


def _row(serial, **kw):
    base = {"identity": {"serial": serial, "driver_id": "gige", "model": "CIC"}, "name": serial, "details": {}}
    base.update(kw)
    return base


@pytest.fixture()
def rows(monkeypatch):
    from clcvision.web.routes import cameras
    monkeypatch.setattr(cameras, "station_id", lambda ctx: "station-1")
    monkeypatch.setattr(cameras, "_lost_text", lambda ctx, serial: None)

    def run(*cams):
        monkeypatch.setattr(cameras, "_camera_rows", lambda ctx: list(cams))
        return {r["serial"]: r for r in cameras._device_rows(_ctx())}
    return run


def test_open_camera_counts_as_connected_whatever_an_old_look_said(rows):
    r = rows(_row("COG", present=None, reachable=False, open=True))
    assert r["COG"]["present"] is True and r["COG"]["status"] == "ready"


def test_camera_not_checked_since_the_start_may_be_picked(rows):
    r = rows(_row("COG", present=None, reachable=False, open=False), _row("GONE", present=False, reachable=False))
    assert r["COG"]["status"] == "unchecked" and "Look again" in r["COG"]["status_text"]
    assert r["GONE"]["status"] == "absent" and r["GONE"]["status_text"] == "not connected"


def test_picker_allows_unchecked_and_can_look_again():
    js = src("js/device-picker.js")
    assert 'd.status !== "unchecked"' in js
    assert '"/api/cameras/discover"' in js and "Look again" in js
    assert 'can("technician") && state.mode === "test" ? el("div", { class: "dev-foot" }' in js
    assert "plug it in or power it, then press Look again" in js


def test_library_size_text_never_prints_undefined():
    js = src("js/page-library.js")
    assert 'item.width + " x " + item.height + (item.notes' not in js
    assert "Size not recorded" in js and "Number.isFinite(item.width)" in js
    assert '"Open program " + activeProgram' not in js and "progNo(activeProgram)" in js


def test_plc_columns_may_shrink():
    css = src("css/shell.css")
    assert ".page-plc .grid-2 { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }" in css


def test_ptz_panel_shows_the_reach_in_numbers():
    js = src("js/ptz-panel.js")
    assert "export function reachText(d)" in js and "reachLine.textContent = reachText(d);" in js
    assert '"Reach: " + parts.join(", ")' in js


def test_wizard_keeps_only_the_reason_when_it_asks_for_the_area():
    js = src("js/auto-program.js")
    assert 'const msg = S.identBox.textContent; stepIdentify(); S.identBox.textContent = msg;' not in js
    assert 'S.identBox.querySelector("[role=status]")' in js


def test_wizard_offers_the_part_the_locator_found():
    js = src("js/auto-program.js")
    assert "if (!res) { offerFoundPart(); return; }" in js
    assert "Wrong part or wrong hand: found" in js and ': use it and plan again"' in js
    assert 'go("sites"); await plan();' in js
    import re
    rx = re.compile(r"Wrong part or wrong hand: found (\S+?)(?: (LH|RH))?, expected (\S+?)\)")
    m = rx.search("The taught locator does not find the part on its own overview (Wrong part or wrong hand: found "
                  "PT01356769 RH, expected PT01356768). - Check the part is in view and identified, then retry.")
    assert m and m.group(1) == "PT01356769" and m.group(2) == "RH" and m.group(3) == "PT01356768"


def test_inspect_plain_words_and_no_raw_tool_types():
    js = src("js/page-inspect.js")
    assert "Draw the area to scour first." not in js and "Draw the area to inspect first." in js
    # lead (merge with TIDYA): the old warning stays only for a draft whose source picture could not be copied
    assert "Studio opens on this picture" in js and 'S.made.source_image_id ?' in js
    assert '+ r.tool_type))));' not in js and 'el("span", { title: toolWord(r.tool_type) }, r.title' in js


def test_run_statistics_keep_the_percent_sign_with_its_number():
    js = src("js/page-run.js")
    assert 'fmtNum(c.yield_pct, 1) + "\\u00a0%"' in js and 'fmtNum(s.ng_rate_pct, 1) + "\\u00a0%"' in js


def test_help_search_renders_key_caps_and_tour_links_open_their_page():
    js = src("js/help.js")
    assert "const tipKids = (s) =>" in js
    assert js.count("tipKids(hit.entry ? hit.entry.tip : hit.topic.tip)") == 2
    assert 'location.replace(path + (path.includes("?") ? "&" : "?") + "clcv_tour=" + encodeURIComponent(tour.id));' in js


def test_wizard_next_row_sticks_in_view_at_1366():
    css = src("css/auto-program.css")
    assert ".ap-panel div:not(.ap-card) > .ap-row:last-child:has(> .btn.primary) { position: sticky; bottom: 0;" in css
    assert ".ap-sites .btn { white-space: nowrap; }" in css


# ---------------------------------------------------------------- audit filters + CSV (QA4-B m3)
def _audit_client():
    from urllib.parse import quote

    from fastapi.testclient import TestClient

    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    ctx = build_fake_context()
    client = TestClient(create_app(ctx, version="test"))
    return ctx, client, lambda name, role: client.cookies.set("clcv_user", quote(f"{name}|{role}", safe=""))


def test_audit_filters_by_user_event_and_days_and_downloads_csv():
    ctx, client, as_user = _audit_client()
    as_user("q.patel", "quality")
    ctx.audit.log("program.qa4_probe", "qa4.user", {"number": 7})
    allv = client.get("/api/audit").json()["events"]
    assert any(e["user"] == "qa4.user" for e in allv)
    mine = client.get("/api/audit", params={"user": "qa4.user"}).json()
    assert mine["events"] and all(e["user"] == "qa4.user" for e in mine["events"]) and mine["filters"]["user"] == "qa4.user"
    kind = client.get("/api/audit", params={"event": "program."}).json()["events"]
    assert kind and all(e["event"].startswith("program.") for e in kind)
    none = client.get("/api/audit", params={"since": "2999-01-01"}).json()["events"]
    assert none == []
    bad = client.get("/api/audit", params={"since": "yesterday"})
    assert bad.status_code == 409 and "2026-11-26" in bad.json()["message"] and bad.json()["action"]
    r = client.get("/api/audit/export.csv", params={"user": "qa4.user"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert 'filename="audit-qa4.user.csv"' in r.headers["content-disposition"]
    text = r.content.decode("utf-8-sig")
    assert text.splitlines()[0] == "id,time,event,user,details,hash" and "program.qa4_probe" in text


def test_audit_csv_is_for_quality_and_admin_only():
    _, client, as_user = _audit_client()
    as_user("e", "engineer")
    assert client.get("/api/audit/export.csv").status_code == 403    # TIDYA: a role refusal is 403


def test_audit_page_has_filters_and_download():
    js = src("js/page-audit.js")
    assert 'sel("User", "user"' in js and 'sel("Event", "event"' in js and 'day("From", "from"), day("To", "to")' in js
    assert '"/api/audit/export.csv"' in js and "Download CSV" in js


def test_programs_and_challenge_use_the_apps_confirm_box():
    for f in ("js/page-programs.js", "js/page-challenge.js"):
        js = src(f)
        assert "if (!confirm(" not in js and "await confirmBox(" in js


def test_result_page_can_keep_its_pictures(tmp_path):
    from fastapi.testclient import TestClient

    from clcvision.ops import forget
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    app = create_app(build_fake_context(data_dir=tmp_path), version="test")
    try:
        tech, op = TestClient(app), TestClient(app)
        tech.cookies.set("clcv_user", "Pat|technician")
        op.cookies.set("clcv_user", "Olu|operator")
        assert op.get("/api/ops/retention/pin/41").json() == {"inspection_id": 41, "pinned": False}
        assert tech.post("/api/ops/retention/pin", json={"inspection_id": 41}).json()["pinned"] is True
        assert op.get("/api/ops/retention/pin/41").json()["pinned"] is True
        assert tech.post("/api/ops/retention/pin", json={"inspection_id": 41, "pinned": False}).json()["pinned"] is False
    finally:
        forget(app.state.ctx)
    js = src("js/page-result.js")
    # lead (merge with TIDYA): one Keep button, TIDYA's, on the Evidence images card; it reads r.pinned
    assert js.count("function keepButton(") == 1 and "function keepButton(r)" in js and '"/api/ops/retention/pin"' in js
    assert 'needRole("technician")' in js


def test_polish_batch_headings_tooltips_names_and_search():
    web = STATIC.parent
    assert '<h1 class="sr-only">Program Studio - {{ studio_title }}</h1>' in (web / "templates" / "studio.html").read_text(encoding="utf-8")
    setup = (web / "templates" / "setup.html").read_text(encoding="utf-8")
    assert 'aria-hidden="true">SETUP</span> Set up a new part</h1>' in setup
    nav = src("studio/navigator.js")
    assert "No OK / NG pictures in this program's sets yet" in nav
    ap = src("js/auto-program.js")
    assert "No name typed: saved as '" in ap and "doSave(b, name.value.trim(), num.value)" in ap
    assert '"No results. Try other words, or open the glossary."' in src("js/help.js")
    assert '"Making the PDF (up to 20 s)..."' in src("js/page-reports.js")


def test_result_page_leaves_out_empty_values():
    js = src("js/page-result.js")
    assert "Object.entries(t.values || {}).filter(([, v]) => v !== null && v !== undefined)" in js


def test_studio_source_copy_works_on_a_real_library_without_the_collection(tmp_path, monkeypatch):
    """QA4-C M1: a real LibraryService refuses list() of an unknown collection; the copy must still make it."""
    import numpy as np

    import clcvision.inspect as inspect_pkg
    from clcvision.library.service import ImageLibraryImpl as LibraryService
    from clcvision.web.routes import studio
    lib = LibraryService(tmp_path / "library")
    assert studio.SOURCE_COLLECTION not in {c.get("id") for c in lib.collections()}
    img = np.full((60, 80, 3), 128, np.uint8)
    monkeypatch.setattr(inspect_pkg, "get_captures", lambda ctx: types.SimpleNamespace(image=lambda cid: img))
    logged = []
    ctx = types.SimpleNamespace(library=lib, audit=types.SimpleNamespace(log=lambda *a: logged.append(a)))
    prog = types.SimpleNamespace(number=905)
    assert studio.source_image_id(ctx, prog, "Eve", cid="c20261126-000000-abcdef") is None   # reading never copies
    first = studio.source_image_id(ctx, prog, "Eve", copy=True, cid="c20261126-000000-abcdef")
    assert first, "the copy must create the collection and return the new image id"
    assert studio.SOURCE_COLLECTION in {c.get("id") for c in lib.collections()}
    again = studio.source_image_id(ctx, prog, "Eve", cid="c20261126-000000-abcdef")
    assert again == first and logged and logged[0][0] == "studio.source_copied"

