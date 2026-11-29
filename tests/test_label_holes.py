"""Lane LABEL follow-up 2: the builder's hole windows must sit on the holes (live 2026-11-28: every mounting-hole window
of the rebuilt No.102 sat 45-80 px beside its hole on flat plastic; hole 3 read 36-61 % open on a good part, 4 of 20 good
triggers NG). Real crops of the HD Camera's shot_03 (rail with the five mounting holes), x 440-1780, y 300-720."""
import json
import math
from pathlib import Path

import cv2
import numpy as np

from clcvision.inspect import auto_holes

FIX = Path(__file__).parent / "fixtures" / "holes"
META = json.loads((FIX / "sites.json").read_text())
# where the holes really are in the new build's close-up (checked by eye on the live picture), crop coordinates
TRUE_NEW = {"mount_hole_1": (100, 52), "mount_hole_2": (114, 168), "mount_hole_3": (1211, 367),
            "mount_hole_4": (683, 302), "mount_hole_5": (136, 284)}


def _img(name):
    return cv2.imread(str(FIX / name), cv2.IMREAD_GRAYSCALE)


def _sites(key):
    return {k: tuple(v) for k, v in META[key].items()}


def test_hole_windows_move_together_onto_the_holes():
    for pic in ("rail_new_build.png", "rail_new_1231.png"):
        out, move = auto_holes.refine_holes(_img(pic), _sites("new"), search_px=125)
        assert -90 <= move[0] <= -60 and -25 <= move[1] <= 0, move
        for k, (tx, ty) in TRUE_NEW.items():
            assert math.hypot(out[k]["x"] - tx, out[k]["y"] - ty) <= 8, (pic, k, out[k])
            assert out[k]["found"] and out[k]["score"] > 3 * max(out[k]["score_before"], 0.1), (pic, k, out[k])


def test_correct_windows_stay_where_they_are():
    out, move = auto_holes.refine_holes(_img("rail_old_1213.png"), _sites("old"), search_px=125)
    assert move == (0, 0), move                                  # no clear common move: each window looks round itself
    for k, (x, y, r) in _sites("old").items():
        assert math.hypot(out[k]["x"] - x, out[k]["y"] - y) <= 2.2 * r, (k, out[k])


def test_ambiguous_move_onto_the_filter_is_not_taken():
    """Live build 15:47: the windows were near the holes; the filter's pleat grid offered (59, 61) px nearly as well
    as another move - the windows must not jump onto the filter."""
    g = _img("rail_live3_round1.png")
    out, move = auto_holes.refine_holes(g, {k: tuple(v) for k, v in META["live3"].items()}, search_px=125)
    assert move == (0, 0), (move, out)


def test_one_strong_hole_does_not_block_the_common_move():
    """Live build 16:22 (e3efca0): the right move (-41, -5) scored 5.71 summed, a move carried by hole 4 alone 5.01 -
    'ambiguous', so the windows stayed 40 px beside holes 3, 4, 5 and those checks were left out. The median of the
    holes' scores makes the right move clear; all five windows land on their holes."""
    out, move = auto_holes.refine_holes(_img("rail_b4_round1.png"), _sites("b4"), search_px=125)
    assert abs(move[0] + 40) <= 6 and abs(move[1] + 9) <= 6, move
    for k, (tx, ty) in META["b4_true"].items():
        assert out[k]["found"], (k, out[k])
        assert math.hypot(out[k]["x"] - tx, out[k]["y"] - ty) <= 6, (k, out[k], (tx, ty))


def test_flat_plastic_has_no_hole():
    flat = np.full((300, 400), 27, np.uint8)
    flat = cv2.add(flat, np.random.default_rng(1).integers(0, 6, flat.shape, dtype=np.uint8))
    out, move = auto_holes.refine_holes(flat, {"h": (200.0, 150.0, 18.0)}, search_px=60)
    assert move == (0, 0) or not out["h"]["found"]
    assert not out["h"]["found"], out
    # the live hole-3 window: inside grey 30, ring 27 - no opening to judge, the check is left out
    assert not auto_holes.hole_window_ok(30.0, 27.0)
    assert auto_holes.hole_window_ok(72.0, 35.0)


def test_area_on_the_refined_window_is_stable_and_open():
    """On the refined window the hole reads clearly open in both pictures; on the old window it was noise."""
    for pic in ("rail_new_build.png", "rail_new_1231.png"):
        g = _img(pic)
        out, _ = auto_holes.refine_holes(g, _sites("new"), search_px=125)
        x, y, r = out["mount_hole_3"]["x"], out["mount_hole_3"]["y"], META["new"]["mount_hole_3"][2]
        yy, xx = np.ogrid[:g.shape[0], :g.shape[1]]
        d2 = (xx - x) ** 2 + (yy - y) ** 2
        inside = np.median(g[d2 <= (0.5 * r) ** 2])
        ring = np.median(g[(d2 >= (1.4 * r) ** 2) & (d2 <= (2.0 * r) ** 2)])
        assert auto_holes.hole_window_ok(inside, ring), (pic, inside, ring)


def _area_pct(g, x, y, r, mode, thr):
    yy, xx = np.ogrid[:g.shape[0], :g.shape[1]]
    inside = (xx - x) ** 2 + (yy - y) ** 2 <= r * r
    v = g[inside]
    hit = (v >= thr) if mode == "bright" else (v < thr)
    return 100.0 * float(hit.mean())


