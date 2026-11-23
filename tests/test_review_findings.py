"""Lane REVIEW findings of 2026-11-22 night (night\\lane-review\\REPORT.md), kept as regression tests.
F1 confirm=2 with two regions, F2 hand change during a settings write, F3 paper_only keeps edge print, F4 unreadable
controls, F5 still moving after the focus landing, F6 focus that never lands, F8 exclude_tools that cannot apply, F11
print cut by the label edge (paper_only on: NG 26). Written by the review lane; merged by Jarvis."""
from __future__ import annotations

from typing import Any

import pytest

from clcvision.model.status import TotalStatus
from clcvision.runtime import station as station_mod
from tests.test_runtime_aim import HOME, make_station, settings_program, world  # noqa: F401 (fixture)


def _reports_its_position(rig: Any) -> None:
    rig.fleet.controls = lambda serial: {"controls": {k: {"value": v} for k, v in rig.fleet.state.items()}}


def _program(rig: Any) -> Any:
    t = rig.station.trial()
    return rig.programs.get(int(t["number"]), int(t["revision"]))


# F2 ------------------------------------------------------------------------------------------------------------
def test_a_hand_change_made_while_the_station_writes_its_settings_is_not_cached_as_the_program_settings(
        make_station, monkeypatch):
    """Cameras page (POST /api/cameras/{serial}/controls) writes a hand exposure and calls forget_camera_settings()
    while a trigger is inside _ensure_profiles, between apply_profile and keys[role] = key (the window includes
    _land_focus: up to FOCUS_LAND_S per focus write + 0.3 s + a settle). The trigger then stores the key, so every
    later part is judged with the hand-set exposure: _camera_still_set only checks Pan/Tilt/Zoom/Focus."""
    prog = settings_program(max_cycle_ms=30000)
    prog.cameras[0].features["ExposureTime"] = 5000.0
    rig = make_station(world(), prog)
    _reports_its_position(rig)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    rig.station.forget_camera_settings()                    # settings are written again on the next trigger
    real_land = rig.station._land_focus

    def technician_meanwhile(cam: Any, program: Any, serial: str) -> Any:
        rig.fleet.state["ExposureTime"] = 20000.0           # set_controls on the Cameras page ...
        rig.station.forget_camera_settings()                # ... and the route tells the station (cameras.py)
        return real_land(cam, program, serial)

    monkeypatch.setattr(rig.station, "_land_focus", technician_meanwhile)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    monkeypatch.setattr(rig.station, "_land_focus", real_land)
    before = len(rig.fleet.applied)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    written = [a["ExposureTime"] for a in rig.fleet.applied[before:] if "ExposureTime" in a]
    assert written and written[-1] == 5000.0, "the next part was judged with the hand-set exposure 20000"


# F4 ------------------------------------------------------------------------------------------------------------
def test_a_camera_whose_controls_cannot_be_read_is_not_set_up_again_on_every_trigger(make_station, monkeypatch):
    """_camera_still_set: 'True when it cannot tell'. A driver without readable controls (fleet.controls returns
    {"controls": {}}, e.g. UVCHandle, or dshow.get_controls when the device path is not found) makes off_target()
    report every key as missed -> False -> the whole profile is rewritten on every trigger, and _wait_focus then
    polls for FOCUS_LAND_S (4 s) per focus write because it never reads a focus."""
    monkeypatch.setattr(station_mod, "FOCUS_LAND_S", 0.3)  # keep the test short; the default adds 4 s per write
    rig = make_station(world(), settings_program(max_cycle_ms=30000))
    rig.fleet.controls = lambda serial: {"controls": {}, "note": "This driver has no adjustable controls."}
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    writes = rig.fleet.applied.count(dict(HOME))
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK
    assert rig.fleet.applied.count(dict(HOME)) == writes, "profile rewritten although nothing could be read"


# F5 ------------------------------------------------------------------------------------------------------------
def test_a_camera_still_moving_after_the_focus_landing_is_reported_before_the_grab(make_station):
    """_land_focus calls self._aim.settle(cam.role) and ignores the answer: a camera still moving after the focus
    write is grabbed and judged. _ensure_profiles reports 2004 for the same condition after the main write."""
    rig = make_station(world(), settings_program(max_cycle_ms=30000))
    calls: list[str] = []

    def settle(role: str, max_ms: float = 8000.0) -> bool:
        calls.append(role)
        return len(calls) == 1          # still after the full write, still moving after the focus write

    rig.station._aim.settle = settle
    rig.station._profile_keys.clear()
    problems = rig.station._ensure_profiles(_program(rig), "production")
    assert len(calls) == 2
    assert any(p.code == 2004 for p in problems), problems


