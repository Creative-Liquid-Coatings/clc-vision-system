"""Lane CAMFIX (PIN3 report item 10): the return home waits out the PTZ head's command delay.

On the PTZ simulator (command delay 0.5 s, the live HD Camera ~0.1-0.85 s) a trigger right after the previous one's
return home found the head still at the close-up, perfectly still: _confirm_home took that for "home", wrote the home
view again and found Zoom far from home -> NOT EVALUATED 2004 "did not return to Zoom=...". Lane PIN3's rig waited
1 s between triggers to dodge it; these tests trigger back to back.
"""
from __future__ import annotations

import time

import pytest

from clcvision.acquisition import dshow
from clcvision.runtime import aim as aimmod
from tests.test_pin3_aim import _rig, _trigger_once, judged, program


@pytest.fixture
def rig(monkeypatch):
    r = _rig(monkeypatch)
    yield r
    r.h.close()
    dshow.forget()


def test_a_quick_re_trigger_after_the_return_home_is_judged(rig):
    prog = program(rig.cam, rig.optics, sticker=False)
    judged(_trigger_once(rig.st, prog))
    for _ in range(3):                                      # back to back: the head is still on its command delay
        t0 = time.monotonic()
        out = _trigger_once(rig.st, prog)
        assert "judged" in out, out.get("not_evaluated")
        assert time.monotonic() - t0 < 20.0


def test_confirm_home_waits_for_the_head_to_start_when_it_is_not_home_yet(rig, monkeypatch):
    """The wait for a still picture only counts after the picture moved or the command delay passed, and only while
    the head does not report the home position yet (no extra wait when it is home already)."""
    seen: list[float] = []
    real = aimmod.AimShooter._wait_still

    def spy(self, role, min_ms, max_ms, ready_ms=0.0, zoom_target=None):
        seen.append(ready_ms)
        return real(self, role, min_ms, max_ms, ready_ms, zoom_target)

    monkeypatch.setattr(aimmod.AimShooter, "_wait_still", spy)
    prog = program(rig.cam, rig.optics, sticker=False)
    judged(_trigger_once(rig.st, prog))
    seen.clear()
    assert rig.st._aim.wait_home("main") is None          # just sent home: the head is not home yet
    assert seen and seen[0] >= 500.0                      # the delay (0.5 s simulator) is waited out
    home = prog.cameras[0]
    seen.clear()
    assert rig.st._aim._confirm_home("main", (8000, home, 0), None) is None    # home already
    assert seen and seen[0] == 0.0                        # no extra wait
