"""Lane LABEL: label fields - compare rule, parsing, voting, teaching (pure, no OCR)."""
from clcvision.tools import labelfields as lf
from clcvision.tools.color import colour_family, families_agree, name_family

# the live label of the RH arch panel (read at 8.1x, 2026-11-26/28)
LINES = ["RH MIDNIGHT", "Prod Date: 26241", "MFG indicator A", "Tool # M05364", "Serial # 000039",
         "item # PT01216409-B-002 056521577"]


def test_parse_the_live_label_lines():
    f = lf.parse_lines(LINES)
    assert f == {"hand": "RH", "colour_name": "MIDNIGHT", "prod_date": "26241", "mfg": "A", "tool": "M05364",
                 "serial": "000039", "part_number": "PT01216409-B-002"}


def test_parse_ocr_noise_and_look_alikes():
    f = lf.parse_lines(["RH MIDNIGHT Ties", "Prod Date: 262471 fs -", "Foolw Mm05364 =|", "Seriai # 000039",
                        "item # PTO1216409-8.002 ���971977"])
    assert f["colour_name"] == "MIDNIGHT"                     # junk word after the colour is not part of it
    assert f["part_number"] == "PTO1216409-8.002"
    assert lf.same(f["part_number"], "PT01216409-B-002")       # O/0, B/8 and the separator are forgiven


def test_parse_sparse_and_other_layouts():
    assert lf.parse_lines(["LH GLACIER WHITE"]) == {"hand": "LH", "colour_name": "GLACIER WHITE"}
    assert lf.parse_lines(["Part No: AB1234567-C", "Lot: 7Q2"])["part_number"] == "AB1234567-C"
    assert lf.parse_lines(["Lot: 7Q2"])["lot"] == "7Q2"
    assert lf.parse_lines(["PT01216409-B-002"])["part_number"] == "PT01216409-B-002"   # bare part-number token
    assert lf.parse_lines(["RIGHT HAND"])["hand"] == "RH"
    assert lf.parse_lines(["", "   "]) == {}


def test_compare_rule_forgives_only_the_look_alikes():
    for a, b in (("PT01216409-B-002", "PTO1216409_8.002"), ("000039", "OOOO39"), ("I1", "1I"), ("S5", "55"),
                 ("PT01216409-B-002", "pt01216409 b 002")):
        assert lf.same(a, b), (a, b)
    for a, b in (("PT01216409-B-002", "PT01216408-B-002"), ("RH", "LH"), ("MIDNIGHT", "MIDNIGHTS"), ("", "")):
        assert not lf.same(a, b), (a, b)


def test_vote_orders_by_frequency_and_dedups_by_compare_form():
    v = lf.vote([{"serial": "000039"}, {"serial": "000038"}, {"serial": "OOOO39"}, {}])
    assert v["serial"][0] in ("000039", "OOOO39") and len(v["serial"]) == 2


def test_judge_any_view_matches_and_not_judged_fields():
    vals = {"part_number": ["PT01216408-6-007", "PT01216409-8-002"], "hand": ["RH"], "serial": ["000039"]}
    rows = {r["field"]: r for r in lf.judge(vals, {"part_number": "PT01216409-B-002", "hand": "LH",
                                                   "serial": "123456", "colour_name": "MIDNIGHT"}, lf.VARYING)}
    assert rows["part_number"]["ok"] is True and rows["part_number"]["read"] == "PT01216409-8-002"
    assert rows["hand"]["ok"] is False and rows["hand"]["read"] == "RH"
    assert rows["serial"]["judged"] is False and rows["serial"]["ok"] is None      # serial never judged
    assert rows["colour_name"]["ok"] is False and rows["colour_name"]["read"] is None


def test_teach_expected_from_varied_reads():
    rounds = [dict(lf.parse_lines(LINES)), dict(lf.parse_lines(LINES)), dict(lf.parse_lines(LINES))]
    rounds[1]["serial"], rounds[2]["serial"] = "000040", "000041"                 # serial changes: never judged
    rounds[1]["tool"] = "MO5364"                                                  # O/0 look-alike: still the same
    rounds[2].pop("mfg")                                    # not read once: 2 of 3 agree, but one character: recorded
    rounds[2]["prod_date"] = "26242"
    exp, notes = lf.teach_expected(rounds)
    assert exp["part_number"] == "PT01216409-B-002" and exp["hand"] == "RH" and exp["colour_name"] == "MIDNIGHT"
    assert lf.same(exp["tool"], "M05364")
    why = {n["field"]: n for n in notes}
    assert "serial" not in exp and "prod_date" not in exp and "mfg" not in exp
    assert "part to part" in why["serial"]["why"] and "one character" in why["mfg"]["why"]


def test_teach_rejects_disagreeing_and_one_letter_fields():
    exp, notes = lf.teach_expected([{"part_number": "AB1234567", "mfg": "A"}, {"part_number": "AB1234568",
                                                                             "mfg": "A"}])
    assert exp == {}
    why = {n["field"]: n["why"] for n in notes}
    assert "1 of 2" in why["part_number"] and "one character" in why["mfg"]


def test_expected_list_round_trip():
    exp = {"tool": "M05364", "hand": "RH", "part_number": "PT01216409-B-002", "colour_name": "MIDNIGHT"}
    items = lf.expected_list(exp)
    assert items[:3] == ["part_number=PT01216409-B-002", "hand=RH", "colour_name=MIDNIGHT"]
    assert lf.parse_expected(items + ["junk", "x="]) == exp


def test_code_fields_of_the_live_data_matrix():
    f = lf.code_fields("26241A63034581AW000039")
    assert f["code"] == "26241A63034581AW000039"
    assert f.get("code_date") == "26241" and f.get("code_serial") == "000039"
    assert f.get("code_paint") == "1AW" and f.get("code_part") == "6303458"
    assert lf.code_fields(None) == {} and lf.code_fields("hello") == {"code": "hello"}


def test_colour_family_on_the_station_light():
    assert colour_family(20.5, 14.6, 3.6) == "black"           # the black part under the warm light (paint tool)
    assert colour_family(29.8, 26.0, 12.0) == "black"          # same part, overview box with the cabinet in it
    assert colour_family(90.6, 9.0, 3.0) == "white"            # label paper
    assert colour_family(55.0, 2.0, 3.0) == "grey"
    assert colour_family(45.0, 55.0, 30.0) == "red"
    assert colour_family(40.0, -5.0, -40.0) == "blue"
    assert "brown" != colour_family(20.4, 15.0, 4.0)


def test_colour_names_and_families():
    assert name_family("MIDNIGHT") == "black" and name_family("glacier white") == "white"
    assert name_family("ZORP") is None and name_family("ZORP", {"zorp": "Red"}) == "red"
    assert families_agree("black", "black") and families_agree("black", "grey")
    assert not families_agree("black", "white") and not families_agree("red", "blue")
