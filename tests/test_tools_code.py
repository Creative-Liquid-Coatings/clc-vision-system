"""code.read: formats, regex judgement, fallback passes, module size, failures, search anywhere."""
import time

import cv2
import numpy as np
import pytest

from clcvision.model.status import ToolStatus
from clcvision.testing.programs import roi_rect, run_tool, tool
from clcvision.testing.synth import code_image, make_part_image, paste

S = 4.0


def labelled(text="CLC-12345-A7", fmt="DataMatrix", scale=4, mode="mono8", invert=False, contrast=1.0):
    part = make_part_image(640, 480, px_per_mm=S, center=(320, 240), mode=mode, seed=2)
    code = code_image(text, fmt, scale)
    if contrast != 1.0:
        code = (128 + (code.astype(np.float32) - 128) * contrast).astype(np.uint8)
    if invert:
        code = 255 - code
    return paste(part.image, code, 40, 40), code.shape


def code_roi(shape):
    h, w = shape
    return roi_rect((40 + w / 2) / S, (40 + h / 2) / S, (w + 24) / S, (h + 24) / S)


@pytest.mark.parametrize("fmt,text", [("DataMatrix", "CLC-12345-A7"), ("QRCode", "CLC-12345-A7"), ("Code128", "CLC12345")])
def test_reads_formats(fmt, text):
    img, shape = labelled(text, fmt)
    res = run_tool(img, tool("c", "code.read", code_roi(shape), params={"expected_regex": r"CLC-?\d{5}(-A7)?"}))
    assert res.status == ToolStatus.OK
    assert res.values["text"] == text and res.values["format"] == fmt and res.values["count"] == 1
    assert res.values["decode_pass"] == "plain"
    assert res.values["module_px"] == pytest.approx(4.0, rel=0.25)


def test_regex_mismatch_is_ng():
    img, shape = labelled("CLC-99999-B1")
    res = run_tool(img, tool("c", "code.read", code_roi(shape), params={"expected_regex": r"CLC-\d{5}-A\d"}))
    assert res.status == ToolStatus.NG and res.reason == 21 and res.values["text"] == "CLC-99999-B1"


def test_inverted_code_needs_fallback_pass():
    img, shape = labelled(invert=True)
    res = run_tool(img, tool("c", "code.read", code_roi(shape)))
    assert res.status == ToolStatus.OK and res.values["decode_pass"] in ("inverted", "clahe", "upscale2x")


def test_mono16_and_bgr_frames():
    for mode in ("mono16", "bgr"):
        img, shape = labelled(mode=mode)
        assert run_tool(img, tool("c", "code.read", code_roi(shape))).values["text"] == "CLC-12345-A7"


def test_no_code_and_bad_params():
    part = make_part_image(640, 480, px_per_mm=S, seed=2).image
    res = run_tool(part, tool("c", "code.read", roi_rect(20, 20, 30, 30)))
    assert res.status == ToolStatus.NG and res.reason == 20 and res.values["count"] == 0
    assert run_tool(part, tool("c", "code.read", roi_rect(20, 20, 30, 30), params={"expected_regex": "("})).reason == 93
    assert run_tool(part, tool("c", "code.read", roi_rect(20, 20, 30, 30), params={"formats": ["Nope"]})).reason == 93


# ---------------------------------------------------------------- search "anywhere" (code anywhere on the part)
def _clutter(w=1920, h=1080, seed=5):
    """Busy 1080p background: wood-grain stripes, ribs and sensor noise (like the bench at CLC03-IT017)."""
    rng = np.random.default_rng(seed)
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    grain = 22 * np.sin(xs / 6.0 + 4 * np.sin(ys / 37.0)) + 12 * np.sin(ys / 2.7) + 30 * (np.sin(xs / 90.0) > 0.9)
    return np.clip(80 + grain + rng.normal(0, 7, (h, w)), 0, 255).astype(np.uint8)


def _label(text, scale=3, fmt="DataMatrix", grey=225):
    """A part label: the code on label stock with a line of print beside it."""
    code = code_image(text, fmt, scale)
    lab = np.full((code.shape[0] + 40, code.shape[1] + 90), grey, np.uint8)
    lab[20:20 + code.shape[0], 70:70 + code.shape[1]] = np.where(code > 128, grey, code)
    lab[25:30, 8:60] = 40
    return lab


