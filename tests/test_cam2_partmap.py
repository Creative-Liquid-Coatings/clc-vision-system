"""Lane CAM2 item 4: surface marks on glossy, textured parts without a taught reference (lane MAP2: 29-45 false marks
per real frame) are possible marks - not judged - and stay out of the summary's findings."""
from __future__ import annotations

from pathlib import Path

from clcvision.inspect import partmap

JS = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "js" / "page-inspect.js"


def _feat(kind: str, i: int = 0, conf: float = 0.9) -> dict:
    return {"type": kind, "subtype": "", "confidence": conf, "details": {}, "center": [10.0 * i, 10.0],
            "polygon": [[0, 0], [3, 0], [3, 1]], "content": "", "size_px": [3.0, 1.0]}


def test_unjudged_marks_are_possible_marks_outside_the_findings(monkeypatch):
    monkeypatch.setattr(partmap.defects, "available", lambda: True)
    marks = [_feat("scratch", i) for i in range(30)] + [_feat("spot", i) for i in range(5)]
    marks[0]["details"]["note"] = "thin line"
    partmap.mark_unjudged(marks)
    assert all(m["details"]["judged"] is False for m in marks)
    assert marks[0]["details"]["note"] == partmap.POSSIBLE_NOTE and marks[0]["details"]["finding"] == "thin line"
    s = partmap.summarize({"features": marks + [_feat("hole")], "outline": None}, None, [], {"defects", "holes"})
    assert "scratch" not in s["text"] and "spot" not in s["text"] and "surface not judged" in s["text"]
    assert s["counts"]["possible_marks"] == 35 and "scratch" not in s["counts"] and s["counts"]["hole"] == 1
    assert not s["confident"].get("scratch") and not s["confident"].get("spot")
    assert any(h.startswith("35 possible surface marks - not judged (teach a good-part reference to judge surfaces")
               for h in s["hints"])


def test_with_a_taught_reference_marks_are_judged_findings(monkeypatch):
    monkeypatch.setattr(partmap.defects, "available", lambda: True)
    marks = [_feat("scratch", i) for i in range(3)]
    s = partmap.summarize({"features": marks, "outline": None}, None, [], {"defects"})
    assert "3 scratches" in s["text"] and "possible_marks" not in s["counts"] and s["confident"]["scratch"] == 3


def test_no_marks_still_says_no_scratches(monkeypatch):
    monkeypatch.setattr(partmap.defects, "available", lambda: True)
    s = partmap.summarize({"features": [], "outline": None}, None, [], {"defects"})
    assert "no scratches found" in s["text"]


def test_analyze_marks_surface_findings_unjudged_without_reference():
    src = Path(partmap.__file__).read_text(encoding="utf-8")
    assert 'if not scene.options.get("surface_reference"):' in src and "mark_unjudged(results[\"defects\"])" in src


def test_inspect_page_shows_possible_marks_as_their_own_grey_group():
    js = JS.read_text(encoding="utf-8")
    assert 'possible: "Possible marks - not judged"' in js and 'possible: "--idle"' in js
    assert "groupOf(f)" in js
