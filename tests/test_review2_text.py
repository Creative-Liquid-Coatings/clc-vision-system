"""Lane REVIEW2 findings (night of 2026-11-22), merged by Jarvis; R2 adapted to die_cut_ends, R4 to all_labels_read.
Lane REVIEW2 (2026-11-22 night): failing tests for text.read paper_only / print_runs_off (d354302), the third
print size (fdef7f4) and the date range check (e6bbe3f). Run from the repo root:
    python -m pytest -o addopts="" -q -p no:cacheprovider <this file>
Tests marked needs_ocr use the real Tesseract (skip without it); the others are deterministic.

The scene: program 12's sticker_date settings (labels, date, confirm 2, psm 11, char height 32, future limit 1 day,
paper_only) on a rounded date sticker printed 12/28/2026. On 2026-11-22 that date is 36 days in the future, so the
only correct verdicts are NG (25 out of range, or 24 / 26 / 21 when the print cannot be trusted). OK means the tool
accepted another date than the one printed."""
from __future__ import annotations

from datetime import date

import cv2
import numpy as np
import pytest

from clcvision.model.status import ToolStatus
from clcvision.testing.programs import roi_rect, run_tool, tool
from clcvision.tools import text as T

needs_ocr = pytest.mark.skipif(T.find_tesseract() is None, reason="Tesseract OCR not installed")
P12 = {"search": "labels", "pattern": "date", "charset": "dates", "presence": "required", "max_labels": 2,
       "confirm": 2, "psm": 11, "char_height_px": 32.0, "date_max_future_days": 1.0, "paper_only": True}
ROI = roi_rect(959.5, 539.5, 900.0, 900.0)          # program 12's sticker_date ROI on the 1920 x 1080 close-up


