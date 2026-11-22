"""Insights - "why it failed": headline, failing checks with good-part ranges, crops, colour swatches."""
from __future__ import annotations

import numpy as np
import pytest

from clcvision.insights.baselines import check_baselines
from clcvision.insights.crops import (
    OUT_SIDE,
    crop_box,
    crop_image,
    describe_region,
    region_mean_bgr,
    tool_region,
)
from clcvision.insights.failure import bgr_to_lab, failure_report, lab_to_hex
from clcvision.model.geometry import Pose2D
from clcvision.model.program import CameraRole, Limits, Program, ROISpec, ToolSpec
from clcvision.model.results import InspectionResult, Overlay, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus

R7E = {"name": "R7E", "L": 52.0, "a": 48.0, "b": 30.0}


def program() -> Program:
    return Program(number=9, revision=2, name="Bumper", max_cycle_ms=800, cameras=[CameraRole(role="main")], tools=[
        ToolSpec(id="loc", type="locate.pattern", name="Part locator", fixture=None,
                 roi=ROISpec(shape="rect", cx=100, cy=80, w=120, h=80)),
        ToolSpec(id="clip", type="presence.area", name="Clip seated", fixture="loc",
                 roi=ROISpec(shape="rect", cx=10, cy=5, w=20, h=10), limits={"area_px": Limits(lo=1800, hi=4200, unit="px")}),
        ToolSpec(id="paint", type="color.id", name="Paint colour", fixture=None, params={"expected": "R7E"},
                 roi=ROISpec(shape="rect", cx=150, cy=40, w=20, h=20), limits={"de": Limits(hi=3.0, unit="dE")}),
    ], resources={"colors": [R7E]})


def result(iid: int, total: TotalStatus, tools: list[ToolResult], **kw) -> InspectionResult:
    return InspectionResult(inspection_id=iid, part_seq=iid, program_number=9, program_revision=2,
                            program_signature=0, variant=0, total=total, tools=tools, **kw)


POSE = Pose2D(60.0, 50.0, 0.0, 1.0)


def loc(status=ToolStatus.OK, score=0.95):
    return ToolResult("loc", status, values={"score": score}, pose=POSE if status == ToolStatus.OK else None)


def clip(area: float, status=None):
    st = status or (ToolStatus.OK if 1800 <= area <= 4200 else ToolStatus.NG)
    return ToolResult("clip", st, values={"area_px": area},
                      overlays=[Overlay("polygon", [[60, 50], [80, 50], [80, 60], [60, 60]], "clip", "ng")])


def paint(de: float, lab=(52.0, 48.0, 30.0), colour="R7E"):
    return ToolResult("paint", ToolStatus.OK if de <= 3 else ToolStatus.NG,
                      values={"colour": colour, "de": de, "L": lab[0], "a": lab[1], "b": lab[2]})


def history() -> dict:
    rs = [result(i, TotalStatus.OK, [loc(), clip(2500 + 10 * i), paint(1.0)]) for i in range(1, 21)]
    return check_baselines(rs, program())


def test_headline_names_the_check_value_limit_and_good_range():
    r = result(100, TotalStatus.NG, [loc(), clip(140.0), paint(1.2)], first_fail="clip")
    rep = failure_report(r, program(), history(), crop_url=lambda t, role: f"/crop/{t}")
    assert rep["headline"].startswith("Rejected because Clip seated measured 140 px but needs 1800 to 4200 px")
    assert rep["headline"].endswith("(good parts 2520 to 2690 px).")
    assert rep["headline"].endswith(".")
    item = rep["failing"][0]
    assert item["tool_id"] == "clip" and item["crop_url"] is None     # no evidence image on record
    c = item["checks"][0]
    assert c["passed"] is False and c["side"] == "below" and c["good_count"] == 20
    assert c["good_range"][0] < c["good_range"][1] and "good parts measure" in c["text"]
    assert rep["summary"].startswith("1 of 3 checks failed")
    assert {p["tool_id"] for p in rep["passed"]} == {"loc", "paint"}


