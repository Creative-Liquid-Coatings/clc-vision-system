"""Lane LABEL follow-up: the label close-up must be in focus when the builder takes it (live 2026-11-28 14:43: the
autofocus was still hunting at zoom 15068, the close-up blurred, focus 4078 learned instead of ~2250)."""
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from clcvision.inspect import auto_capture
from clcvision.inspect.auto_label import label_in_closeup

FIX = Path(__file__).parent / "fixtures" / "label"


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeAF:
    """A camera whose autofocus hunts: the focus read-back of the live trace (zoom 15068, 2026-11-28 14:48: 2554 at
    arrival, 2250 from 1.67 s on); the picture is sharp only near 2250. Every grab advances the clock by 1/30 s."""

    def __init__(self, img, sharp_focus=2250.0, trace=((0.0, 2554.0), (0.33, 2447.0), (0.49, 2286.0), (0.68, 2196.0),
                                                       (0.99, 2204.0), (1.17, 2239.0), (1.35, 2264.0), (1.67, 2250.0))):
        self.img, self.sharp_focus, self.trace = img, sharp_focus, trace
        self._clock = Clock()
        self.manual: float | None = None
        self.brackets = []

    def focus_now(self):
        if self.manual is not None:
            return self.manual
        f = self.trace[0][1]
        for t, v in self.trace:
            if self._clock.t >= t:
                f = v
        return f

    def frame(self):
        d = abs(self.focus_now() - self.sharp_focus)
        k = int(min(61, 1 + 2 * round(d / 12.0)))
        return SimpleNamespace(image=cv2.GaussianBlur(self.img, (k, k), 0) if k > 1 else self.img.copy(), meta={})

    def grab(self):
        self._clock.t += 1 / 30.0
        return self.frame()

    def pose(self):
        return {"pan": -4.0, "tilt": -18.0, "zoom": 15068.0, "focus": self.focus_now(), "autofocus": self.manual is None}

    def focus_bracket(self, center, span, steps=5, overshoot=0.0):
        vals = [center + span - i * (2 * span / max(steps - 1, 1)) for i in range(steps)]
        curve, best = [], None
        for v in vals:
            self.manual = v
            f = self.grab()
            s = auto_capture._sharp(f.image)
            curve.append((v, round(s, 2)))
            if best is None or s > best[1]:
                best = (f, s, v)
        self.manual = best[2]
        self.brackets.append((center, span, steps))
        return best[0], best[1], best[2], curve


def _scene():
    g = np.full((540, 960), 40, np.uint8)
    lab = cv2.imread(str(FIX / "label_z13700.png"), cv2.IMREAD_GRAYSCALE)
    h, w = lab.shape
    g[60:60 + h, 100:100 + w] = lab
    return cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)


def test_settle_autofocus_waits_for_the_hunt_to_end():
    cam = FakeAF(_scene())
    first = cam.frame()                                  # the frame right after the move: focus 2554, blurred
    s0 = auto_capture._sharp(first.image)
    frame, sharp, focus, info = auto_capture.settle_autofocus(cam, first, s0)
    assert abs(focus - 2250.0) <= 20, focus             # the settled focus, not the hunting one
    assert sharp > 3 * s0 and info["af_wait_ms"] >= 1500
    assert auto_capture.label_readable(frame.image)[0]


def test_settle_autofocus_returns_quickly_on_a_still_camera():
    cam = FakeAF(_scene(), trace=((0.0, 2250.0),))
    f = cam.frame()
    _frame, _sharp, focus, info = auto_capture.settle_autofocus(cam, f, auto_capture._sharp(f.image))
    assert focus == 2250.0 and info["af_wait_ms"] <= 700


def test_old_two_frames_agree_test_would_take_the_blurred_frame():
    cam = FakeAF(_scene())
    a, b = cam.grab(), cam.grab()                        # two frames during the hunt: equally blurred, they "agree"
    sa, sb = auto_capture._sharp(a.image), auto_capture._sharp(b.image)
    assert abs(sa - sb) <= 0.06 * max(sa, sb)            # control.FOCUS_STABLE would call this settled
    assert not auto_capture.label_readable(b.image)[0]   # ... but nothing on the label can be read


def test_label_refocus_sweeps_by_hand_and_finds_the_letters():
    cam = FakeAF(_scene(), sharp_focus=2250.0, trace=((0.0, 4078.0),))   # autofocus stuck on the wrong value
    assert not auto_capture.label_readable(cam.frame().image)[0]
    _frame, _sharp, focus, curve, (ok, _letters, what) = auto_capture.label_refocus(cam, 4078.0, {"min": 0, "max": 16383})
    assert abs(focus - 2250.0) <= 200 and ok and "RH" in what
    assert len(cam.brackets) == 2 and len(curve) == auto_capture.LABEL_SWEEP_STEPS + 5


def test_capture_shots_refocuses_a_blurred_label_shot(monkeypatch):
    cam = FakeAF(_scene(), sharp_focus=2250.0, trace=((0.0, 4078.0),))
    moves = []
    cam.ranges = lambda: {"focus": {"min": 0, "max": 16383, "auto_capable": True}}
    cam.move = lambda **kw: (moves.append(kw), SimpleNamespace(frame=None, settled=True, settle_ms=10.0))[1]
    cam.autofocus_frame = lambda: (cam.frame(), auto_capture._sharp(cam.frame().image))
    plan = {"shots": [{"id": "shot_01", "sites": ["label"], "kind": "label", "names": ["Label"], "pan": -4, "tilt": -18,
                       "zoom": 15068}]}
    out = auto_capture.capture_shots(cam, plan, restore=False)
    s = out["shots"][0]
    assert s["label"]["refocused"] and s["label"]["readable"], s["label"]
    assert abs(s["focus"] - 2250.0) <= 200                # the focus the program learns for run time
    assert s["label"]["focus_before"] == 4078.0


def test_capture_shots_leaves_a_sharp_label_shot_alone():
    cam = FakeAF(_scene(), trace=((0.0, 2250.0),))
    cam.ranges = lambda: {"focus": {"min": 0, "max": 16383, "auto_capable": True}}
    cam.move = lambda **kw: SimpleNamespace(frame=None, settled=True, settle_ms=10.0)
    cam.autofocus_frame = lambda: (cam.frame(), auto_capture._sharp(cam.frame().image))
    plan = {"shots": [{"id": "shot_01", "sites": ["label"], "kind": "label", "pan": -4, "tilt": -18, "zoom": 15068}]}
    s = auto_capture.capture_shots(cam, plan, restore=False)["shots"][0]
    assert s["label"]["readable"] and not s["label"]["refocused"] and not cam.brackets


def test_label_in_closeup_finds_the_label():
    img = _scene()
    c = label_in_closeup(img)
    assert c is not None and 300 < c[0] < 560 and 200 < c[1] < 330
    assert label_in_closeup(np.full((300, 400, 3), 40, np.uint8)) is None
