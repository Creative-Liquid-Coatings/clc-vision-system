"""Lane LABEL: label.read on real label crops of the live station (HD Camera close-ups, 2026-11-28).

label_z13700.png  the RH arch panel's label at PTZ zoom 13700 (letters 15 px): RH MIDNIGHT / Prod Date: 26241 /
                  MFG indicator A / Tool # M05364 / Serial # 000039 / Item # PT01216409-B-002 + Data Matrix
label_z9634.png   the same label in No.102 rev 1's close-up (zoom 9634, letters 6-7 px): the code reads, the print not
"""
from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision.model.geometry import Pose2D
from clcvision.model.program import ROISpec, ToolSpec
from clcvision.model.results import ToolResult
from clcvision.model.status import ToolStatus
from clcvision.tools.base import ToolContext, create
from clcvision.tools.text import find_tesseract

FIX = Path(__file__).parent / "fixtures" / "label"
EXPECTED = ["part_number=PT01216409-B-002", "hand=RH", "colour_name=MIDNIGHT"]
pytestmark = pytest.mark.skipif(find_tesseract() is None, reason="Tesseract OCR not installed")


def _img(name):
    return cv2.imread(str(FIX / name), cv2.IMREAD_GRAYSCALE)


def run(img, upstream=None, **params):
    h, w = img.shape[:2]
    p = {"expected": list(EXPECTED), "part_tool": "", "colour_tool": ""}
    p.update(params)
    spec = ToolSpec(id="label", type="label.read", name="Label contents",
                    roi=ROISpec(shape="rect", cx=w / 2, cy=h / 2, w=w * 0.98, h=h * 0.98), params=p)
    ctx = ToolContext(image=img, spec=spec, pose=Pose2D.identity(1.0), px_per_mm=1.0, upstream=upstream or {})
    return create(spec).run(ctx)


def part(pn="PT01356769", hand="RH"):
    return ToolResult(tool_id="locator", status=ToolStatus.OK, values={"part_number": pn, "hand": hand})


def paint(L, a, b):
    return ToolResult(tool_id="paint", status=ToolStatus.OK, values={"L": L, "a": a, "b": b})


def test_good_label_reads_and_passes():
    r = run(_img("label_z13700.png"))
    assert r.status == ToolStatus.OK, r.message
    v = r.values
    assert "MIDNIGHT" in v["text"] and v["hand"] == "RH" and v["colour_name"] == "MIDNIGHT"
    assert v["matched"] == v["judged"] == 3
    assert v["serial"] == "000039" and v["prod_date"] == "26241"           # recorded
    assert v["code"] == "26241A63034581AW000039"
    assert 12 <= v["letter_px"] <= 18


def test_good_label_with_every_cross_check():
    up = {"locator": part(), "paint": paint(20.5, 14.6, 3.6)}
    r = run(_img("label_z13700.png"), up, part_tool="locator", colour_tool="paint",
            part_labels=["PT01356769=PT01216409-B-002"], colour_families=["MIDNIGHT=black"])
    assert r.status == ToolStatus.OK, r.message
    assert "hand RH = part RH" in r.values["cross_checks"] and "paint measured black" in r.values["cross_checks"]


def test_wrong_part_number_is_ng_with_what_was_read():
    r = run(_img("label_z13700.png"), expected=["part_number=PT01216408-B-002", "hand=RH"])
    assert r.status == ToolStatus.NG and r.reason == 32
    assert "part number reads" in r.message and "PT01216408-B-002" in r.message


def test_wrong_hand_and_colour_name_are_ng():
    r = run(_img("label_z13700.png"), expected=["hand=LH"])
    assert r.status == ToolStatus.NG and r.reason == 32 and "'LH'" in r.message
    r = run(_img("label_z13700.png"), expected=["colour_name=GLACIER WHITE"])
    assert r.status == ToolStatus.NG and r.reason == 32 and "MIDNIGHT" in r.message


def test_date_and_serial_are_not_judged():
    r = run(_img("label_z13700.png"), expected=EXPECTED + ["serial=999999", "prod_date=11111"])
    assert r.status == ToolStatus.OK, r.message


def test_cross_check_hand_against_the_part_found():
    r = run(_img("label_z13700.png"), {"locator": part("PT01356768", "LH")}, part_tool="locator")
    assert r.status == ToolStatus.NG and r.reason == 33
    assert "label says RH" in r.message and "LH" in r.message


def test_cross_check_label_of_another_part():
    labels = ["PT01356769=PT01216409-B-002", "PT01356768=PT01216410-B-002"]
    r = run(_img("label_z13700.png"), {"locator": part("PT01356768", "RH")}, part_tool="locator", part_labels=labels,
            expected=["colour_name=MIDNIGHT"])
    assert r.status == ToolStatus.NG and r.reason == 34 and "belongs to PT01356769" in r.message


def test_cross_check_colour_name_against_the_paint():
    r = run(_img("label_z13700.png"), {"paint": paint(91.0, 0.5, 3.0)}, colour_tool="paint")
    assert r.status == ToolStatus.NG and r.reason == 35
    assert "MIDNIGHT (black)" in r.message and "white" in r.message
    ok = run(_img("label_z13700.png"), {"paint": paint(29.8, 26.0, 12.0)}, colour_tool="paint")   # warm light
    assert ok.status == ToolStatus.OK, ok.message


def test_small_print_is_not_readable_with_zoom_advice():
    r = run(_img("label_z9634.png"))
    assert r.status == ToolStatus.NG and r.reason == 31
    assert "zoom in" in r.message and "26241A63034581AW000039" in r.message      # the code still reads
    r = run(_img("label_z9634.png"), unreadable="not_evaluated")
    assert r.status == ToolStatus.ERROR and r.reason == 31


def test_masked_and_blurred_label_is_ng():
    img = _img("label_z13700.png").copy()
    h, w = img.shape
    masked = img.copy()
    masked[int(0.12 * h):int(0.9 * h), int(0.08 * w):int(0.62 * w)] = 235      # the print covered (paper white)
    r = run(masked)
    assert r.status == ToolStatus.NG and r.reason in (31, 32), r.message
    blurred = cv2.GaussianBlur(img, (0, 0), 4.0)
    assert run(blurred).status == ToolStatus.NG


def test_no_label_in_the_window():
    r = run(np.full((300, 400), 40, np.uint8))
    assert r.status == ToolStatus.NG and r.reason == 30
    assert run(np.full((300, 400), 40, np.uint8), unreadable="not_evaluated").status == ToolStatus.ERROR
