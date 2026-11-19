"""Colour: CIEDE2000 against Sharma, Wu & Dalal (2005) test data; color.id / color.area behaviour."""
import numpy as np
import pytest

from clcvision.model.status import ToolStatus
from clcvision.testing.programs import roi_rect, run_tool, tool
from clcvision.testing.synth import make_part_image
from clcvision.tools.colorimetry import bgr_to_lab, ciede2000, delta_e00, trimmed_lab_mean

# Sharma, Wu, Dalal, Color Res. Appl. 30(1) 2005, Table 1: (L1, a1, b1), (L2, a2, b2), dE00.
SHARMA = [
    ((50.0000, 2.6772, -79.7751), (50.0000, 0.0000, -82.7485), 2.0425),
    ((50.0000, 3.1571, -77.2803), (50.0000, 0.0000, -82.7485), 2.8615),
    ((50.0000, 2.8361, -74.0200), (50.0000, 0.0000, -82.7485), 3.4412),
    ((50.0000, -1.3802, -84.2814), (50.0000, 0.0000, -82.7485), 1.0000),
    ((50.0000, -1.1848, -84.8006), (50.0000, 0.0000, -82.7485), 1.0000),
    ((50.0000, -0.9009, -85.5211), (50.0000, 0.0000, -82.7485), 1.0000),
    ((50.0000, 0.0000, 0.0000), (50.0000, -1.0000, 2.0000), 2.3669),
    ((50.0000, -1.0000, 2.0000), (50.0000, 0.0000, 0.0000), 2.3669),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0009), 7.1792),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0010), 7.1792),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0011), 7.2195),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0012), 7.2195),
    ((50.0000, -0.0010, 2.4900), (50.0000, 0.0009, -2.4900), 4.8045),
    ((50.0000, -0.0010, 2.4900), (50.0000, 0.0010, -2.4900), 4.8045),
    ((50.0000, -0.0010, 2.4900), (50.0000, 0.0011, -2.4900), 4.7461),
    ((50.0000, 2.5000, 0.0000), (50.0000, 0.0000, -2.5000), 4.3065),
    ((50.0000, 2.5000, 0.0000), (73.0000, 25.0000, -18.0000), 27.1492),
    ((50.0000, 2.5000, 0.0000), (61.0000, -5.0000, 29.0000), 22.8977),
    ((50.0000, 2.5000, 0.0000), (56.0000, -27.0000, -3.0000), 31.9030),
    ((50.0000, 2.5000, 0.0000), (58.0000, 24.0000, 15.0000), 19.4535),
    ((50.0000, 2.5000, 0.0000), (50.0000, 3.1736, 0.5854), 1.0000),
    ((50.0000, 2.5000, 0.0000), (50.0000, 3.2972, 0.0000), 1.0000),
    ((50.0000, 2.5000, 0.0000), (50.0000, 1.8634, 0.5757), 1.0000),
    ((50.0000, 2.5000, 0.0000), (50.0000, 3.2592, 0.3350), 1.0000),
    ((60.2574, -34.0099, 36.2677), (60.4626, -34.1751, 39.4387), 1.2644),
    ((63.0109, -31.0961, -5.8663), (62.8187, -29.7946, -4.0864), 1.2630),
    ((61.2901, 3.7196, -5.3901), (61.4292, 2.2480, -4.9620), 1.8731),
    ((35.0831, -44.1164, 3.7933), (35.0232, -40.0716, 1.5901), 1.8645),
    ((22.7233, 20.0904, -46.6940), (23.0331, 14.9730, -42.5619), 2.0373),
    ((36.4612, 47.8580, 18.3852), (36.2715, 50.5065, 21.2231), 1.4146),
    ((90.8027, -2.0831, 1.4410), (91.1528, -1.6435, 0.0447), 1.4441),
    ((90.9257, -0.5406, -0.9208), (88.6381, -0.8985, -0.7239), 1.5381),
    ((6.7747, -0.2908, -2.4247), (5.8714, -0.0985, -2.2286), 0.6377),
    ((2.0776, 0.0795, -1.1350), (0.9033, -0.0636, -0.5514), 0.9082),
]


