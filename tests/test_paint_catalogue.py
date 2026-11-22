"""Paint catalogue (clcvision/tools/paint.py, lane PAINT-OCR 2026-11-21): parsing, defaults, teaching, colour maths."""
from __future__ import annotations

import numpy as np
import pytest

from clcvision.tools import paint as P
from clcvision.tools.colorimetry import bgr_to_lab, ciede2000


def test_the_original_nine_paints_are_the_default_untaught_catalogue():
    cat = P.default_catalogue()
    assert [e.code for e in cat] == ["1AW", "2AW", "2AS", "5AW", "A7E", "9AW", "A9E", "L8E", "V9G"]
    half_dome = next(e for e in cat if e.code == "A9E")
    assert half_dome.name == "Half Dome" and not half_dome.taught and half_dome.display_hex == "#77736e"
    assert ciede2000(np.array([half_dome.refs[0]]), np.array([[48.6, 0.6, 3.3]]))[0] < 1.0


def test_catalogue_round_trips_and_accepts_color_id_and_hex_entries():
    cat = P.default_catalogue()
    again = P.parse_catalogue(P.catalogue_json(cat))
    assert [(e.name, e.code, e.kind) for e in again] == [(e.name, e.code, e.kind) for e in cat]
    mixed = P.parse_catalogue([{"name": "Tile", "L": 90, "a": 0, "b": 1},
                               {"name": "Swatch", "display_hex": "#4d5828"},
                               {"name": "Bare plastic", "kind": "substrate", "refs": [[30, 0, 0]], "tolerance": 6}])
    assert mixed[0].refs == [[90.0, 0.0, 1.0]] and mixed[1].refs[0][2] > 20 and mixed[2].kind == "substrate"


@pytest.mark.parametrize("bad, words", [
    ({"entries": [{"name": "A", "refs": [[50, 0, 0]]}, {"name": "a", "refs": [[60, 0, 0]]}]}, "unique"),
    ([{"name": "A"}], "no colour"),
    ([{"name": "A", "refs": [[150, 0, 0]]}], "not a valid"),
    ([{"name": "A", "refs": [[50, 0]]}], "[L, a, b]"),
    ([{"name": "A", "kind": "metal", "refs": [[50, 0, 0]]}], "kind"),
    ([{"name": "A", "refs": [[50, 0, 0]], "tolerance": 0}], "tolerance"),
    ({"entries": "x"}, "list"),
])
def test_bad_catalogues_are_refused_in_plain_words(bad, words):
    with pytest.raises(ValueError, match=None) as err:
        P.parse_catalogue(bad)
    assert words in str(err.value)


def test_entry_matches_by_name_or_code():
    e = P.PaintEntry("Half Dome", "A9E", refs=[[50, 0, 0]])
    assert e.matches("half dome") and e.matches("a9e") and not e.matches("") and not e.matches("2AW")


def test_teaching_sets_refs_and_tolerance_from_the_spread_without_touching_the_input():
    base = P.default_catalogue()
    labs = np.array([[59.0, 9.0, 4.0], [60.0, 8.5, 4.5], [58.5, 9.5, 3.8]])
    taught, report = P.teach_entry(base, "Half Dome", labs, source="test")
    hd = next(e for e in taught if e.name == "Half Dome")
    assert hd.taught and hd.code == "A9E" and hd.n == 3 and len(hd.refs) == 3
    spread = float(ciede2000(labs, labs.mean(axis=0)[None, :]).max())
    assert hd.tolerance == pytest.approx(max(4.0, 1.5 * spread + 2.0), abs=1e-3)
    assert report["spread_de"] == pytest.approx(spread, abs=1e-3)
    assert not next(e for e in base if e.name == "Half Dome").taught            # input list untouched


def test_teaching_keeps_at_most_six_representative_refs_and_appends_on_request():
    rng = np.random.default_rng(2)
    labs = np.column_stack([rng.uniform(55, 62, 20), rng.uniform(7, 10, 20), rng.uniform(3, 6, 20)])
    taught, _ = P.teach_entry([], "Half Dome", labs, "A9E")
    assert len(taught[0].refs) == P.MAX_REFS and taught[0].n == 20
    more, _ = P.teach_entry(taught, "Half Dome", np.array([[40.0, 1.0, 0.0]]), append=True)
    assert more[0].n == 21 and any(abs(r[0] - 40.0) < 1e-6 for r in more[0].refs)   # the outlier is kept as a ref


def test_teaching_warns_when_two_paints_look_alike_on_this_camera():
    cat, _ = P.teach_entry([], "Half Dome", np.array([[36.2, 0.5, -0.4], [35.8, 0.8, -0.3]]), "A9E")
    cat, report = P.teach_entry(cat, "Forest Green", np.array([[36.8, 1.0, 0.3]]), "5AW")
    assert any("Half Dome" in w and "ambiguous" in w for w in report["warnings"])


def test_teaching_refuses_nonsense():
    with pytest.raises(ValueError):
        P.teach_entry([], "X", np.zeros((0, 3)))
    with pytest.raises(ValueError):
        P.teach_entry([], "X", np.array([[50.0, 0.0, 0.0]]), kind="metal")


def test_linear_light_path_matches_the_station_lab_and_hex_round_trips():
    px = np.random.default_rng(1).integers(0, 256, (500, 3)).astype(np.uint8)
    assert float(np.abs(bgr_to_lab(px) - P.linear_to_lab(P.linear_bgr(px))).max()) < 0.5
    for hx in ("#77736e", "#4d5828", "#f0f1ed"):
        assert P.lab_to_hex(P.hex_to_lab(hx)) == hx
    with pytest.raises(ValueError):
        P.hex_to_lab("green")
