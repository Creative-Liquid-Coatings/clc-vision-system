"""Lane RUNTIME2 (2026-11-25): PTZ moves are verified (item 5)."""
from __future__ import annotations

import time
from typing import Any

from clcvision.ptz.control import FeaturePtz, HandleBackend, describe_missed
from clcvision.ptz.sim import PtzSimDriver, SimOptics


class LossyBackend:
    """Over the USB controls a zoom command sometimes never arrives (it reads 0, lane PTZ2): the first 'lose' writes
    that carry a zoom drop it."""

    def __init__(self, inner: Any, lose: int) -> None:
        self.inner, self.lose, self.dropped = inner, lose, 0
        self.latency_s = getattr(inner, "latency_s", 0.0)

    def read(self) -> dict[str, Any]:
        return self.inner.read()

    def grab(self, timeout_ms: int = 1000) -> Any:
        return self.inner.grab(timeout_ms)

    def write(self, feats: dict[str, Any]) -> dict[str, Any]:
        if self.lose > 0 and "Zoom" in feats:
            self.lose -= 1
            self.dropped += 1
            feats = {k: v for k, v in feats.items() if k != "Zoom"}
        return self.inner.write(feats) if feats else {}


def _ptz(lose: int) -> tuple[FeaturePtz, LossyBackend]:
    o = SimOptics(width=320, height=180)
    d = PtzSimDriver(width=320, height=180, optics=o, fps=60, time_scale=4.0)
    h = d.open("PTZSIM-01")
    be = LossyBackend(HandleBackend.of(h), lose)
    return FeaturePtz("PTZSIM-01", be), be


def test_a_zoom_that_does_not_arrive_is_sent_once_more():
    ptz, be = _ptz(lose=1)
    res = ptz.move(pan=0, tilt=0, zoom=8000, timeout_s=20)
    assert res.settled and res.resent == 1 and be.dropped == 1 and res.error == "", res
    assert abs(float(res.pose["zoom"]) - 8000) <= 64


def test_a_zoom_that_never_arrives_fails_clearly_and_soon():
    ptz, be = _ptz(lose=99)
    t0 = time.perf_counter()
    res = ptz.move(pan=0, tilt=0, zoom=8000, timeout_s=20)
    took = time.perf_counter() - t0
    assert not res.settled and res.resent == 1 and be.dropped == 2
    start = int(ptz.pose()["zoom"])            # where the zoom stayed (the simulator starts at 2000)
    assert f"zoom 8000 (it reports {start})" in res.error and "sent twice" in res.error, res.error
    assert res.to_dict()["error"] == res.error and ptz.stats["missed"] == 1
    assert took < 10.0                     # not the whole 20 s timeout


def test_describe_missed_in_plain_words():
    assert describe_missed({"zoom": (12000, 0), "pan": (7.0, 3.5)}) == "zoom 12000 (it reports 0), pan 7 (it reports 3.5)"
    assert describe_missed({}) == "the target"