# F6 ------------------------------------------------------------------------------------------------------------
def test_a_focus_that_never_lands_is_a_settings_fault_in_production(make_station, monkeypatch):
    """_land_focus may only REMOVE a Focus mismatch: when the first write read back the focus as asked and the
    landing then times out far from it, applied.ok stays True, so production gets no 2002 and test mode no warning."""
    monkeypatch.setattr(station_mod, "FOCUS_LAND_S", 0.3)
    rig = make_station(world(), settings_program(max_cycle_ms=30000))
    stuck = 5000
    rig.fleet.controls = lambda serial: {"controls": {**{k: {"value": v} for k, v in rig.fleet.state.items()},
                                                      "Focus": {"value": stuck}}}
    real = rig.fleet.apply_profile

    def apply(station: str, role: str, profile: Any) -> Any:
        applied = real(station, role, profile)
        if set(profile.features) == {"FocusAuto", "Focus"}:          # the landing write: the drive does not move
            applied.read_back["Focus"] = stuck
        return applied

    rig.fleet.apply_profile = apply
    rig.station._profile_keys.clear()
    problems = rig.station._ensure_profiles(_program(rig), "production")
    assert any(p.code == 2002 for p in problems), "focus 5000 instead of 9000 accepted in production"


import cv2
import numpy as np

from clcvision import engine
from clcvision.model.program import Program
from clcvision.model.status import ToolStatus
from clcvision.testing.programs import roi_rect, run_tool, tool
from clcvision.tools import text as T
from tests.test_tools_code import S, _dark_clutter, _label, _place, _sticker, _whole


# F1 ------------------------------------------------------------------------------------------------------------
def _fake_ocr(monkeypatch, texts: list[str]) -> None:
    """texts[i] is what Tesseract 'reads' in the i-th stacked view (order: region, print scale, turn)."""
    seen: dict[str, list[tuple[int, int]]] = {}
    real_stack = T.stack_views

    def stack(views):
        picture, spans = real_stack(views)
        seen["spans"] = spans
        return picture, spans

    def ocr(picture, psm, allow, timeout_s):
        words = []
        for i, (top, bottom) in enumerate(seen["spans"]):
            for j, token in enumerate((texts[i] if i < len(texts) else "").split()):
                words.append(T.Word(token, 90.0, 10 + 120 * j, top + 2, 100, max(4, bottom - top - 4), (i + 1, 1, 1)))
        return words, 1.0

    monkeypatch.setattr(T, "stack_views", stack)
    monkeypatch.setattr(T, "run_tesseract", ocr)