def test_crop_url_only_for_roles_with_evidence():
    r = result(101, TotalStatus.NG, [loc(), clip(140.0), paint(1.0)], first_fail="clip", evidence={"main": "x.png"})
    rep = failure_report(r, program(), None, crop_url=lambda t, role: f"/crop/{t}/{role}")
    assert rep["failing"][0]["crop_url"] == "/crop/clip/main"
    assert rep["failing"][0]["checks"][0]["good_range"] is None        # no history: no range claimed
    assert "good parts" not in rep["headline"]


def test_several_failures_are_counted_and_lead_is_the_first_fail():
    r = result(102, TotalStatus.NG, [loc(), clip(5000.0), paint(14.2, lab=(40.0, 10.0, -45.0), colour="blue")],
               first_fail="paint")
    rep = failure_report(r, program(), history())
    assert rep["failing"][0]["tool_id"] == "paint"
    assert "Paint colour measured 14.2 dE but needs at most 3 dE" in rep["headline"]
    assert "and 1 other check failed" in rep["headline"]
    assert rep["failing"][1]["checks"][0]["side"] == "above"


def test_colour_check_gets_expected_and_measured_swatches():
    r = result(103, TotalStatus.NG, [loc(), clip(2600.0), paint(14.2, lab=(40.0, 10.0, -45.0), colour="blue")],
               first_fail="paint")
    colour = failure_report(r, program(), None)["failing"][0]["colour"]
    assert colour["expected"]["name"] == "R7E" and colour["expected"]["hex"] == lab_to_hex([52.0, 48.0, 30.0])
    assert colour["measured"]["name"] == "blue" and colour["measured"]["source"] == "tool"
    assert colour["measured"]["hex"] != colour["expected"]["hex"]
    assert colour["delta_e"] == 14.2 and colour["delta_e_limit"] == 3.0


def test_measured_colour_falls_back_to_the_evidence_image():
    img = np.zeros((200, 300, 3), np.uint8)
    img[30:51, 140:161] = (40, 60, 200)           # BGR red-ish over the paint ROI (pixel centres 140..160)
    tr = ToolResult("paint", ToolStatus.NG, values={"colour": "?", "de": 9.0})
    r = result(104, TotalStatus.NG, [loc(), clip(2600.0), tr], first_fail="paint", evidence={"main": "x"})
    colour = failure_report(r, program(), None, load_image=lambda role: img)["failing"][0]["colour"]
    assert colour["measured"]["source"] == "evidence" and colour["measured"]["hex"] == "#c83c28"


def test_locator_failure_summarises_the_checks_it_blocked():
    r = result(105, TotalStatus.NG, [loc(ToolStatus.NG, 0.31),
                                     ToolResult("clip", ToolStatus.NOT_EXECUTED, message="fixture failed"),
                                     paint(1.0)], first_fail="loc")
    rep = failure_report(r, program(), None)
    assert rep["headline"].startswith("Rejected because Part locator measured 0.31 but needs at least 0.6")
    assert "1 check could not run because Part locator did not find the part" in rep["headline"]
    assert [s["tool_id"] for s in rep["skipped"]] == ["clip"]


def test_not_evaluated_station_fault_and_engine_error():
    st = ToolResult("_station", ToolStatus.ERROR, gating=True, message="No image after trigger from role 'main'",
                    values={"fault_codes": [2004], "reasons": [{"text": "No image", "action": "Check the camera"}]})
    rep = failure_report(result(106, TotalStatus.NOT_EVALUATED, [st], first_fail="_station"), program(), None)
    assert rep["headline"] == "Not judged: No image after trigger from role 'main'."
    assert rep["failing"][0]["details"][0]["action"] == "Check the camera"
    err = ToolResult("clip", ToolStatus.ERROR, message="ROI outside the image")
    rep = failure_report(result(107, TotalStatus.NOT_EVALUATED, [loc(), err], first_fail="clip"), program(), None)
    assert rep["headline"] == "Not judged: Clip seated could not evaluate the image (ROI outside the image)."