def _place(image, patch, cx, cy, angle_deg=0.0):
    """Copy of image with patch centred at (cx, cy), rotated counter-clockwise by angle_deg."""
    h, w = patch.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle_deg, 1.0)
    m[:, 2] += (cx - w / 2.0, cy - h / 2.0)
    size = (image.shape[1], image.shape[0])
    warped = cv2.warpAffine(patch, m, size, flags=cv2.INTER_LINEAR)
    mask = cv2.warpAffine(np.full((h, w), 255, np.uint8), m, size, flags=cv2.INTER_NEAREST)
    out = image.copy()
    out[mask > 0] = warped[mask > 0]
    return out


def _whole(image):
    h, w = image.shape[:2]
    return roi_rect(w / 2 / S, h / 2 / S, w / S, h / S)


ANYWHERE = {"search": "anywhere", "formats": ["DataMatrix", "QRCode"]}


def test_search_defaults_to_the_roi_as_before():
    from clcvision.tools.code import CodeRead
    spec = {p.name: p for p in CodeRead.PARAMS}["search"]
    assert spec.default == "roi" and {"roi", "anywhere"} <= set(spec.choices)


@pytest.mark.parametrize("cx,cy,angle", [(260, 190, 0.0), (1560, 820, 25.0), (960, 960, -40.0), (1800, 140, 90.0)])
def test_anywhere_reads_a_small_code_wherever_it_is_in_a_busy_frame(cx, cy, angle):
    text = f"26233A63034582AW{cx:06d}"
    img = _place(_clutter(), _label(text), cx, cy, angle)
    t0 = time.perf_counter()
    res = run_tool(img, tool("c", "code.read", _whole(img), params=ANYWHERE))
    elapsed = time.perf_counter() - t0
    assert res.status == ToolStatus.OK, res.message
    assert res.values["text"] == text and res.values["count"] == 1
    assert res.values["decode_pass"].startswith(("label", "texture"))
    assert res.values["module_px"] == pytest.approx(3.0, rel=0.3)
    assert elapsed < 1.0


def test_close_up_reads_large_paper_label_and_rejects_an_unreadable_one():
    text = "CLC-12345-A7"
    patch = np.full((240, 440), 235, dtype=np.uint8)
    code = code_image(text, "DataMatrix", 6)
    h, w = code.shape
    patch[35:35 + h, 225:225 + w] = code
    img = _place(np.full((450, 650), 75, dtype=np.uint8), patch, 310, 215, 7)
    spec = tool("c", "code.read", _whole(img), params={"search": "labels", "upscale_3x": True})
    result = run_tool(img, spec)
    assert result.status == ToolStatus.OK and result.values["text"] == text
    assert result.values["decode_pass"].startswith("paper")
    blank = _place(np.full_like(img, 75), np.full_like(patch, 235), 310, 215, 7)
    assert run_tool(blank, spec).status == ToolStatus.NG


def test_anywhere_counts_every_code_and_the_regex_picks_one():
    img = _place(_place(_clutter(seed=8), _label("CLC-A-0001"), 400, 300, 10.0), _label("CLC-B-0002"), 1400, 700, -15.0)
    res = run_tool(img, tool("c", "code.read", _whole(img), params=ANYWHERE))
    assert res.status == ToolStatus.OK and res.values["count"] == 2
    assert res.values["text"] == "CLC-A-0001"                       # top to bottom
    res = run_tool(img, tool("c", "code.read", _whole(img), params={**ANYWHERE, "expected_regex": r"CLC-B-\d{4}"}))
    assert res.status == ToolStatus.OK and res.values["text"] == "CLC-B-0002"


def test_anywhere_reads_a_light_on_dark_code_marked_on_the_part():
    code = (255 - code_image("DPM-778899", "DataMatrix", 4)).astype(np.float32)
    dpm = (25 + code * 0.6).astype(np.uint8)                        # light modules on a dark part, no label
    img = _place(_clutter(seed=3), dpm, 1200, 400, 12.0)
    res = run_tool(img, tool("c", "code.read", _whole(img), params=ANYWHERE))
    assert res.status == ToolStatus.OK and res.values["text"] == "DPM-778899"


