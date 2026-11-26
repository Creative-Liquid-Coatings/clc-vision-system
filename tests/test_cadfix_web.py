"""Lane CADFIX (2026-11-25), items 2-4: Identify never names a part from something that is not the part, the wizard
can click the label and move any site, Statistics show the measure the parts fail on."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from clcvision.inspect import autoroute
from clcvision.inspect.autoroute import ASK_AREA, AutoRouteError, apply_moves, part_region
from clcvision.model.program import Limits
from clcvision.web.routes._trend import _pick_failing

JS = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "js" / "auto-program.js"


# ---------------------------------------------------------------- item 2: the part region on a whole picture
def _room(box, colour=(40, 50, 60), size=(1080, 1920)):
    img = np.full((*size, 3), (180, 175, 170), np.uint8)
    x0, y0, x1, y1 = box
    cv2.rectangle(img, (x0, y0), (x1, y1), colour, -1)
    return img


def test_a_part_in_front_of_the_background_is_a_trusted_region():
    r = part_region(_room((600, 300, 1300, 850)))
    assert r["ok"] and r["sides"] == 0 and 0.15 < r["cover"] < 0.25


def test_a_small_detail_is_not_the_part():
    r = part_region(_room((900, 500, 1100, 700)))           # 2 % of the picture: a label, a lamp, a clip
    assert not r["ok"] and r["cover"] < 0.06 and "detail" in r["why"]


def _furniture(monkeypatch):
    # the colour-blob finder reports an object that runs off three picture sides (a cabinet or a bench)
    monkeypatch.setattr(autoroute, "_blob_box", lambda image, pad=0.08, with_raw=False:
                        ((0, 300, 1920, 1080), (0.0, 330.0, 1920.0, 1080.0)) if with_raw else (0, 300, 1920, 1080))


def test_furniture_running_off_the_picture_is_not_the_part(monkeypatch):
    _furniture(monkeypatch)
    r = part_region(_room((0, 330, 1919, 1079)))
    assert not r["ok"] and r["sides"] == 3 and "furniture" in r["why"]


def test_identify_asks_for_the_area_instead_of_naming_the_furniture(monkeypatch):
    from tests.fixtures.autoroute.scene import cad_library
    from clcvision.cad.model import CadLibrary
    _furniture(monkeypatch)
    with pytest.raises(AutoRouteError) as e:
        autoroute.identify(_room((0, 330, 1919, 1079)), CadLibrary(cad_library()))
    assert str(e.value).startswith(ASK_AREA)


def test_identify_asks_when_the_whole_picture_fit_is_unsure(monkeypatch):
    """LIVE2: no object found, the drawing fitted to the cabinet, LH side A at 42 % (not sure) -> ask, never name."""
    from tests.fixtures.autoroute.scene import cad_library
    from clcvision.cad.model import CadLibrary
    lib = CadLibrary(cad_library())
    img = np.full((1080, 1920, 3), 120, np.uint8)
    monkeypatch.setattr(autoroute, "part_region", lambda image: {"box": None, "ok": False, "why": "nothing", "cover": None, "sides": None})
    monkeypatch.setattr(autoroute, "segment_part", lambda image, box: np.pad(np.ones((400, 600), np.uint8) * 255, ((300, 380), (600, 720))))
    try:
        autoroute.identify(img, lib)
    except AutoRouteError as exc:
        assert str(exc).startswith(ASK_AREA) or "background" in str(exc)
    else:
        pytest.fail("named a part from a flat picture")


# ---------------------------------------------------------------- item 3: sites moved by hand
def _sites():
    return [{"id": "clip_1", "name": "Clip 1", "x": 100.0, "y": 100.0, "visible": False, "enabled": False,
             "why_off": "hidden behind the part"},
            {"id": "label", "name": "Label", "x": 500.0, "y": 400.0, "visible": True, "enabled": True, "why_off": ""}]


def test_a_moved_site_goes_where_it_was_put_and_is_switched_on():
    s = apply_moves(_sites(), {"clip_1": [321.4, 654.25], "nope": [1, 1]}, (1920, 1080))
    assert (s[0]["x"], s[0]["y"], s[0]["moved"], s[0]["enabled"], s[0]["why_off"]) == (321.4, 654.25, True, True, "")
    assert "moved" not in s[1] and (s[1]["x"], s[1]["y"]) == (500.0, 400.0)


def test_a_move_outside_the_picture_is_refused():
    with pytest.raises(AutoRouteError, match="outside the picture"):
        apply_moves(_sites(), {"label": [2000, 10]}, (1920, 1080))


def test_the_wizard_offers_click_the_label_and_move():
    js = JS.read_text(encoding="utf-8")
    for s in ('"Click the label"', 'startPick({ kind: "move"', 'startPick({ kind: "label" })', "label: S.label, moves: S.moves",
              '"Put the sites back"'):
        assert s in js, s


def test_identify_again_clears_the_old_answer_before_asking():
    js = JS.read_text(encoding="utf-8")
    i = js.index("async function identify(")
    body = js[i:js.index("\n}\n", i)]
    assert body.index("S.ident = null; stepIdentify()") < body.index('api("POST", "/api/auto/identify"')


# ---------------------------------------------------------------- item 4: the measure that fails
def _program():
    lim = {"missing_pct": Limits(hi=17.52), "extra_pct": Limits(hi=3.32), "largest_missing_pct": Limits(hi=12.0)}
    return SimpleNamespace(tools=[SimpleNamespace(id="silhouette", limits=lim)])


def _row(rid, missing, extra, as_text=True):
    v = {"missing_pct": missing, "extra_pct": extra, "largest_missing_pct": 1.0}
    return (rid, 1.0 * rid, "NG", 100.0, 1, "silhouette", 2, json.dumps(v) if as_text else v)


@pytest.mark.parametrize("as_text", [True, False])          # SQL path (JSON text) and the result-list path (dict)
def test_statistics_show_the_measure_the_outline_check_fails_on(as_text):
    rows = [_row(i, 4.0 + 0.1 * i, 5.2 + 0.1 * i, as_text) for i in range(5)]
    chosen, out = _pick_failing(_program(), {"silhouette": ["missing_pct", "extra_pct", "largest_missing_pct"]}, rows)
    assert chosen == {"silhouette": "extra_pct"}
    assert [r[7] for r in out] == pytest.approx([5.2, 5.3, 5.4, 5.5, 5.6])


def test_with_no_failure_the_first_limited_value_stays():
    rows = [_row(i, 4.0, 1.0) for i in range(3)]
    chosen, out = _pick_failing(_program(), {"silhouette": ["missing_pct", "extra_pct", "largest_missing_pct"]}, rows)
    assert chosen == {"silhouette": "missing_pct"} and [r[7] for r in out] == [4.0, 4.0, 4.0]


# ---------------------------------------------------------------- item 6: build an all-draft number again
def _save_client(tmp_path):
    from urllib.parse import quote

    from fastapi.testclient import TestClient

    from clcvision.inspect import get_captures
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    ctx = build_fake_context(data_dir=tmp_path)
    st = get_captures(ctx)
    cid = st.create(np.zeros((120, 160, 3), np.uint8), kind="frame", user="t")["id"]
    raw = ctx.programs.get(117, 12).model_dump(mode="json")
    st.save_json(cid, "auto-program", raw)
    c = TestClient(create_app(ctx, version="test"))
    c.cookies.set("clcv_user", quote("t|engineer", safe=""))
    return ctx, c, cid


def test_save_again_replaces_the_draft_of_the_same_number(tmp_path):
    ctx, c, cid = _save_client(tmp_path)
    first = c.post("/api/auto/save", json={"capture_id": cid, "name": "first", "number": 555})
    assert first.status_code == 200 and first.json()["revision"] == 1
    again = c.post("/api/auto/save", json={"capture_id": cid, "name": "again", "number": 555})
    assert again.status_code in (400, 409) and "already exists" in again.text           # unchanged without revise
    again = c.post("/api/auto/save", json={"capture_id": cid, "name": "again", "number": 555, "revise": True})
    assert again.status_code == 200, again.text
    assert (again.json()["number"], again.json()["revision"], again.json()["state"]) == (555, 1, "draft")
    assert ctx.programs.get(555, 1).name == "again"


def test_save_again_never_touches_an_approved_program(tmp_path):
    ctx, c, cid = _save_client(tmp_path)
    if all(getattr(p, "state", "draft") == "draft" for p in [ctx.programs.get(117, 12)]):
        pytest.skip("the fake program 117 is a draft here")
    r = c.post("/api/auto/save", json={"capture_id": cid, "number": 117, "revise": True})
    assert r.status_code in (400, 409) and "approved revision" in r.text
