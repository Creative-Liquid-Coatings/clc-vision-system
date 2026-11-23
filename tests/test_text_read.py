"""text.read (Tesseract CLI OCR, lane PAINT-OCR 2026-11-21): label finding, orientation, parsing, failure modes,
the real black arch panel close-up and the aimed close-up path. OCR tests skip when Tesseract is not installed."""
from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision import engine
from clcvision.model.program import AimSpec, CameraRole, Program
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import roi_rect, run_tool, tool
from clcvision.tools import text as T

LABEL_SHOT = Path(r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision\p2c\shots\black-label-z14000.png")
needs_ocr = pytest.mark.skipif(T.find_tesseract() is None, reason="Tesseract OCR not installed")
DATES = {"search": "labels", "charset": "dates", "pattern": "date_time"}


def label_patch(lines=("9/8/2026", "9:08:23PM", "CLC"), scale: float = 1.1) -> np.ndarray:
    patch = np.full((44 * len(lines) + 30, 330), 232, np.uint8)
    for i, line in enumerate(lines):
        cv2.putText(patch, line, (18, 46 + 44 * i), cv2.FONT_HERSHEY_SIMPLEX, scale, 25, 2, cv2.LINE_AA)
    return patch


def paste(scene: np.ndarray, patch: np.ndarray, centre: tuple[float, float], angle: float) -> np.ndarray:
    """Paste patch turned by angle (deg, counter-clockwise on screen) centred at centre."""
    h, w = patch.shape
    rot = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    cos, sin = abs(rot[0, 0]), abs(rot[0, 1])
    bw, bh = int(h * sin + w * cos) + 2, int(h * cos + w * sin) + 2
    rot[0, 2] += bw / 2.0 - w / 2.0
    rot[1, 2] += bh / 2.0 - h / 2.0
    turned = cv2.warpAffine(patch, rot, (bw, bh), flags=cv2.INTER_CUBIC, borderValue=0)
    mask = cv2.warpAffine(np.full_like(patch, 255), rot, (bw, bh), flags=cv2.INTER_NEAREST, borderValue=0) > 0
    x0, y0 = int(centre[0] - bw / 2), int(centre[1] - bh / 2)
    view = scene[y0:y0 + bh, x0:x0 + bw]
    view[mask] = turned[mask]
    return scene


def dark_scene(h: int = 700, w: int = 900, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return np.clip(rng.normal(45, 6, (h, w)), 0, 255).astype(np.uint8)


def whole(img: np.ndarray):
    h, w = img.shape[:2]
    return roi_rect((w - 1) / 2.0, (h - 1) / 2.0, w, h)


def read(img: np.ndarray, **params):
    return run_tool(img, tool("t", "text.read", whole(img), params=params), px_per_mm=1.0)


# ------------------------------------------------------------------ parsing / summary (no OCR)
def test_dates_and_times_are_parsed_and_impossible_values_rejected():
    p = T.parse_date_time("CLC 9/8/2026 9:08:23PM")
    assert (p["date"], p["time"]) == ("9/8/2026", "9:08:23 PM") and p["when"].hour == 21
    assert T.parse_date_time("13/40/2026 13:61PM") == {"date": None, "time": None, "when": None}
    assert T.parse_date_time("8/25/2026 3 : 04 AM")["time"] == "3:04 AM"
    assert T.text_matches("8/25/2026", "date", None) and not T.text_matches("8/25/2026", "date_time", None)
    import re
    assert T.text_matches("PT 0135 6769", "regex", re.compile(r"PT01356769"))   # OCR split the word


def test_latest_label_wins_and_unread_labels_make_it_uncertain():
    def r(i, text):
        return T.Reading(i, 0, text, 90.0, True, T.parse_date_time(text))
    a, b, c = r(0, "8/21/2026 4:46:10PM"), r(1, "9/8/2026 9:08:23PM"), r(2, "8/25/2026 3:04:00PM")
    newest, complete = T.latest_summary([a, b, c], 3)
    assert newest is b and complete
    assert T.latest_summary([a, b], 3) == (b, False)                       # a third label gave no date
    same_day = r(2, "9/8/2026")
    assert T.latest_summary([b, same_day], 2)[1] is False                   # same day, time unread: undecided


def test_a_lone_label_is_found_with_its_angle_and_size():
    scene = paste(dark_scene(), label_patch(), (450, 350), 30)
    regions = T.find_labels(scene)
    assert len(regions) == 1
    r = regions[0]
    assert abs(r.cx - 450) < 8 and abs(r.cy - 350) < 8
    assert abs(r.length - 330) < 20 and abs(r.width - label_patch().shape[0]) < 16
    assert abs(((r.angle + 30 + 90) % 180) - 90) < 4                       # turning by angle makes it level


def test_crossed_labels_are_split_into_two():
    scene = paste(dark_scene(), label_patch(), (450, 330), 0)
    scene = paste(scene, label_patch(("8/25/2026", "3:04:11PM", "CLC")), (450, 360), 70)
    regions = T.find_labels(scene)
    assert len(regions) == 2
    angles = sorted(((r.angle + 90) % 180) - 90 for r in regions)
    assert abs(angles[0] - (-70)) < 6 and abs(angles[1]) < 6


def test_no_paper_no_label():
    assert T.find_labels(dark_scene()) == []


def test_bad_regex_is_a_parameter_error():
    res = read(dark_scene(), pattern="regex", expected_regex="([")
    assert res.status == ToolStatus.ERROR and res.reason == 93 and "regular expression" in res.message


# ------------------------------------------------------------------ failure modes (no real OCR needed)
def test_missing_tesseract_is_an_error_not_a_pass(monkeypatch, tmp_path):
    monkeypatch.setenv(T.TESSERACT_ENV, str(tmp_path / "nope.exe"))
    scene = paste(dark_scene(), label_patch(), (450, 350), 0)
    res = read(scene, **DATES)
    assert res.status == ToolStatus.ERROR and res.reason == T.R_OCR and "not installed" in res.message


def test_ocr_timeout_is_an_error(monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(cmd="tesseract", timeout=k.get("timeout"))
    monkeypatch.setattr(T, "find_tesseract", lambda: "tesseract")
    monkeypatch.setattr(T.subprocess, "run", slow)
    res = read(paste(dark_scene(), label_patch(), (450, 350), 0), **DATES, timeout_s=0.5)
    assert res.status == ToolStatus.ERROR and res.reason == T.R_OCR and "longer than 0.5 s" in res.message


def test_no_label_is_ng_unless_optional():
    assert read(dark_scene(), **DATES).reason == T.R_NO_LABEL
    assert read(dark_scene(), **DATES, presence="if_present").status == ToolStatus.OK


def test_nothing_is_cached_between_reads(monkeypatch):
    """A failing read after a good one must fail: no earlier text may stand in."""
    calls = []

    def fake(image, psm, allow, timeout_s):
        calls.append(1)
        if len(calls) == 1:
            words = [T.Word("9/8/2026", 95, 10, T.PANEL_GAP + 5, 80, 20, (1, 1, 1)),
                     T.Word("9:08:23PM", 95, 10, T.PANEL_GAP + 30, 80, 20, (1, 1, 2))]
            return words, 1.0
        return [], 1.0
    monkeypatch.setattr(T, "run_tesseract", fake)
    scene = paste(dark_scene(), label_patch(), (450, 350), 0)
    assert read(scene, **DATES).status == ToolStatus.OK
    second = read(scene, **DATES)
    assert second.status == ToolStatus.NG and second.reason == T.R_NO_TEXT and len(calls) == 2


# ------------------------------------------------------------------ real OCR
@needs_ocr
@pytest.mark.skipif(not LABEL_SHOT.is_file(), reason="black-label close-up not available")
def test_black_arch_panel_close_up_reads_the_top_label_date_and_time():
    img = cv2.imread(str(LABEL_SHOT))
    res = read(img, **DATES)
    assert res.status == ToolStatus.OK, res.message
    assert res.values["latest"] == "9/8/2026 9:08:23 PM"
    assert res.values["date"] == "9/8/2026" and res.values["time"] == "9:08:23 PM"
    assert res.values["regions"] == 3                         # the two lower labels are crossed and half covered
    assert res.values["latest_complete"] == "no"              # the bottom label's date is hidden: say so
    assert res.values["ocr_ms"] < 3000 and res.time_ms < 5000


@needs_ocr
@pytest.mark.parametrize("angle", [0, 35, 90, 160, 200, 270])
def test_synthetic_labels_read_at_any_rotation(angle):
    scene = paste(dark_scene(), label_patch(), (450, 350), angle)
    res = read(scene, **DATES)
    assert res.status == ToolStatus.OK, (angle, res.message, res.values.get("texts"))
    assert res.values["latest"] == "9/8/2026 9:08:23 PM"


@needs_ocr
@pytest.mark.parametrize("angle", [12, -20, 180])
def test_roi_mode_deskews_plain_print(angle):
    page = np.full((500, 700), 235, np.uint8)
    page = paste(page, label_patch(("LOT 4471", "8/25/2026"), 1.2), (350, 250), angle)
    res = read(page, pattern="regex", expected_regex=r"LOT\s?4471", charset="label")
    assert res.status == ToolStatus.OK, (angle, res.values.get("texts"))
    assert "8/25/2026" in res.values["text"]


@needs_ocr
def test_text_in_the_wrong_form_is_ng():
    scene = paste(dark_scene(), label_patch(), (450, 350), 0)
    res = read(scene, search="labels", pattern="regex", expected_regex=r"PT0\d{7}")
    assert res.status == ToolStatus.NG and res.reason == T.R_NO_MATCH and res.values["count"] == 1


def overview_with_label() -> np.ndarray:
    """A 480 x 270 overview: textured dark part with one small printed label (like tests/test_runtime_aim.world)."""
    rng = np.random.default_rng(5)
    _, xs = np.mgrid[0:270, 0:480].astype(np.float32)
    img = np.clip(80 + 15 * np.sin(xs / 23.0) + rng.normal(0, 4, (270, 480)), 0, 255).astype(np.uint8)
    img[160:200, 100:170] = 225
    for k in range(3):
        img[166 + 10 * k:171 + 10 * k, 106:164:3] = 40                      # lines of print
    return img


@needs_ocr
def test_text_read_on_an_aimed_close_up_like_code_read():
    """code.find (kinds = labels) finds the sticker in the overview; text.read names the aimed camera role and reads
    the close-up - the same wiring as code.read on CameraRole.aim (runtime/aim.py grabs the close-up)."""
    close = paste(dark_scene(1080, 1920), label_patch(), (900, 560), 15)
    find = tool("find", "code.find", roi_rect(239.5, 134.5, 480, 270), params={"kinds": "labels"})
    ocr = tool("ocr", "text.read", roi_rect(959.5, 539.5, 1920, 1080), camera_role="zoom", params=DATES)
    aim = AimSpec(target_tool="find", zoom=14000, pan_px_per_deg=30.0, tilt_px_per_deg=-29.0, settle_ms=0,
                  max_settle_ms=2000)
    prog = Program(number=41, name="Label dates", max_cycle_ms=30000,
                   cameras=[CameraRole(role="main"), CameraRole(role="zoom", aim=aim)], tools=[ocr, find])
    ex = engine.execute(prog, {"main": overview_with_label(), "zoom": close})
    by_id = {t.tool_id: t for t in ex.tools}
    assert by_id["find"].status == ToolStatus.OK and by_id["find"].values["kind"] == "label"
    assert by_id["ocr"].status == ToolStatus.OK and by_id["ocr"].values["latest"] == "9/8/2026 9:08:23 PM"
    assert TotalStatus(ex.total) == TotalStatus.OK
    missing = engine.execute(prog, {"main": overview_with_label()})
    assert {t.tool_id: t for t in missing.tools}["ocr"].status == ToolStatus.ERROR     # no close-up: never a pass


# ------------------------------------------------------------------ confirm: two print scales must agree (2026-11-22)
def _reading(variant: int, text: str, region: int = 0, turn: int = 0) -> T.Reading:
    return T.Reading(region, turn, text, 80.0, T.text_matches(text, "date", None), T.parse_date_time(text), variant)


def test_a_date_is_confirmed_only_when_both_print_scales_agree():
    agree = [_reading(0, "9/1/2026 2:40:08PM"), _reading(1, "9/1/2026 2:40:08PM")]
    chosen, disagree = T.confirmed_readings(agree, "date", None, 2)
    assert [r.parsed["date"] for r in chosen] == ["9/1/2026"] and disagree == []
    misread = [_reading(0, "9/4/2026"), _reading(1, "9/1/2026")]     # live 2026-11-22: one read gave 4 for 1
    assert T.confirmed_readings(misread, "date", None, 2) == ([], ["9/4/2026 vs 9/1/2026"])
    half = [_reading(0, "9/1/2026"), _reading(1, "9/1/20")]           # the other scale gave no date at all
    assert T.confirmed_readings(half, "date", None, 2) == ([], ["9/1/2026 vs (no match)"])
    junk = [_reading(0, "S8 1T"), _reading(1, "P 7")]                  # no date in either: nothing to confirm
    assert T.confirmed_readings(junk, "date", None, 2) == ([], [])
    other = [_reading(0, "9/1/2026"), _reading(1, "9/1/2026"), _reading(0, "9/7/2026", region=1),
             _reading(1, "9/2/2026", region=1)]                     # a second region that disagrees is not accepted
    chosen, disagree = T.confirmed_readings(other, "date", None, 2)
    assert [(r.region, r.parsed["date"]) for r in chosen] == [(0, "9/1/2026")] and disagree == ["9/7/2026 vs 9/2/2026"]


@needs_ocr
def test_a_clean_label_is_confirmed_at_two_print_scales():
    res = read(paste(dark_scene(), label_patch(), (450, 350), 25), confirm=2, **DATES)
    assert res.status == ToolStatus.OK, res.message
    assert res.values["confirmed"] == "yes" and res.values["date"] == "9/8/2026"


@needs_ocr
def test_reads_that_disagree_are_ng_24_never_a_read(monkeypatch):
    monkeypatch.setattr(T, "unconfirmed_regions", lambda *a, **k: {0: ["9/4/2026 vs 9/1/2026"]})
    res = read(paste(dark_scene(), label_patch(), (450, 350), 0), confirm=2, **DATES)
    assert res.status == ToolStatus.NG and res.reason == T.R_UNCONFIRMED and "9/4/2026 vs 9/1/2026" in res.message
    assert res.values["confirmed"] == "no" and "date" not in res.values


def test_paper_only_paints_the_part_around_a_rounded_sticker_white():
    # Midnight part, 2026-11-22: dark part corners inside a rounded sticker's rectangle broke the date read.
    import cv2 as _cv2
    from clcvision.tools.text import paper_only
    patch = np.full((124, 495), 40, np.uint8)                       # dark part
    _cv2.rectangle(patch, (30, 4), (465, 119), 225, -1)             # the sticker body ...
    _cv2.rectangle(patch, (4, 30), (490, 93), 225, -1)
    for cx, cy in ((30, 30), (465, 30), (30, 93), (465, 93)):     # ... with rounded corners
        _cv2.circle(patch, (cx, cy), 26, 225, -1)
    _cv2.putText(patch, "7/28/2026", (60, 70), _cv2.FONT_HERSHEY_SIMPLEX, 1.4, 20, 4)
    out = paper_only(patch)
    assert out[1, 1] > 200 and out[122, 493] > 200                  # the corners are paper-white now
    assert (out[40:90, 60:300] < 100).sum() == (patch[40:90, 60:300] < 100).sum()   # the print is untouched


def test_paper_only_leaves_light_print_on_dark_paper_alone():
    from clcvision.tools.text import paper_only
    import cv2 as _cv2
    patch = np.full((124, 495), 30, np.uint8)
    _cv2.putText(patch, "7/28/2026", (60, 70), _cv2.FONT_HERSHEY_SIMPLEX, 1.4, 230, 4)
    assert np.array_equal(paper_only(patch), patch)


@needs_ocr
def test_a_date_out_of_range_is_ng(monkeypatch):
    # 2026-11-22 ("no false positives"): a sticker date in the future, or older than the program allows, is NG
    # (reason 25) instead of passing on its form alone. Without limits nothing changes.
    from datetime import date
    img = paste(dark_scene(), label_patch(("7/28/2026", "6:27:24PM", "CLC")), (450, 350), 0.0)
    monkeypatch.setattr(T, "_today", lambda: date(2026, 11, 22))
    ok = read(img, **DATES, date_max_future_days=1.0, date_max_age_days=365.0)
    assert ok.status == ToolStatus.OK and ok.values["date"] == "7/28/2026" and ok.values["date_age_days"] == 117
    old = read(img, **DATES, date_max_age_days=30.0)
    assert old.status == ToolStatus.NG and old.reason == T.R_DATE_RANGE
    monkeypatch.setattr(T, "_today", lambda: date(2026, 7, 1))
    future = read(img, **DATES, date_max_future_days=1.0)
    assert future.status == ToolStatus.NG and future.reason == T.R_DATE_RANGE
    assert read(img, **DATES).status == ToolStatus.OK


def test_a_view_the_shared_read_missed_is_read_again_on_its_own(monkeypatch):
    # Live 2026-11-22: 4 of 30 sharp sticker close-ups were rejected as "7/28/2026 vs (no match)"; read on their own
    # the missing views gave the same date. Only a view whose other print scales agree is read again.
    calls = []

    def fake(image, psm, allow, timeout_s):
        calls.append(image.shape)
        return [T.Word("7/28/2026", 90.0, 0, 0, 10, 10, (1, 1, 1))], 5.0

    monkeypatch.setattr(T, "run_tesseract", fake)
    views = [np.zeros((10, 10), np.uint8), np.ones((12, 10), np.uint8)]
    readings = [_reading(0, "7/28/2026 6:27:24PM"), _reading(1, "7/28 2026")]
    assert T.reread_unmatched(views, readings, "date", None, 11, "", 5.0) == 1
    assert calls == [(12, 10)]                                       # only the view that was missed
    chosen, disagree = T.confirmed_readings(readings, "date", None, 2)
    assert [r.parsed["date"] for r in chosen] == ["7/28/2026"] and disagree == []
    calls.clear()
    conflict = [_reading(0, "9/4/2026"), _reading(1, "9/1/2026")]       # two different dates: never read again
    assert T.reread_unmatched(views, conflict, "date", None, 11, "", 5.0) == 0 and calls == []
    assert T.confirmed_readings(conflict, "date", None, 2) == ([], ["9/4/2026 vs 9/1/2026"])


def test_a_re_read_that_finds_another_date_still_disagrees(monkeypatch):
    monkeypatch.setattr(T, "run_tesseract", lambda *a: ([T.Word("7/23/2026", 90.0, 0, 0, 10, 10, (1, 1, 1))], 5.0))
    readings = [_reading(0, "7/28/2026"), _reading(1, "")]
    assert T.reread_unmatched([np.zeros((5, 5), np.uint8)] * 2, readings, "date", None, 11, "", 5.0) == 1
    assert T.confirmed_readings(readings, "date", None, 2) == ([], ["7/28/2026 vs 7/23/2026"])


def test_a_print_size_that_misreads_is_replaced_by_the_next_size(monkeypatch):
    # Live 2026-11-22, result 619: at print size 1.15 Tesseract read the sticker as 7128/2026 ('1' for '/') every time;
    # the next size (0.85) read 7/28/2026, which agrees with size 1.0: confirmed by two sizes.
    answers = iter(["7128/2026 6:27:24PM", "7/28/2026 6:27:24PM"])          # the re-read alone, then size 0.85
    monkeypatch.setattr(T, "run_tesseract", lambda *a: ([T.Word(w, 90.0, 0, 0, 10, 10, (1, 1, 1))
                                                         for w in next(answers).split()], 5.0))
    rendered = []
    readings = [_reading(0, "7/28/2026 6:27:24PM"), _reading(1, "7128/2026 6:27:24PM")]
    views = [np.zeros((5, 5), np.uint8)] * 2
    n = T.reread_unmatched(views, readings, "date", None, 11, "", 5.0, regions={0},
                           render=lambda region, turn, scale: rendered.append(scale) or np.zeros((6, 6), np.uint8))
    assert n == 2 and rendered == [T.CONFIRM_SCALES[2]]
    chosen, disagree = T.confirmed_readings(readings, "date", None, 2)
    assert [r.parsed["date"] for r in chosen] == ["7/28/2026"] and disagree == []


def test_a_third_size_that_reads_another_date_is_a_disagreement(monkeypatch):
    answers = iter(["7128/2026", "7/23/2026"])
    monkeypatch.setattr(T, "run_tesseract", lambda *a: ([T.Word(next(answers), 90.0, 0, 0, 10, 10, (1, 1, 1))], 5.0))
    readings = [_reading(0, "7/28/2026"), _reading(1, "7128/2026")]
    T.reread_unmatched([np.zeros((5, 5), np.uint8)] * 2, readings, "date", None, 11, "", 5.0,
                       render=lambda *a: np.zeros((6, 6), np.uint8))
    assert T.confirmed_readings(readings, "date", None, 2) == ([], ["7/28/2026 vs 7/23/2026"])
