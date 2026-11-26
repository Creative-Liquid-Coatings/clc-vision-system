"""A virtual time base for simulator tests (lanes SPEED2 and FLAKY, 2026-11-25).

Simulated seconds pass only when someone waits: the simulator per grabbed frame (its frame interval plus frame_s of
work), the controller by its own sleeps. Pass now / frame / wall to PtzSimDriver(clock=, sleep=, wall=) and now /
sleep / wall to the controller (FeaturePtz(clock=, sleep=, wall=), AimShooter(clock=, sleep=)). A test on this clock
sees the same frames at any CPU load.
"""
from __future__ import annotations


class VirtualClock:
    """Simulated seconds that pass only when someone waits (lane SPEED2, 2026-11-25).

    The simulator's own clock is wall time x time_scale, so a CPU stall on a loaded PC moved the camera on between
    'settled' and the grab, and panorama tiles landed up to 4 px off (max 2.45-4.04 px under 80 % CPU, ~1.3 median;
    fine on an idle PC). Here the camera advances 1/fps per grabbed frame and by every sleep of the controller (its
    own clock= / sleep= hooks), so the whole capture is the same at any CPU load. The motion, settling, backlash and
    autofocus models are unchanged - only the time base is no longer the wall clock.

    frame_s: simulated time one grabbed frame costs besides its frame interval (rendering + processing): ~5 ms of
    wall time on an idle PC x time_scale 20 = 0.1 s, the conditions these limits were set under. (SPEED2 found 0.05
    failing the panorama check; lane FLAKY traced that to the calibrated focal length, fixed in ptz/model.py
    _refine_f: 0.06 / 0.08 / 0.1 / 0.15 / 0.2 now give max 0.70 / 0.86 / 0.80 / 1.61 / 1.07 px.)

    wall() (lane FLAKY): the wall clock of this time base - the frame timestamps and the controller's command times
    (FeaturePtz(wall=...)). With only now/sleep virtual, the controller still compared frame times with time.time(), so
    which frames counted as 'before the head can have moved' (and the command-to-motion delay calibration measured)
    depended on the CPU load: different frames, a different calibration and panorama in every run (max 1.4-2.9 px).
    Now two runs give the same numbers to the last digit at any load."""

    def __init__(self, frame_s: float = 0.1, time_scale: float = 20.0) -> None:
        self.t = 0.0
        self.frame_s = float(frame_s)
        self.time_scale = float(time_scale)
        self.epoch = 1_795_000_000.0            # a fixed wall-clock start: frame timestamps look like real ones

    def now(self) -> float:
        return self.t

    def wall(self) -> float:
        return self.epoch + self.t / self.time_scale

    def sleep(self, seconds: float) -> None:
        self.t += max(0.0, float(seconds))

    def frame(self, seconds: float) -> None:
        """The simulator's wait for the next frame (1/fps) plus the work of one frame."""
        self.t += max(0.0, float(seconds)) + self.frame_s
