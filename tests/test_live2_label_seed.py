"""The label seed of the one-click program builder must lie ON the identified part (lane LIVE2, live station
2026-11-25: the part stands on an air filter; the part map of the box round the part called the filter's bright edge the
largest 'label', so the label close-up was planned on the filter and the real label - with its Data Matrix - was not)."""
from __future__ import annotations

from clcvision.inspect.autoroute import label_from_partmap

OUTLINE = [[533, 680], [708, 670], [859, 603], [960, 507], [1002, 399], [1002, 302], [1308, 322], [1288, 485],
           [1236, 668], [1202, 872], [533, 872]]


def _feat(fid, kind, cx, cy, w, h, conf=0.8, content=None):
    return {"id": fid, "type": kind, "center": [cx, cy], "size_px": [w, h], "confidence": conf, "content": content}


def _pm():
    return {"features": [
        _feat("F003", "label", 1290.0, 880.0, 212, 20, conf=0.9),          # the filter's edge, below the part: largest
        _feat("F004", "label", 682.0, 728.0, 76, 36, conf=0.7),            # the real label on the part
        _feat("F002", "code", 690.0, 726.0, 14, 14, conf=0.95, content="26241A63034581AW000039"),
        _feat("F006", "label", 1150.0, 420.0, 30, 30, conf=0.9),           # a bright patch on the part, no code
    ]}


def test_without_an_outline_the_largest_confident_label_wins_when_no_label_carries_a_code():
    pm = _pm()
    pm["features"] = [f for f in pm["features"] if f["type"] != "code"]
    assert label_from_partmap(pm)["source"] == "part map F003"           # unchanged behaviour


def test_without_an_outline_a_label_that_carries_a_code_wins():
    assert label_from_partmap(_pm())["source"] == "part map F004"


def test_a_label_beside_the_part_is_never_the_seed():
    seed = label_from_partmap(_pm(), OUTLINE)
    assert seed["source"] == "part map F004"
    assert (seed["x"], seed["y"]) == (682.0, 728.0)


def test_a_label_that_carries_a_code_beats_a_bare_label_on_the_part():
    pm = _pm()
    pm["features"][3]["size_px"] = [120, 90]                             # bigger and more confident, but no code
    pm["features"][3]["confidence"] = 0.99
    assert label_from_partmap(pm, OUTLINE)["source"] == "part map F004"


def test_nothing_on_the_part_gives_no_seed():
    pm = {"features": [_feat("F003", "label", 1290.0, 880.0, 212, 20)]}
    assert label_from_partmap(pm, OUTLINE) is None
    assert label_from_partmap(None, OUTLINE) is None
