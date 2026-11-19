"""code.read: formats, regex judgement, fallback passes, module size, failures."""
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