@pytest.mark.parametrize("lab1,lab2,expected", SHARMA)
def test_ciede2000_sharma_pairs(lab1, lab2, expected):
    assert delta_e00(lab1, lab2) == pytest.approx(expected, abs=1e-4)
    assert delta_e00(lab2, lab1) == pytest.approx(expected, abs=1e-4)           # symmetric


def test_ciede2000_vectorised_matches_scalar():
    a = np.array([p[0] for p in SHARMA])
    b = np.array([p[1] for p in SHARMA])
    assert np.allclose(ciede2000(a, b), [p[2] for p in SHARMA], atol=1e-4)
    assert ciede2000(a[:1], a[:1])[0] == 0.0


def test_lab_scale_and_trimmed_mean():
    lab = bgr_to_lab(np.array([[255, 255, 255], [0, 0, 0], [119, 119, 119]], np.uint8))
    assert lab[0] == pytest.approx([100.0, 0.0, 0.0], abs=0.05)
    assert lab[1] == pytest.approx([0.0, 0.0, 0.0], abs=0.05)
    assert lab[2][0] == pytest.approx(50.0, abs=0.5)
    pixels = np.vstack([np.tile([50.0, 10.0, 10.0], (95, 1)), np.tile([99.0, 0.0, 0.0], (5, 1))])
    assert trimmed_lab_mean(pixels, 5.0)[0] == pytest.approx(50.0)


C = (320.0, 240.0)
PATCH_ROI = roi_rect(C[0] / 4 + 0.0, C[1] / 4 - 10.0, 12, 5)


def patch_lab(bgr):
    return [float(v) for v in bgr_to_lab(np.array([bgr], np.uint8))[0]]


def catalogue(**extra):
    names = {"orange": (60, 140, 210), "blue": (200, 90, 40), "grey": (128, 128, 128), **extra}
    return {"colors": [dict(zip(("L", "a", "b"), patch_lab(bgr)), name=n) for n, bgr in names.items()]}


@pytest.fixture(scope="module")
def bgr_part():
    return make_part_image(640, 480, center=C, mode="bgr", patch_bgr=(60, 140, 210), seed=3).image


def test_color_id_identifies_and_checks_expected(bgr_part):
    res = run_tool(bgr_part, tool("c", "color.id", PATCH_ROI, params={"expected": "orange"}), resources=catalogue())
    assert res.status == ToolStatus.OK and res.values["colour"] == "orange"
    assert res.values["de"] < 1.5 and res.values["margin"] > 5
    res = run_tool(bgr_part, tool("c", "color.id", PATCH_ROI, params={"expected": "blue"}), resources=catalogue())
    assert res.status == ToolStatus.NG and res.reason == 21 and "orange" in res.message


def test_color_id_rejects_unknown_and_ambiguous(bgr_part):
    far = {"colors": [c for c in catalogue()["colors"] if c["name"] != "orange"]}
    res = run_tool(bgr_part, tool("c", "color.id", PATCH_ROI), resources=far)
    assert res.status == ToolStatus.NG and res.reason == 20 and res.values["colour"] == "unknown"
    twin = catalogue(orange2=(61, 140, 210))
    res = run_tool(bgr_part, tool("c", "color.id", PATCH_ROI), resources=twin)
    assert res.status == ToolStatus.NG and res.reason == 20 and res.values["margin"] < 1.0


def test_color_id_errors(bgr_part):
    mono = make_part_image(640, 480, center=C, seed=3).image
    assert run_tool(mono, tool("c", "color.id", PATCH_ROI), resources=catalogue()).reason == 92
    res = run_tool(bgr_part, tool("c", "color.id", PATCH_ROI), resources={})
    assert res.status == ToolStatus.ERROR and res.reason == 94
    bad = {"colors": [{"name": "x", "L": "a"}]}
    assert run_tool(bgr_part, tool("c", "color.id", PATCH_ROI), resources=bad).reason == 94


def test_color_area(bgr_part):
    roi = roi_rect(C[0] / 4, C[1] / 4 - 10.0, 24, 14)
    spec = tool("a", "color.area", roi, params={"reference": patch_lab((60, 140, 210)), "max_de": 5.0})
    res = run_tool(bgr_part, spec)
    assert res.status == ToolStatus.OK
    assert res.values["area_mm2"] == pytest.approx(16 * 8, rel=0.08)
    res = run_tool(bgr_part, tool("a", "color.area", roi))
    assert res.status == ToolStatus.ERROR and res.reason == 94