def _two_labels() -> np.ndarray:
    scene = np.clip(np.random.default_rng(3).normal(45, 6, (700, 900)), 0, 255).astype(np.uint8)
    for cy in (180, 480):
        patch = np.full((120, 330), 232, np.uint8)
        cv2.putText(patch, "8/1/2026", (18, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.1, 25, 2, cv2.LINE_AA)
        scene[cy - 60:cy + 60, 285:615] = patch
    return scene


def test_confirm_two_rejects_when_any_region_disagrees_even_if_another_region_is_confirmed(monkeypatch):
    """Param doc: 'confirm 2 = every region is also read at a second print scale and the date must come out the
    same, else NG 24'. evaluate() raises NG 24 only when NO region is confirmed (if not confirmed and disagree), so a
    confirmed old sticker hides the newest sticker that misread (9/4 vs 9/7). Program 12's sticker_date reads up to
    max_labels = 2 labels with confirm = 2."""
    img = _two_labels()
    _fake_ocr(monkeypatch, ["8/1/2026", "8/1/2026",          # region 0: both print scales agree
                            "9/4/2026", "9/7/2026"])         # region 1: the scales disagree
    res = run_tool(img, tool("t", "text.read", roi_rect(449.5, 349.5, 900, 700),
                             params={"search": "labels", "orientation": "upright", "charset": "dates",
                                     "pattern": "date", "confirm": 2, "max_labels": 2}), px_per_mm=1.0)
    assert res.values.get("regions") == 2, res.values      # precondition: two labels found
    assert res.status == ToolStatus.NG and res.reason == T.R_UNCONFIRMED, (res.status, res.message, res.values)


# F3 ------------------------------------------------------------------------------------------------------------
def _sticker_patch() -> np.ndarray:
    patch = np.full((124, 495), 40, np.uint8)                       # dark part around a rounded sticker
    cv2.rectangle(patch, (30, 4), (465, 119), 225, -1)
    cv2.rectangle(patch, (4, 30), (490, 93), 225, -1)
    for cx, cy in ((30, 30), (465, 30), (30, 93), (465, 93)):
        cv2.circle(patch, (cx, cy), 26, 225, -1)
    return patch


def test_paper_only_keeps_print_that_touches_the_edge_of_the_paper():
    """paper_only painted everything outside the eroded outline of the largest bright component: a leading digit
    printed against the sticker's edge was painted paper-white, so '12/28/2026' could read '2/28/2026' at every print
    scale. Now the outline is the paper's convex hull (only its 2 px anti-aliased rim is painted) and such print is
    reported by print_runs_off before the read (NG 26)."""
    patch = _sticker_patch()
    patch[45:82, 1:10] = 20                                         # the '1' of 12/28/2026, printed over the edge
    cv2.putText(patch, "2/28/2026", (22, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 20, 4)
    out = T.paper_only(patch)
    kept = (slice(45, 82), slice(6, 10))                            # on the sticker, inside the 2 px rim
    assert (out[kept] < 100).sum() == (patch[kept] < 100).sum(), "the leading '1' was painted white"
    assert T.print_runs_off(patch), "print over the sticker's edge must be reported"
    clean = _sticker_patch()
    cv2.putText(clean, "12/28/2026", (40, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 20, 4)
    assert not T.print_runs_off(clean)


# F8 ------------------------------------------------------------------------------------------------------------
def test_an_exclusion_that_cannot_be_applied_is_a_configuration_error_not_silently_ignored():
    """code.find exclude_tools reads ctx.upstream, which only holds tools executed BEFORE this one (executor plan
    order: list order within fixture chains). Listed after the sticker search, the label search has no result yet,
    the exclusion is skipped without a word and the sticker search lands on the Data Matrix label (what
    exclude_tools exists to prevent). Fail safe: ERROR (NOT_EVALUATED), or run the excluded tool first."""
    img = _place(_place(_dark_clutter(23), _label("26241A63034581AW000039", scale=1), 600, 760), _sticker(),
                 1140, 410, 70.0)
    dm = tool("dm", "code.find", _whole(img), params={"kinds": "labels", "min_area_mm2": 5500 / S ** 2})
    st = tool("st", "code.find", _whole(img), params={"kinds": "labels", "exclude_tools": ["dm"]})
    prog = Program(number=1, name="order", tools=[st, dm])          # sticker search listed first
    ex = engine.execute(prog, {"main": img}, px_per_mm={"main": S})
    res = {t.tool_id: t for t in ex.tools}
    # with dm listed first the exclusion applies and st counts 1 candidate (tests/test_tools_code.py asserts this)
    assert res["st"].status == ToolStatus.ERROR or res["st"].values.get("count") == 1, (res["st"].status,
                                                                                         res["st"].values)


def test_an_exclusion_naming_a_tool_that_does_not_exist_is_a_configuration_error():
    img = _place(_dark_clutter(23), _sticker(), 1140, 410, 70.0)
    st = tool("st", "code.find", _whole(img), params={"kinds": "labels", "exclude_tools": ["dm_fnid"]})   # typo
    res = run_tool(img, st, px_per_mm=S)
    assert res.status == ToolStatus.ERROR, (res.status, res.message)


# F11 -----------------------------------------------------------------------------------------------------------
def test_a_date_whose_first_digit_is_cut_by_the_label_edge_is_never_read_as_another_date():
    """Real Tesseract. A sticker printed '12/28/2026' with the '1' over the die-cut edge is read '2/28/2026',
    confirmed by both print scales and OK; with e6bbe3f's date_max_future_days = 1 (program 12) the true date would
    be NG 25 (36 days ahead) but the truncated one passes. Same result with or without paper_only. Fail safe: a
    matched date that touches the edge of its label region is not accepted (NG or NOT_EVALUATED)."""
    import pytest
    if T.find_tesseract() is None:
        pytest.skip("Tesseract not installed")
    p = np.full((124, 495), 40, np.uint8)
    cv2.rectangle(p, (30, 4), (465, 119), 225, -1)
    cv2.rectangle(p, (4, 30), (490, 93), 225, -1)
    for c in ((30, 30), (465, 30), (30, 93), (465, 93)):
        cv2.circle(p, c, 26, 225, -1)
    cv2.putText(p, "12/28/2026", (-7, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 20, 4)   # the '1' runs over the edge
    img = np.clip(np.random.default_rng(3).normal(45, 6, (500, 800)), 0, 255).astype(np.uint8)
    img[200:324, 150:645] = p
    res = run_tool(img, tool("t", "text.read", roi_rect(399.5, 249.5, 800, 500),
                             params={"search": "labels", "orientation": "upright", "charset": "dates",
                                     "pattern": "date", "confirm": 2, "max_labels": 2, "paper_only": True}),
                   px_per_mm=1.0)
    assert res.status == ToolStatus.NG and res.reason == T.R_CUT_PRINT, (res.status, res.message, res.values)
    assert not (res.status == ToolStatus.OK and res.values.get("date") == "2/28/2026"), res.values
