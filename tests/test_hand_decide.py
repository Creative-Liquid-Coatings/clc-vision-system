"""Lane HAND: the shared RH / LH decision (inspect/hand.py) - pick always used, label first, then the inside of the
part among the outlines that fit; the outline alone never names a hand."""
from __future__ import annotations

import inspect

import numpy as np
import pytest

from clcvision.inspect import hand
from clcvision.inspect.detect.base import colour_word


class _Pose:
    def __init__(self, n: int) -> None:
        self.n = n

    def to_dict(self) -> dict:
        return {"n": self.n}


def _c(pn: str, hd: str, side: str, iou: float, structure: float) -> dict:
    return {"part_number": pn, "hand": hd, "side": side, "iou": iou, "structure": structure, "model": None,
            "pose": _Pose(int(iou * 100)), "source": "test", "edge_fit_px": 1.0}


@pytest.fixture
def no_render(monkeypatch):
    # decide() renders every hypothesis to score its inside; these tests give the scores directly
    monkeypatch.setattr(hand, "score", lambda image, cands, **k: None)


IMG = np.zeros((10, 10, 3), np.uint8)


def test_structure_decides_among_the_outlines_that_fit(no_render):
    # live 00:37 numbers: RH seen from B and LH seen from A share the outline; the ribs / towers say RH
    cands = [_c("PT01356769", "RH", "B", 0.9085, 0.27), _c("PT01356768", "LH", "A", 0.8943, 0.08),
             _c("PT01356768", "LH", "B", 0.72, 0.30)]           # a poor outline never wins on its inside
    d = hand.decide(IMG, cands)
    assert (d["part_number"], d["hand"], d["side"], d["decided_by"], d["confident"]) == \
        ("PT01356769", "RH", "B", "structure", True)
    assert not d["picked"] and d["station"]["part_number"] == "PT01356769"


def test_equal_insides_are_not_sure_and_an_outline_lean_never_names_the_hand(no_render):
    d = hand.decide(IMG, [_c("A1", "RH", "B", 0.90, 0.20), _c("A2", "LH", "A", 0.89, 0.19)])
    assert not d["confident"] and d["decided_by"] == "none"
    d = hand.decide(IMG, [_c("A1", "RH", "B", 0.90, 0.30), _c("A2", "LH", "A", 0.70, 0.01)])
    assert not d["confident"] and d["decided_by"] == "outline"
    assert any("cannot be told from the outline alone" in e for e in d["evidence"])


def test_the_label_wins(no_render):
    cands = [_c("PT01356769", "RH", "B", 0.90, 0.05), _c("PT01356768", "LH", "A", 0.91, 0.30)]
    d = hand.decide(IMG, cands, texts=["RH MIDNIGHT Prod Date 26241", "PT01216409-B-002"])
    assert (d["hand"], d["decided_by"], d["confident"]) == ("RH", "label", True)
    d = hand.decide(IMG, cands, texts=["Item PT01356768"])
    assert d["part_number"] == "PT01356768" and d["decided_by"] == "label"


def test_a_pick_is_always_used_and_says_what_the_station_thought(no_render):
    # QA4 live: the user picked PT01356769 and got PT01356768 LH back ('picked: true, decided_by structure')
    cands = [_c("PT01356769", "RH", "A", 0.856, 0.18), _c("PT01356769", "RH", "B", 0.84, 0.29),
             _c("PT01356768", "LH", "B", 0.73, 0.275), _c("PT01356768", "LH", "A", 0.85, 0.05)]
    d = hand.decide(IMG, cands, pick="PT01356769", picked_by="Casey")
    assert d["part_number"] == "PT01356769" and d["hand"] == "RH" and d["picked"] and d["decided_by"] == "pick"
    assert d["side"] == "B"                                 # the picked drawing's side: its inside matches B
    assert d["evidence"][0].startswith("Picked by Casey: PT01356769 RH")
    d = hand.decide(IMG, cands, pick="PT01356768")
    assert d["part_number"] == "PT01356768" and d["confident"] and d["picked"]
    assert d["station"]["part_number"] == "PT01356769"
    assert any("would have said PT01356769 RH" in e for e in d["evidence"])


def test_a_pick_that_does_not_line_up_is_said_plainly_with_the_station_answer(no_render):
    cands = [_c("PT01356769", "RH", "B", 0.90, 0.30), _c("PT01356768", "LH", "A", 0.55, 0.0)]
    with pytest.raises(hand.HandError) as exc:
        hand.decide(IMG, cands, pick="PT01356768")
    msg = str(exc.value)
    assert "does not line up" in msg and "PT01356769 RH" in msg and exc.value.station["part_number"] == "PT01356769"
    with pytest.raises(hand.HandError):
        hand.decide(IMG, cands, pick="NOPE")


def test_part_mask_flags_an_area_drawn_far_too_wide():
    img = np.full((300, 400, 3), (60, 90, 140), np.uint8)
    img[100:200, 150:260] = (40, 40, 40)                     # a dark part on a brown board
    ok, info = hand.part_mask(img, [[120, 80], [290, 80], [290, 220], [120, 220]])
    assert not info["loose"] and 0.3 < info["share"] < 0.7
    assert ok[150, 200] == 255 and ok[90, 130] == 0
    _m, whole = hand.part_mask(img, [[2, 2], [397, 2], [397, 297], [2, 297]])
    assert whole["loose"] or whole["share"] < 0.2


def test_black_under_warm_light_is_black():
    # the black RH arch panel on the HD Camera under the station's warm light: L* 29.8, a* 18.8, b* 7.3
    assert colour_word((29.8, 18.8, 7.3)) == "black"
    assert colour_word((28.2, 17.0, 6.5)) == "black"
    assert colour_word((40.0, 50.0, 10.0)) == "red"           # a real red part stays red
    assert colour_word((25.0, 24.5, 7.8)) != "black"          # dark brown wood (chroma 26) is not black


def test_the_arch_liner_message_names_no_brand():
    from clcvision.setup import arch_liner
    src = inspect.getsource(arch_liner)
    assert "Rivian label" not in src and "the part label must be on it" in src
