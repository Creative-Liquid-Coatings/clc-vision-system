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
    assert abs(move[0]) <= 5 and abs(move[1]) <= 5, move
    for k, (x, y, r) in _sites("old").items():
        # the common move is ~0; each window may settle within its own radius-scale neighbourhood
        assert math.hypot(out[k]["x"] - x, out[k]["y"] - y) <= 2.0 * r, (k, out[k])
        assert out[k]["found"], (k, out[k])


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
