"""Auto-built presence checks: one-sided with a wide floor, so lighting drift passes and a missing feature fails."""
from clcvision.model.program import Limits
from clcvision.scan.build import PRESENCE_LO_RATIO, _harden_presence
from tests.test_runtime_fakes import make_program


def test_presence_checks_become_one_sided_with_a_wide_floor():
    prog = make_program(7)
    t0 = prog.tools[0]
    clip = t0.model_copy(update={"id": "clip_2", "type": "presence.area",
                                 "limits": {"area_pct": Limits(lo=17.88, hi=24.94, unit="%")}})
    hole = t0.model_copy(update={"id": "hole_8", "type": "presence.area",
                                 "limits": {"area_pct": Limits(lo=25.12, hi=33.99, unit="%")}})
    width = t0.model_copy(update={"id": "width_1", "type": "edge.width", "limits": {"width_mm": Limits(lo=10.0, hi=12.0)}})
    other = t0.model_copy(update={"id": "studio_check", "type": "presence.area",
                                  "limits": {"area_pct": Limits(lo=5.0, hi=9.0)}})
    p = prog.model_copy(update={"tools": [clip, hole, width, other]})
    out = _harden_presence(p, ["clip_2", "hole_8", "width_1"])
    c = out.tool("clip_2").limits["area_pct"]
    assert c.hi is None and abs(c.lo - round(PRESENCE_LO_RATIO * (17.88 + 24.94) / 2, 3)) < 1e-9
    assert c.check(27.07) and not c.check(5.0)          # the 1.5 % brighter picture passes; a missing clip fails
    h = out.tool("hole_8").limits["area_pct"]
    assert h.check(22.85) and not h.check(3.0)          # a blocked hole still fails
    assert out.tool("width_1").limits["width_mm"].hi == 12.0          # dimensions stay two-sided
    assert out.tool("studio_check").limits["area_pct"].hi == 9.0      # not built by this scan: untouched
    assert p.tool("clip_2").limits["area_pct"].hi == 24.94            # the input program is not modified


def test_a_vent_checked_by_area_still_catches_one_blocked_slot():
    prog = make_program(7)
    t0 = prog.tools[0]
    vent = t0.model_copy(update={"id": "vent_2_slots_8", "type": "presence.area",
                                 "limits": {"area_pct": Limits(lo=38.0, hi=42.0, unit="%")}})
    out = _harden_presence(prog.model_copy(update={"tools": [vent]}), ["vent_2_slots_8"])
    v = out.tool("vent_2_slots_8").limits["area_pct"]
    assert v.hi is None and abs(v.lo - round(40.0 * (1 - 0.5 / 8), 3)) < 1e-9     # half a slot below the centre
    assert v.check(39.0) and not v.check(40.0 * 7 / 8)                            # one blocked slot of 8 fails