def sticker(lines=("12/28/2026", "6:27:24PM"), w=495, h=124, x0=40, scale=1.25, thick=3) -> np.ndarray:
    """A rounded white date sticker (paper 228) on the black part (40), laid out like the CLC sticker."""
    p = np.full((h, w), 40, np.uint8)
    r = 26
    cv2.rectangle(p, (r + 4, 4), (w - r - 5, h - 5), 228, -1)
    cv2.rectangle(p, (4, r + 4), (w - 5, h - r - 5), 228, -1)
    for cx, cy in ((r + 4, r + 4), (w - r - 5, r + 4), (r + 4, h - r - 5), (w - r - 5, h - r - 5)):
        cv2.circle(p, (cx, cy), r, 228, -1)
    cv2.putText(p, lines[0], (x0, 52), cv2.FONT_HERSHEY_SIMPLEX, scale, 25, thick, cv2.LINE_AA)
    cv2.putText(p, lines[1], (x0, 100), cv2.FONT_HERSHEY_SIMPLEX, scale, 25, thick, cv2.LINE_AA)
    cv2.putText(p, "CLC", (w - 110, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 25, 2, cv2.LINE_AA)
    return p


def small_sticker() -> np.ndarray:
    """The same sticker at the size program 12's zoom-12000 close-ups show it (about 305 x 77 px, live results 650+)."""
    return cv2.resize(sticker(), (305, 77), interpolation=cv2.INTER_AREA)


def shade(p: np.ndarray, x_edge: float, factor: float, soft: float = 0.0) -> np.ndarray:
    """Light falling off toward the sticker's left end: everything left of x_edge is factor times as bright (soft:
    width of the transition in px). factor 0.8 = the left end is 20 % darker than the rest."""
    xs = np.arange(p.shape[1], dtype=np.float32)
    k = np.where(xs < x_edge, factor, 1.0) if soft <= 0 else factor + (1 - factor) / (1 + np.exp(-(xs - x_edge) / soft))
    return np.clip(p.astype(np.float32) * k[None, :], 0, 255).astype(np.uint8)


def close_up(patch: np.ndarray, angle: float) -> np.ndarray:
    """1920 x 1080 close-up: textured dark part with the sticker turned by angle (deg) in the middle."""
    scene = np.clip(np.random.default_rng(3).normal(45, 6, (1080, 1920)), 0, 255).astype(np.uint8)
    h, w = patch.shape
    rot = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    cos, sin = abs(rot[0, 0]), abs(rot[0, 1])
    bw, bh = int(h * sin + w * cos) + 2, int(h * cos + w * sin) + 2
    rot[0, 2] += bw / 2.0 - w / 2.0
    rot[1, 2] += bh / 2.0 - h / 2.0
    turned = cv2.warpAffine(patch, rot, (bw, bh), flags=cv2.INTER_CUBIC, borderValue=0)
    mask = cv2.warpAffine(np.full_like(patch, 255), rot, (bw, bh), flags=cv2.INTER_NEAREST, borderValue=0) > 0
    x0, y0 = int(960 - bw / 2), int(540 - bh / 2)
    view = scene[y0:y0 + bh, x0:x0 + bw]
    view[mask] = turned[mask]
    return scene


def sticker_date(img: np.ndarray, monkeypatch, **over):
    monkeypatch.setattr(T, "_today", lambda: date(2026, 11, 22))
    return run_tool(img, tool("sticker_date", "text.read", ROI, camera_role="sticker", params={**P12, **over}),
                    px_per_mm=1.0)


def tool_patches(img: np.ndarray, monkeypatch) -> list[tuple[np.ndarray, np.ndarray, bool]]:
    """(patch, paper_only(patch), print_runs_off(patch)) for every label text.read cuts in program 12's ROI, captured
    inside the tool itself (same crop, same rounding). Tesseract is replaced by a reader that sees nothing, so this
    needs no OCR; only the captured patches matter."""
    seen: list[tuple[np.ndarray, np.ndarray, bool]] = []
    real_paper_only, real_cut = T.paper_only, T.print_runs_off
    cut_of: dict[int, bool] = {}

    def cut(patch, *a, **k):
        flag = real_cut(patch, *a, **k)
        cut_of[id(patch)] = flag
        return flag

    def paper(patch, *a, **k):
        out = real_paper_only(patch, *a, **k)
        seen.append((patch.copy(), out.copy(), cut_of.get(id(patch), False)))
        return out

    monkeypatch.setattr(T, "print_runs_off", cut)
    monkeypatch.setattr(T, "paper_only", paper)
    monkeypatch.setattr(T, "run_tesseract", lambda picture, psm, allow, timeout_s: ([], 1.0))
    sticker_date(img, monkeypatch)
    assert seen, "precondition: text.read cut at least one label patch"
    return seen


# ---------------------------------------------------------------------------------------------- R1 (HIGH)
def test_paper_only_paints_the_outside_with_the_paper_level_next_to_it_not_the_brightest_paper(monkeypatch):
    """paper_only fills everything outside the paper hull (corners, 2 px rim) with ONE value, the 90th percentile of
    the whole sticker. Where the sticker is a little darker (light falling off toward one end: here 25 %), that paint
    is much brighter than the paper beside it, and clean_view's adaptive threshold turns the step into a black
    bracket hugging the first character (see the REPORT, R1). No OCR needed: the painted pixels next to the shaded
    end must stay close to the paper level there."""
    patch, out, _ = tool_patches(close_up(shade(sticker(), 60, 0.75, soft=3.0), 0.0), monkeypatch)[0]
    painted = out != patch
    assert painted.any(), "precondition: paper_only painted the corners and rim"
    left = np.zeros_like(painted)
    left[:, :20] = True                                            # the shaded left end of the sticker
    kept = (~painted) & left & (patch > 120)                       # paper (not print) in the shaded end
    step = float(np.median(out[painted & left])) - float(np.median(patch[kept]))
    assert step < 25.0, f"paint is {step:.0f} grey levels brighter than the paper beside it"


@needs_ocr
@pytest.mark.parametrize("make,x_edge,factor,soft,angle", [
    (small_sticker, 58 * 305 / 495, 0.8, 3 * 305 / 495, -68.5),    # live size and angle, left end 20 % darker
    (small_sticker, 54 * 305 / 495, 0.7, 3 * 305 / 495, 25.0),
    (sticker, 60, 0.65, 0.0, 0.0),
])
def test_a_slightly_darker_sticker_end_never_turns_12_28_into_an_accepted_2_28(monkeypatch, make, x_edge, factor,
                                                                               soft, angle):
    """Real Tesseract, program 12 settings. With paper_only the leading '1' is lost and 2/28/2026 is read and
    confirmed at both print sizes: OK. The same image with paper_only off is NG 25 (36 days in the future)."""
    img = close_up(shade(make(), x_edge, factor, soft), angle)
    off = sticker_date(img, monkeypatch, paper_only=False)
    assert off.status == ToolStatus.NG, ("precondition: without paper_only the date is rejected", off.message)
    res = sticker_date(img, monkeypatch)
    assert res.status != ToolStatus.OK, (res.values.get("date"), res.values.get("texts"), res.values.get("confirmed"))


# ---------------------------------------------------------------------------------------------- R2 (HIGH)
def test_print_cut_by_the_label_region_where_the_paper_continues_is_reported(monkeypatch):
    """A shadow over the sticker's left end (55 %) makes find_labels stop the label at the shadow (paper_mask Otsu),
    right through the '1' of 12/28/2026 and the '6' of 6:27:24PM; the cut remnants are too short for print_runs_off.
    Adapted by the lead: the cut is caught by die_cut_ends (the sticker's rounded corners must show at both ends of
    the region), so the tool answers NG 26 even when the OCR reads the cut date at both sizes. No OCR needed."""
    img = close_up(shade(sticker(), 56, 0.55), 0.0)
    patch, _, _ = tool_patches(img, monkeypatch)[0]
    assert patch.shape[1] < 470, "precondition: the label region stops at the shadow (the sticker is 495 px long)"
    assert not T.die_cut_ends(patch)
    _fake_ocr(monkeypatch, ["2/28/2026 6:27:24PM"] * 16)
    res = sticker_date(img, monkeypatch)
    assert res.status == ToolStatus.NG and res.reason == T.R_CUT_PRINT, (res.status, res.reason, res.message)


@needs_ocr
def test_a_shadowed_sticker_end_cut_off_by_the_label_search_is_never_read_as_another_date(monkeypatch):
    """Real Tesseract, live size: with the left end 50 % darker the label region starts after the '1'; 2/28/2026 is
    read and confirmed, print_runs_off stays silent, OK (paper_only on and off alike)."""
    img = close_up(shade(small_sticker(), 62 * 305 / 495, 0.5, 3 * 305 / 495), 0.0)
    res = sticker_date(img, monkeypatch)
    assert res.status != ToolStatus.OK, (res.values.get("date"), res.values.get("texts"), res.values.get("confirmed"))


# ---------------------------------------------------------------------------------------------- R5 (LOW)
def test_the_confirming_print_sizes_are_really_different_sizes():
    """confirm = 2 (and fdef7f4's third size) compare reads at 1.0 / 1.15 / 0.85 of char_height_px. clean_view
    clips the scale factor to [0.5, 3.0], so print taller than about 74 px (or shorter than about 9 px) gives the same
    picture size at every 'print size': the two reads see the same pixels and a deterministic misread is
    'confirmed'. Expected: different sizes, or the confirmation refuses (NG 24) - here the sizes are compared."""
    big = np.full((260, 900), 228, np.uint8)
    cv2.putText(big, "12/28/2026", (20, 170), cv2.FONT_HERSHEY_SIMPLEX, 3.6, 25, 9, cv2.LINE_AA)   # ~90 px capitals
    sizes = {T.clean_view(big, 32.0 * s).shape for s in T.CONFIRM_SCALES}
    assert len(sizes) == len(T.CONFIRM_SCALES), f"print sizes collapse to {sizes}"


# ---------------------------------------------------------------------------------------------- R4 (MEDIUM)
def _fake_ocr(monkeypatch, texts):
    """texts[i] is what Tesseract 'reads' in the i-th stacked view (order: region, print scale, turn)."""
    seen = {}
    real_stack = T.stack_views

    def stack(views):
        picture, spans = real_stack(views)
        seen["spans"] = spans
        return picture, spans

    def ocr(picture, psm, allow, timeout_s):
        words = []
        for i, (top, bottom) in enumerate(seen.get("spans", [])):
            for j, token in enumerate((texts[i] if i < len(texts) else "").split()):
                words.append(T.Word(token, 90.0, 10 + 120 * j, top + 2, 100, max(4, bottom - top - 4), (i + 1, 1, 1)))
        return words, 1.0

    monkeypatch.setattr(T, "stack_views", stack)
    monkeypatch.setattr(T, "run_tesseract", ocr)


def test_a_second_printed_label_that_gives_no_date_is_not_silently_dropped(monkeypatch):
    """confirm >= 2: chosen = confirmed, so a label whose print gave no date at any size disappears (count 1) and the
    part passes on the other label's date; latest_complete = 'no' is the only trace, and on program 12 it is 'no' on
    every live result (the metal clip is always region 2), so nobody can see it. Here both regions are printed
    paper labels; the second (the newer sticker, smeared) gives text but never a date."""
    scene = np.clip(np.random.default_rng(3).normal(45, 6, (700, 900)), 0, 255).astype(np.uint8)
    for cy in (180, 480):
        patch = np.full((120, 330), 232, np.uint8)
        cv2.putText(patch, "8/1/2026", (18, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.1, 25, 2, cv2.LINE_AA)
        scene[cy - 60:cy + 60, 285:615] = patch
    _fake_ocr(monkeypatch, ["8/1/2026", "8/1/2026",            # region 0: the old sticker, both sizes agree
                            "8I1I2O2G", "8I1I2O2G"])           # region 1: printed, but never a date
    res = run_tool(scene, tool("t", "text.read", roi_rect(449.5, 349.5, 900, 700),
                               params={"search": "labels", "orientation": "upright", "charset": "dates",
                                       "pattern": "date", "confirm": 2, "max_labels": 2,
                                       "all_labels_read": True}), px_per_mm=1.0)       # lead: opt-in parameter
    assert res.values.get("regions") == 2, res.values
    assert res.status != ToolStatus.OK, (res.status, res.values.get("count"), res.values.get("latest_complete"))


# ---------------------------------------------------------------------------------------------- lead's additions
def test_without_character_sized_print_two_sizes_confirm_nothing(monkeypatch):
    """R5 guard: with no character-sized print every 'print size' is the same picture, so a date read there is not
    confirmed by two sizes (NG 24)."""
    scene = np.clip(np.random.default_rng(5).normal(45, 6, (700, 900)), 0, 255).astype(np.uint8)
    scene[290:410, 285:615] = 232                                   # a blank paper label
    _fake_ocr(monkeypatch, ["8/1/2026"] * 8)
    res = run_tool(scene, tool("t", "text.read", roi_rect(449.5, 349.5, 900, 700),
                               params={"search": "labels", "orientation": "upright", "charset": "dates",
                                       "pattern": "date", "confirm": 2}), px_per_mm=1.0)
    assert res.status == ToolStatus.NG and res.reason == T.R_UNCONFIRMED, (res.status, res.reason, res.message)


def test_date_limits_need_a_date_pattern():
    """R8: a date range on a pattern that cannot give a date was skipped without a word; now a parameter error."""
    res = run_tool(close_up(sticker(), 0.0), tool("t", "text.read", ROI, params={
        "search": "labels", "pattern": "regex", "expected_regex": "CLC", "date_max_future_days": 1.0}), px_per_mm=1.0)
    assert res.status == ToolStatus.ERROR and res.reason == 93, (res.status, res.reason, res.message)


def test_a_whole_rounded_sticker_shows_its_corners_and_a_cut_one_does_not():
    p = sticker(("7/28/2026", "6:27:24PM"))
    assert T.die_cut_ends(p) and T.die_cut_ends(p[4:120, 4:491])         # with and without part around it
    assert not T.die_cut_ends(p[4:120, 56:491])                          # the region ends inside the paper
    assert not T.die_cut_ends(p[1:123, 56:491])                          # ... also with part rows along its sides
    assert not T.die_cut_ends(np.full((124, 495), 228, np.uint8))        # paper everywhere
    edge = T.print_edge_px(p)
    assert edge is not None and edge > 4
