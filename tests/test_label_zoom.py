"""lane LABEL: a label close-up whose letters come out larger than planned is retaken at a lower zoom (auto_capture.label_zoom).

Live HD Camera: letters 13700 -> 15 px, 14600 -> 20 px, 15068 -> 24 px, 15500 -> 27 px (the PTZ model, extrapolated past its
last calibrated zoom, planned 18 px at 15068); at 14240 the label read all fields on 20 of 20 live frames with 18 px letters.
"""
import math
import types

import numpy as np

from clcvision.inspect import auto_capture as ac

LIVE = [(12000, 10.0), (12800, 12.0), (13700, 15.0), (14600, 20.0), (15068, 24.0), (15500, 27.0)]


def letters_at(z):
    zs, ls = zip(*LIVE, strict=True)
    return float(np.exp(np.interp(z, zs, np.log(ls))))


class FakePtz:
    def __init__(self):
        self.zoom = 15068.0
        self.moves = []

    def ranges(self):
        return {"zoom": {"min": 0.0, "max": 16384.0}}

    def move(self, **kw):
        self.zoom = float(kw.get("zoom", self.zoom))
        self.moves.append(int(self.zoom))
        return types.SimpleNamespace(settled=True, settle_ms=0.0, frame=None)

    def autofocus_frame(self):
        return types.SimpleNamespace(image=np.full((4, 4), self.zoom, np.float32)), 1.0


def _patch(monkeypatch, readable_from=15.0):
    monkeypatch.setattr(ac, "settle_autofocus", lambda ptz, frame, sharp: (frame, 1.0, 600.0, {}))
    monkeypatch.setattr(ac, "label_readable",
                        lambda img: (letters_at(float(img[0, 0])) >= readable_from, letters_at(float(img[0, 0])), "x"))


def test_letters_too_large_lower_the_zoom_to_about_18_px(monkeypatch):
    _patch(monkeypatch)
    ptz = FakePtz()
    shot = {"pan": -4, "tilt": -18, "zoom": 15068}
    got = ac.label_zoom(ptz, shot, 24.0)
    assert got["frame"] is not None, got["trace"]
    assert ac.LABEL_LETTER_MIN <= got["letters_px"] <= ac.LABEL_LETTER_MAX
    assert 13700 <= got["zoom"] < 15068
    assert len(ptz.moves) <= ac.LABEL_ZOOM_TRIES


def test_unreadable_lower_zoom_keeps_the_planned_one(monkeypatch):
    _patch(monkeypatch, readable_from=math.inf)       # only the first close-up (taken before) read
    ptz = FakePtz()
    shot = {"pan": -4, "tilt": -18, "zoom": 15068}
    got = ac.label_zoom(ptz, shot, 24.0)
    assert got["frame"] is None
    assert ptz.moves[-1] == 15068                       # back at the planned zoom
