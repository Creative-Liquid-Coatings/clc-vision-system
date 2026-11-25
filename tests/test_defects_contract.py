"""find_defects contract (INSPECT-BRIEF): output shape, masks, inputs, kinds, edge / highlight handling (lane DEFECT)."""
import time

import numpy as np
import pytest

from clcvision.inspect.defects import KINDS, find_defects, summarize, thresholds
from tests.fixtures.defects import surfaces as S

KEYS = {"type", "polygon", "bbox", "center", "length_px", "width_px", "area_px", "length_mm", "contrast", "score"}


def _scene(seed: int = 3, color: bool = False):
    return S.random_scene(seed, 640, 480, color=color, n_scratch=2, n_spot=2, n_stain=1 if color else 0, n_dent=0,
                          grain=3.0, gradient=30.0, noise=2.0)


def test_output_contract_and_order():
    sc = _scene(color=True)
    found = find_defects(sc.image)
    assert found, "scene has drawn defects"
    h, w = sc.image.shape[:2]
    for d in found:
        assert KEYS <= set(d)
        assert d["type"] in KINDS
        assert len(d["polygon"]) >= 3
        pts = np.asarray(d["polygon"])
        assert pts[:, 0].min() >= -1 and pts[:, 0].max() <= w and pts[:, 1].min() >= -1 and pts[:, 1].max() <= h
        assert all(isinstance(v, int) for v in d["bbox"]) and len(d["bbox"]) == 4
        assert len(d["center"]) == 2 and 0.0 <= d["score"] <= 1.0
        assert d["length_mm"] is None and d["area_px"] > 0 and d["width_px"] >= 1.0
    scores = [d["score"] for d in found]
    assert scores == sorted(scores, reverse=True)
    assert summarize(found)["count"] == len(found)


def test_length_mm_uses_the_scale():
    sc = _scene()
    for d in find_defects(sc.image, px_per_mm=4.0):
        assert d["length_mm"] == pytest.approx(d["length_px"] / 4.0, abs=0.01)


def test_mask_limits_the_area_and_label_holes():
    img = S.make_surface(640, 480, seed=5, grain=3.0, gradient=20.0, noise=2.0)
    S.scratch(img, 160.0, 240.0, 80.0, 120.0, 2.0, -30.0)          # left half
    S.scratch(img, 480.0, 240.0, 10.0, 120.0, 2.0, -30.0)          # right half, under a "label"
    im = S.quantize(img)
    assert len([d for d in find_defects(im) if d["type"] == "scratch"]) == 2
    mask = np.zeros(im.shape, np.uint8)
    mask[:, 320:] = 255                                             # only the right half ...
    mask[180:300, 400:560] = 0                                      # ... minus the label over the right scratch
    assert [d for d in find_defects(im, mask) if d["type"] == "scratch"] == []
    assert find_defects(im, np.zeros_like(mask)) == []


def test_mask_outline_and_step_edges_are_not_scratches():
    img = S.make_surface(640, 480, seed=6, grain=2.0, gradient=0.0, noise=2.0)
    img[:, 330:] -= 60.0                                            # a dark half: strong straight step edge
    im = S.quantize(img)
    assert [d for d in find_defects(im) if d["type"] == "scratch"] == []    # inside the area: side test
    mask = np.zeros(im.shape, np.uint8)
    mask[:, :330] = 255                                             # mask outline on the step
    assert [d for d in find_defects(im, mask) if d["type"] == "scratch"] == []


def test_saturated_highlight_is_not_judged():
    img = S.make_surface(640, 480, seed=7, grain=2.0, gradient=0.0, noise=2.0)
    yy, xx = np.mgrid[0:480, 0:640]
    img[np.hypot(xx - 320, yy - 240) < 40] = 255.0                  # clipped specular blob
    assert [d for d in find_defects(S.quantize(img)) if d["type"] in ("spot", "dent")] == []


def test_input_formats_agree():
    sc = _scene(seed=4)
    ref = [(d["type"], round(d["center"][0]), round(d["center"][1])) for d in find_defects(sc.image)]
    assert ref
    mono16 = sc.image.astype(np.uint16) * 257
    one_ch = sc.image[:, :, None]
    for variant in (mono16, one_ch):
        got = [(d["type"], round(d["center"][0]), round(d["center"][1])) for d in find_defects(variant)]
        assert got == ref
    bgra = np.dstack([sc.image] * 3 + [np.full_like(sc.image, 255)])
    assert len([d for d in find_defects(bgra) if d["type"] == "scratch"]) == len([r for r in ref if r[0] == "scratch"])


def test_kinds_filter_and_errors():
    sc = _scene(color=True)
    only = find_defects(sc.image, kinds=("spot",))
    assert only and {d["type"] for d in only} == {"spot"}
    with pytest.raises(ValueError):
        find_defects(sc.image, kinds=("crack",))
    with pytest.raises(ValueError):
        find_defects(sc.image, np.ones((10, 10), np.uint8))


def test_sensitivity_mapping_is_monotonic():
    ks = [thresholds(s) for s in (0.0, 0.25, 0.5, 0.75, 1.0)]
    assert all(a[0] > b[0] and a[1] > b[1] for a, b in zip(ks, ks[1:]))
    assert thresholds(0.5) == pytest.approx((6.25, 4.0))


def test_1080p_region_runs_in_bounded_time():
    """Guard against pathological slow-downs (O(n^2) linking was 400 ms alone). Not the 300 ms target: the test
    machine is shared; measured timings are in the lane report."""
    sc = S.random_scene(1, 1920, 1080, color=True, n_scratch=6, n_spot=6, n_stain=2, n_dent=2,
                        grain=3.0, gradient=30.0, noise=2.0)
    find_defects(sc.image)                                          # warm-up
    runs = []
    for _ in range(3):
        t0 = time.perf_counter()
        find_defects(sc.image)
        runs.append((time.perf_counter() - t0) * 1000.0)
    assert sorted(runs)[1] < 2500.0, runs
