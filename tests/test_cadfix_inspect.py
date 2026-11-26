"""Lane CADFIX (2026-11-25), item 5: a part partly out of view gets no verdict, plain-word 'left out' reasons, Cancel
reaches inside the 3D fit, a queued job says what it waits for."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from clcvision.inspect.drawing import compare, parse_drawing
from clcvision.inspect.drawing.compare import CANNOT_JUDGE
from clcvision.inspect.jobs import JobCancelled, JobManager
from tests.fixtures.drawings import synth

CENTRE = np.array([60.0, 40.0])


def _placed(scale, angle, size=(1280, 960)):
    m = synth.transform(scale, angle, False, 0, 0)
    m[:, 2] = np.array(size, float) / 2 - m[:, :2] @ CENTRE
    return m


@pytest.fixture(scope="module")
def drawing():
    return parse_drawing("plate.dxf", synth.dxf(synth.plate()))


# ---------------------------------------------------------------- 5a: part partly out of view
def test_a_part_partly_out_of_view_cannot_be_judged(drawing):
    m = _placed(5.0, 0.0)
    m[0, 2] += 450                     # the right part of the plate is off the picture
    rep = compare(synth.render(synth.plate(), m), drawing, px_per_mm=5.0, tolerance_mm=0.5)
    assert rep["verdict"] == CANNOT_JUDGE
    assert rep["reasons"][0].startswith("Cannot judge: move the part fully into view")
    assert any("outside the picture" in w for w in rep["warnings"])


def test_a_part_fully_in_view_is_still_judged(drawing):
    rep = compare(synth.render(synth.plate(), _placed(5.0, 10.0)), drawing, px_per_mm=5.0, tolerance_mm=0.5)
    assert rep["verdict"] == "OK"


# ---------------------------------------------------------------- 5b: 'left out' in plain words
def _lim(lo=None, hi=None):
    return SimpleNamespace(lo=lo, hi=hi)


def test_left_out_reason_names_the_measure_that_failed():
    from clcvision.inspect.auto_build import _fail_words
    r = SimpleNamespace(values={"missing_pct": 3.9, "extra_pct": 6.33}, status=SimpleNamespace(name="NG"),
                        message="NG: extra_pct 6.33 > 3.32")
    spec = SimpleNamespace(limits={"missing_pct": _lim(hi=17.52), "extra_pct": _lim(hi=3.32)})
    assert _fail_words(r, spec) == "it failed on the good part itself (outline extra 6.33, allowed up to 3.32)"
    r2 = SimpleNamespace(values={"score": 0.31}, status=SimpleNamespace(name="NG"), message="")
    assert "match score 0.31, needs at least 0.5" in _fail_words(r2, SimpleNamespace(limits={"score": _lim(lo=0.5)}))
    r3 = SimpleNamespace(values={}, status=SimpleNamespace(name="ERROR"), message="no picture from camera 'clip_1'.")
    assert _fail_words(r3, SimpleNamespace(limits={})) == "it could not run on the good part (no picture from camera 'clip_1')"


def test_left_out_reason_keeps_the_teachers_own_words():
    from clcvision.inspect.auto_build import _teach_why
    notes = ["clip_1: could not be taught (The area has too little contrast to teach a template.)."]
    assert _teach_why(notes, "clip_1", "the clip template could not be taught") == \
        "the clip template could not be taught: the area has too little contrast to teach a template"
    assert _teach_why([], "clip_2", "the clip template could not be taught") == "the clip template could not be taught"


# ---------------------------------------------------------------- 5c: Cancel inside the 3D fit
def test_cancel_stops_the_3d_fit_between_its_steps(tmp_path):
    from clcvision.cad.model import CadLibrary
    from clcvision.cad.register import register
    from clcvision.testing.cad import RH, image, make_library, poses
    lib = CadLibrary(make_library(tmp_path / "cad"))
    img = image("rh_good")
    p = np.asarray(poses()["rh_good"]["part_polygon_pct"]) * [19.2, 10.8]
    box = tuple(int(v) for v in (*(p.min(0) - 40), *(p.max(0) + 40)))
    calls = []

    def check():
        calls.append(1)
        raise JobCancelled()

    with pytest.raises(JobCancelled):
        register(img, lib.get(RH), box, focal=1180.0, check=check)
    assert len(calls) == 1             # stopped at the first step boundary, nothing fitted after it


def test_compare_cad_passes_cancel_to_the_fit(monkeypatch):
    from clcvision.inspect.drawing import cad3d
    seen = {}

    def fake_register(*a, **k):
        seen["check"] = k.get("check")
        raise JobCancelled()

    monkeypatch.setattr(cad3d, "register", fake_register)
    marker = lambda: None              # noqa: E731
    with pytest.raises(JobCancelled):
        img = np.full((480, 640, 3), 200, np.uint8)
        img[150:350, 200:450] = 30                   # a dark part on a light background
        cad3d.compare_cad(img, SimpleNamespace(part_number="P", hand="RH"),
                          region=[[100, 100], [500, 100], [500, 400], [100, 400]], cancel_check=marker, focal=500.0)
    assert seen.get("check") is marker


# ---------------------------------------------------------------- 5d: a queued job says what it waits for
def test_a_queued_job_names_what_it_waits_for():
    mgr = JobManager(workers=1)
    go = threading.Event()
    started = threading.Event()

    def slow(jc):
        started.set()
        go.wait(10)
        return 1

    a = mgr.submit("drawing-compare", slow, user="Ann")
    assert started.wait(5)
    b = mgr.submit("auto-identify", lambda jc: 2, user="Bob")
    c = mgr.submit("partmap", lambda jc: 3, user="Cy")
    try:
        assert b.state == "queued" and b.text.startswith("Waiting for a drawing compare (Ann, running)")
        assert "1 job queued before it" in c.text
        assert mgr.get(b.id).view()["text"] == b.text
    finally:
        go.set()
    assert mgr.wait(c.id, 10).state == "done" and mgr.wait(a.id, 10).state == "done"