def _window(g, x, y, r_px):
    """The builder's hole window on a refined site: mode / threshold from the inside and ring medians."""
    gb = cv2.GaussianBlur(g, (0, 0), 1.0)
    yy, xx = np.ogrid[:g.shape[0], :g.shape[1]]
    d2 = (xx - x) ** 2 + (yy - y) ** 2
    gi = float(np.median(gb[d2 <= (0.5 * r_px) ** 2]))
    gr = float(np.median(gb[(d2 >= (1.4 * r_px) ** 2) & (d2 <= (2.0 * r_px) ** 2)]))
    return ("bright" if gi > gr else "dark"), (gi + gr) / 2.0, gr, max(3.0, 0.55 * r_px)


def test_blocked_hole_is_ng_on_the_refined_window():
    """NG proof: the window taught on the build picture reads the hole open on another good trigger, and a hole covered
    with the plastic around it (flash / plug) reads far below half the good value."""
    g0, g1 = _img("rail_new_build.png"), _img("rail_new_1231.png")
    out0, _ = auto_holes.refine_holes(g0, _sites("new"), search_px=125)
    for k in ("mount_hole_3", "mount_hole_4", "mount_hole_1"):
        r_px = META["new"][k][2]
        x, y = out0[k]["x"], out0[k]["y"]
        mode, thr, ring, roi_r = _window(g0, x, y, r_px)
        good0 = _area_pct(g0, x, y, roi_r, mode, thr)
        good1 = _area_pct(g1, x, y, roi_r, mode, thr)
        blocked = g1.copy()
        cv2.circle(blocked, (int(round(x)), int(round(y))), int(round(1.2 * r_px)), int(ring), -1)
        bad = _area_pct(blocked, x, y, roi_r, mode, thr)
        floor = 0.5 * min(good0, good1)
        assert good0 > 30 and good1 > 30 and abs(good0 - good1) < 15, (k, good0, good1)   # hole 1: ~46 % both
        assert bad < floor and bad < 10, (k, bad, floor)


def test_hole_floor_is_half_the_lowest_good_read():
    from clcvision.inspect.auto_build import HOLE_FLOOR_FRACTION, hole_floors
    from clcvision.model.program import Program, ROISpec, ToolSpec

    tools = [ToolSpec(id=f"mount_hole_{i}", type="presence.area", camera_role="main", name=f"Mounting hole {i} open",
                      roi=ROISpec(shape="circle", cx=0, cy=0, r=10)) for i in (3, 5)]
    prog = Program(number=1, name="t", tools=tools)
    rows = {t.id: {"id": t.id, "kind": "hole"} for t in tools}
    checks = [{"tool_id": "mount_hole_3", "kind": "open_area", "lo": 41.75, "min": 56.97, "n": 5},
              {"tool_id": "mount_hole_5", "kind": "open_area", "lo": 5.0, "min": 9.0, "n": 5}]
    out = hole_floors(prog, checks, rows)
    assert checks[0]["lo"] == round(HOLE_FLOOR_FRACTION * 56.97, 2) and checks[0]["changed"]
    assert [tid for tid, _why in out] == ["mount_hole_5"] and "no clear opening" in out[0][1]
    # the live false NG reads (36.5-41 %) pass the new floor
    assert all(v >= checks[0]["lo"] for v in (36.54, 37.65, 38.63, 40.99))


def test_a_pattern_of_the_wrong_size_is_fitted_and_hole_5_is_kept():
    """Live build 18:43 (f97b1e8, one clips+holes close-up at zoom 3905): the drawing's hole pattern was ~5 % too small in
    the picture (holes 5 -> 4: 379 px predicted, ~405 seen), no single move fitted, the windows stayed beside the holes
    and hole 5 was left out. The fit now also searches the pattern's size: holes 2, 4, 5 land on their holes."""
    cx, cy = META["b8_centre"]
    for i in (1, 2, 3):
        g = _img(f"rail_b8_round{i}.png")
        out, move = auto_holes.refine_holes(g, _sites("b8"), centre=(cx, cy))
        assert move != (0, 0)
        for k, (tx, ty) in META["b8_true"].items():
            assert out[k]["found"], (i, k, out[k])
            assert math.hypot(out[k]["x"] - tx, out[k]["y"] - ty) <= 6, (i, k, out[k], (tx, ty))


def test_hole_5_covered_is_ng_on_real_crops():
    """NG proof, 6/6: hole 5's window taught on round 1 reads it open on rounds 1-3; covered with the plastic round it
    (ring grey, or the wider surround) it reads far below half the lowest good read."""
    cx, cy = META["b8_centre"]
    g0 = _img("rail_b8_round1.png")
    out, _ = auto_holes.refine_holes(g0, _sites("b8"), centre=(cx, cy))
    r_px = META["b8"]["mount_hole_5"][2]
    x, y = out["mount_hole_5"]["x"], out["mount_hole_5"]["y"]
    mode, thr, ring, roi_r = _window(g0, x, y, r_px)
    goods = [_area_pct(_img(f"rail_b8_round{i}.png"), x, y, roi_r, mode, thr) for i in (1, 2, 3)]
    floor = 0.5 * min(goods)
    assert min(goods) > 90, goods
    yy, xx = np.ogrid[:g0.shape[0], :g0.shape[1]]
    d2 = (xx - x) ** 2 + (yy - y) ** 2
    bad = []
    for i in (1, 2, 3):
        g = _img(f"rail_b8_round{i}.png")
        for lo, hi in ((1.4, 2.0), (2.0, 3.0)):
            fill = int(np.median(g[(d2 >= (lo * r_px) ** 2) & (d2 <= (hi * r_px) ** 2)]))
            b = g.copy()
            cv2.circle(b, (int(round(x)), int(round(y))), int(round(1.2 * r_px)), fill, -1)
            bad.append(_area_pct(b, x, y, roi_r, mode, thr))
    assert len(bad) == 6 and all(v < floor for v in bad), (bad, floor)
