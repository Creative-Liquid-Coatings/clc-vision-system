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
    assert 'can("technician") ? el("div", { class: "dev-foot" }' in js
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