def test_anywhere_without_a_code_is_ng_and_says_what_it_tried():
    img = _clutter(seed=9)
    t0 = time.perf_counter()
    res = run_tool(img, tool("c", "code.read", _whole(img), params=ANYWHERE))
    assert res.status == ToolStatus.NG and res.reason == 20 and res.values["count"] == 0
    assert "code candidates" in res.message and "upscale2x" not in res.message   # large ROI: no 2x whole-ROI pass
    assert time.perf_counter() - t0 < 2.0


# ---------------------------------------------------------------- code.find (where is the code? for an aimed shot)
def test_find_locates_the_printed_label_and_reports_its_centre_as_pose():
    img = _place(_clutter(seed=11), _label("26233A63034582AW000050", scale=1), 700, 760, 15.0)
    res = run_tool(img, tool("f", "code.find", _whole(img)))
    assert res.status == ToolStatus.OK and res.values["kind"] in ("label", "texture")
    assert abs(res.pose.x - 700) < 50 and abs(res.pose.y - 760) < 25       # on the label (110 x 60) or its code
    assert res.values["count"] >= 1 and 0 < res.values["score"] <= 1


def test_find_only_counts_candidates_inside_the_roi():
    img = _place(_clutter(seed=12), _label("CLC-OUT-1", scale=1), 300, 300)
    roi = roi_rect(1400 / S, 800 / S, 600 / S, 400 / S)
    res = run_tool(img, tool("f", "code.find", roi))
    assert res.status == ToolStatus.NG and res.values["count"] == 0 and res.reason == 1


def test_find_prefers_a_printed_label_to_a_blank_one():
    blank = np.full((60, 110), 225, np.uint8)
    img = _place(_place(_clutter(seed=13), blank, 500, 400), _label("CLC-P-77", scale=1), 1300, 600)
    res = run_tool(img, tool("f", "code.find", _whole(img)))
    assert res.status == ToolStatus.OK and abs(res.pose.x - 1300) < 50 and abs(res.pose.y - 600) < 25


def test_find_prefers_a_printed_label_to_a_busier_corner_of_the_part():
    # Live miss on the grey arch liner (2 of 13 frames): a ribbed 21 x 24 px corner of the part (texture, score 0.62-0.70)
    # beat the label (0.26-0.43) under a "labels count double" weighting. Any printed label now ranks first.
    bg = np.clip(_clutter(seed=14).astype(np.int16) - 45, 0, 255).astype(np.uint8)    # darker than any label
    corner = np.full((24, 21), 30, np.uint8)
    corner[:, ::3] = 100                                    # ribbed and busy but not bright: texture, not a label
    img = _place(_place(bg, corner, 560, 670), _label("26233A63034582AW000050", scale=1), 680, 750)
    res = run_tool(img, tool("f", "code.find", _whole(img)))
    assert res.status == ToolStatus.OK and res.values["kind"] == "label"
    assert abs(res.pose.x - 680) < 50 and abs(res.pose.y - 750) < 25


# ---------------------------------------------------------------- label tour targets, optional codes, the summary
def _dark_clutter(seed):
    return np.clip(_clutter(seed=seed).astype(np.int16) - 45, 0, 255).astype(np.uint8)


def test_find_ranks_labels_top_to_bottom_for_a_label_tour():
    img = _place(_place(_dark_clutter(21), _label("CLC-TOP-1", scale=1), 1300, 300), _label("CLC-LOW-2", scale=1),
                 500, 800)
    picks = [run_tool(img, tool("f", "code.find", _whole(img), params={"kinds": "labels", "order": "position",
                                                                        "rank": k})) for k in (1, 2, 3)]
    assert picks[0].status == ToolStatus.OK and abs(picks[0].pose.y - 300) < 30
    assert picks[1].status == ToolStatus.OK and abs(picks[1].pose.y - 800) < 30
    assert picks[2].status == ToolStatus.NG and picks[2].reason == 2