def test_other_totals_have_plain_sentences():
    ok = failure_report(result(108, TotalStatus.OK, [loc(), clip(2600.0), paint(1.0)]), program(), None)
    assert ok["headline"] == "Part OK: all 3 checks passed." and ok["failing"] == []
    t = failure_report(result(109, TotalStatus.TIMEOUT, [loc()], timings_ms={"cycle": 950.0}), program(), None)
    assert "maximum cycle time (950 ms, the maximum is 800 ms)" in t["headline"]
    assert failure_report(result(110, TotalStatus.ABORTED, []), program(), None)["headline"].startswith("Aborted")
    assert "NOT detected" in failure_report(result(111, TotalStatus.CHALLENGE_FAIL, []), program(), None)["headline"]


def test_identification_record_is_reported_not_judged():
    ident = ToolResult("_identify", ToolStatus.REPORT_ONLY, gating=False, values={"action": "switched", "confidence": 0.9})
    rep = failure_report(result(112, TotalStatus.NG, [loc(), clip(10.0), paint(1.0), ident], first_fail="clip"),
                         program(), None)
    assert rep["identification"]["action"] == "switched"
    assert all(f["tool_id"] != "_identify" for f in rep["failing"] + rep["passed"])


def test_works_without_the_program_revision():
    r = result(113, TotalStatus.NG, [ToolResult("clip", ToolStatus.NG, message="clip missing")], first_fail="clip")
    rep = failure_report(r, None, None)
    assert rep["headline"] == "Rejected because clip: clip missing." and rep["program_name"] is None


# ---------------------------------------------------------------- crops and colour maths
def test_lab_hex_conversions():
    assert lab_to_hex([100.0, 0.0, 0.0]) == "#ffffff" and lab_to_hex([0.0, 0.0, 0.0]) == "#000000"
    lab = bgr_to_lab((40.0, 60.0, 200.0))
    assert lab[1] > 30                                  # red has a strongly positive a*


def test_crop_box_pads_and_clips():
    assert crop_box([], (100, 100)) is None
    box = crop_box([[10, 10], [20, 20]], (100, 100))
    assert box[0] == 0 and box[1] == 0 and box[2] - box[0] >= 64 and box[3] - box[1] >= 64
    edge = crop_box([[95, 95], [99, 99]], (100, 100))
    assert edge[2] == 100 and edge[3] == 100 and edge[2] - edge[0] >= 64
    big = crop_box([[100, 100], [300, 200]], (1000, 1000))
    assert big[0] < 100 and big[2] > 300 and big[1] < 100 and big[3] > 200
    assert crop_box([[-50, -50], [-10, -10]], (100, 100)) is None


def test_crop_from_overlays_and_roi_fallback():
    img = np.random.default_rng(1).integers(0, 255, (200, 300), np.uint8)
    r = result(114, TotalStatus.NG, [loc(), clip(140.0), ToolResult("paint", ToolStatus.NG, values={"de": 9.0})])
    out = crop_image(img, r, program(), "clip")
    assert out.ndim == 3 and max(out.shape[:2]) == OUT_SIDE
    pts = tool_region(r, program(), "paint")           # no overlays: the ROI (image frame, no fixture)
    reg = describe_region(pts)
    assert reg["x0"] == pytest.approx(140, abs=1) and reg["x1"] == pytest.approx(160, abs=1)
    pts = tool_region(result(115, TotalStatus.NG, [loc(), ToolResult("clip", ToolStatus.NG)]), program(), "clip")
    reg = describe_region(pts)                          # ROI through the locator pose (60, 50)
    assert reg["x0"] == pytest.approx(60, abs=1) and reg["y1"] == pytest.approx(60, abs=1)
    assert crop_image(img, result(116, TotalStatus.NG, []), None, "missing") is None


def test_region_mean_excludes_clipped_pixels():
    img = np.zeros((200, 300, 3), np.uint8)
    img[30:51, 140:161] = (10, 20, 30)               # the ROI covers pixel centres 140..160 / 30..50
    img[30:35, 140:161] = 255                           # glare
    r = result(117, TotalStatus.NG, [ToolResult("paint", ToolStatus.NG)])
    assert region_mean_bgr(img, r, program(), "paint") == pytest.approx((10.0, 20.0, 30.0))
