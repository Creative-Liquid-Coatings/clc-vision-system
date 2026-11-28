"""lane LABEL follow-up 7: the label's fields are taught from the good rounds by majority under the tolerant compare.

Live build c20261128-180906-265939 (label at 14111 zoom, 17 px letters): round 3 read nothing, the four other rounds read
the part number as PT01216409-B-002 / B-002 / B.002 / 8.002 - the all-rounds rule taught nothing and the build failed.
"""
from clcvision.tools import labelfields as lf

CODE = {"code": "26241A63034581AW000039", "code_date": "26241", "code_paint": "1AW", "code_part": "6303458",
        "code_plant": "A", "code_serial": "000039"}


def _r(pn, tool="M05364", colour="MIDNIGHT", hand="RH"):
    return {**CODE, "colour_name": colour, "hand": hand, "mfg": "A", "part_number": pn, "prod_date": "26241",
            "serial": "000039", "tool": tool}


LIVE_ROUNDS = [_r("PT01216409-B-002", tool="MM05364"), _r("PT01216409-B-002"), {}, _r("PT01216409-B.002"),
               _r("PT01216409-8.002")]


def test_the_failed_builds_rounds_teach_part_hand_and_colour():
    expected, notes = lf.teach_expected(LIVE_ROUNDS, lf.VARYING)
    assert expected["part_number"] == "PT01216409-B-002"
    assert expected["hand"] == "RH"
    assert expected["colour_name"] == "MIDNIGHT"
    why = {n["field"]: n["why"] for n in notes}
    assert "4 of 5" in why["part_number"] and "read nothing" in why["part_number"]
    assert not any(n["judged"] for n in notes if n["field"] in lf.VARYING)


def test_too_few_agreeing_rounds_teach_nothing():
    rounds = [_r("PT01216409-B-002"), {}, {}, _r("PT01216409-B-002"), {}]
    expected, notes = lf.teach_expected(rounds, lf.VARYING)
    assert "part_number" not in expected
    assert "2 of 5" in {n["field"]: n["why"] for n in notes}["part_number"]


def test_runtime_match_forgives_look_alikes_and_one_colour_letter_only():
    assert lf.match("part_number", "PT01216409-B.002", "PT01216409-B-002")
    assert lf.match("part_number", "PT01216409-8.002", "PT01216409-B-002")
    assert lf.match("colour_name", "MIONIGHT", "MIDNIGHT")
    assert not lf.match("part_number", "PT01216408-B-002", "PT01216409-B-002")      # one wrong digit: NG
    assert not lf.match("part_number", "PT01216409-B-003", "PT01216409-B-002")
    assert not lf.match("hand", "LH", "RH")
    assert not lf.match("colour_name", "GLACIER", "MIDNIGHT")
    assert not lf.match("colour_name", "MIDNITE", "MIDNIGHT")                        # two letters off
    assert not lf.match("colour_name", "RED", "REX")                                  # short names stay exact


def test_judge_uses_the_tolerant_match():
    rows = lf.judge({"part_number": ["PT01216409-B.002"], "hand": ["RH"], "colour_name": ["MIONIGHT"]},
                    {"part_number": "PT01216409-B-002", "hand": "RH", "colour_name": "MIDNIGHT"}, ())
    assert all(r["ok"] for r in rows)
    rows = lf.judge({"part_number": ["PT01216409-B-002"], "hand": ["LH"], "colour_name": ["GLACIER"]},
                    {"part_number": "PT01216409-B-002", "hand": "RH", "colour_name": "MIDNIGHT"}, ())
    assert [r["ok"] for r in rows] == [True, False, False]


def test_code_twin_must_agree():
    rounds = [{"part_number": "PT01216409-B-002", "code_part_number": "PT99999999-B-002"}] * 3
    expected, notes = lf.teach_expected(rounds, lf.VARYING)
    assert "part_number" not in expected