def test_find_min_area_keeps_metal_clips_out_of_the_labels():
    clip = np.full((30, 46), 210, np.uint8)
    cv2.fillPoly(clip, [np.array([[16, 7], [30, 15], [16, 23]], np.int32)], 30)     # a U-nut: bright, with a hole
    img = _place(_place(_dark_clutter(22), _label("CLC-ONLY-1", scale=1), 600, 500), clip, 1500, 400)
    params = {"kinds": "labels", "order": "position"}
    loose = run_tool(img, tool("f", "code.find", _whole(img), params=params))
    strict = run_tool(img, tool("f", "code.find", _whole(img), params={**params, "min_area_mm2": 2500 / S ** 2}))
    assert loose.values["count"] == 2 and abs(loose.pose.y - 400) < 30           # the clip ranks first by position
    assert strict.values["count"] == 1 and abs(strict.pose.y - 500) < 30


def _code_on_label(text, scale=8):
    code = code_image(text, "DataMatrix", scale)
    img = np.full((code.shape[0] + 120, code.shape[1] + 120), 228, np.uint8)
    img[60:60 + code.shape[0], 60:60 + code.shape[1]] = code
    return img


IF_PRESENT = {"search": "anywhere", "formats": ["DataMatrix", "QRCode"], "presence": "if_present"}


def test_if_present_passes_a_label_with_no_code_and_reads_one_that_has_one():
    blank = np.full((400, 600), 90, np.uint8)
    blank[150:230, 180:420] = 226
    blank[170:176, 200:400] = 40                                    # print, but no code
    none = run_tool(blank, tool("c", "code.read", _whole(blank), params=IF_PRESENT))
    assert none.status == ToolStatus.OK and none.values["count"] == 0
    img = _code_on_label("CLC-IFP-0001")
    read = run_tool(img, tool("c", "code.read", _whole(img), params=IF_PRESENT))
    assert read.status == ToolStatus.OK and read.values["text"] == "CLC-IFP-0001"
    assert read.values["texts"] == "CLC-IFP-0001"


def test_if_present_leaves_a_damaged_code_to_the_summary():
    img = _code_on_label("CLC-IFP-0002")
    ys, xs = np.nonzero(img < 128)
    cx, cy, half = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2, (xs.max() - xs.min()) / 2
    side = int(1.2 * half) // 8 * 8
    bad = img.copy()
    y0, x0 = int(cy - side / 2), int(cx - side / 2)
    bad[y0:y0 + side, x0:x0 + side] = 228                             # the centre of the code wiped out
    res = run_tool(bad, tool("c", "code.read", _whole(bad), params=IF_PRESENT))
    assert res.status == ToolStatus.OK and res.values["count"] == 0      # the summary's count then fails the part


def test_summary_lists_every_code_read_on_the_part_once():
    from clcvision import engine
    from clcvision.model.program import CameraRole, Program
    a, b = _code_on_label("CLC-SUM-0001"), np.full((300, 300), 90, np.uint8)

    def prog(regex=None):
        tools = [tool("read_a", "code.read", _whole(a), params=IF_PRESENT),
                 tool("read_a2", "code.read", _whole(a), params=IF_PRESENT),
                 tool("read_b", "code.read", _whole(b), camera_role="second", params=IF_PRESENT),
                 tool("codes", "code.summary", _whole(a), params={"expected_regex": regex})]
        return Program(number=8, name="sum", tools=tools,
                       cameras=[CameraRole(role="main"), CameraRole(role="second")])

    def summary(p, images):
        return {t.tool_id: t for t in engine.execute(p, images, px_per_mm={"main": S, "second": S}).tools}["codes"]
    ok = summary(prog(r"CLC-SUM-\d{4}"), {"main": a, "second": b})
    assert ok.status == ToolStatus.OK and ok.values["count"] == 1 and ok.values["texts"] == "CLC-SUM-0001"
    assert summary(prog(r"OTHER-\d+"), {"main": a, "second": b}).reason == 21
    none = summary(prog(), {"main": np.full_like(a, 90), "second": b})
    assert none.status == ToolStatus.NG and none.values["count"] == 0


def _sticker():
    s = np.full((38, 70), 228, np.uint8)
    cv2.putText(s, "7/28/2026", (3, 15), cv2.FONT_HERSHEY_PLAIN, 0.8, 30, 1)
    cv2.putText(s, "6:27PM CLC", (3, 31), cv2.FONT_HERSHEY_PLAIN, 0.8, 30, 1)
    return s


def test_find_can_skip_the_spot_an_earlier_finder_chose():
    # Program 12, 2026-11-22: the date sticker is searched anywhere on the part by a second code.find that skips the
    # Data Matrix label the first one chose (by code-likeness the two swap places from part to part). The label
    # search keeps the turned sticker out by its size (its box grows when it is turned).
    from clcvision.testing.programs import context
    from clcvision.tools.base import create
    img = _place(_place(_dark_clutter(23), _label("26999Z99999991AW123456", scale=1), 600, 760), _sticker(), 1140, 410, 70.0)
    dm = run_tool(img, tool("dm", "code.find", _whole(img), params={"kinds": "labels", "min_area_mm2": 5500 / S ** 2}))
    assert dm.status == ToolStatus.OK and abs(dm.pose.x - 600) < 60 and abs(dm.pose.y - 760) < 40
    spec = tool("st", "code.find", _whole(img), params={"kinds": "labels", "exclude_tools": ["dm"]})
    plain = create(spec).run(context(img, spec))     # the label search has not run: a configuration error
    ctx = context(img, spec)
    ctx.upstream["dm"] = dm
    st = create(spec).run(ctx)
    assert plain.status == ToolStatus.ERROR and st.values["count"] == 1
    assert st.status == ToolStatus.OK and abs(st.pose.x - 1140) < 30 and abs(st.pose.y - 410) < 40
    ctx = context(img, spec)
    ctx.upstream["dm"] = run_tool(img, tool("dm", "code.find", roi_rect(10, 10, 8, 8)))   # found nothing: no skip
    assert create(spec).run(ctx).values["count"] == 2


def test_find_judges_a_turned_label_by_its_own_size_not_its_upright_box():
    # A date sticker turned 45 degrees has an upright box about twice its own area: it passed the Data Matrix label
    # search's minimum area and, scoring higher, could take the label's place (2026-11-22, program 12).
    img = _place(_place(_dark_clutter(24), _label("26999Z99999991AW123456", scale=1), 600, 760), _sticker(), 1140, 410, 45.0)
    res = run_tool(img, tool("dm", "code.find", _whole(img), params={"kinds": "labels", "min_area_mm2": 4000 / S ** 2}))
    assert res.status == ToolStatus.OK and res.values["count"] == 1
    assert abs(res.pose.x - 600) < 60 and abs(res.pose.y - 760) < 40


def test_a_small_code_crop_gets_a_3x_pass_after_1x_and_2x(monkeypatch):
    # Live 2026-11-22 (result 678): a sharp Data Matrix at ~4.4 px per module failed 1x and 2x once in 30 reads and
    # decoded at 3x. The 3x pass only runs after the others found nothing, and only on small crops.
    from clcvision.tools import code as C
    crop = np.full((120, 200), 200, np.uint8)
    seen = []

    class Hit:
        valid = True

    def fake(view, **kw):
        seen.append(view.shape)
        return [Hit()] if view.shape[0] >= 3 * crop.shape[0] else []

    monkeypatch.setattr(C.zxingcpp, "read_barcodes", fake)
    assert C._decode_crop(crop, None)[0] == []                         # off unless the program asks for it
    seen.clear()
    found, scale, how = C._decode_crop(crop, None, allow_3x=True)
    assert found and scale == 3.0 and how.startswith("-3x")
    assert seen[0] == crop.shape and (240, 400) in seen                # 1x and 2x were tried first
    seen.clear()
    monkeypatch.setattr(C.zxingcpp, "read_barcodes", lambda view, **kw: seen.append(view.shape) or [])
    big = np.full((700, 700), 200, np.uint8)                            # 490000 px: no 3x pass
    assert C._decode_crop(big, None, allow_3x=True)[0] == [] and max(s[0] for s in seen) == 1400
