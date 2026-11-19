"""PLC tag names and the per-program check map: what a controls engineer imports into the PLC project."""
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.plc.export import check_map, check_map_csv, valid_tag_name
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.test_runtime_fakes import make_program


def test_tag_name_rules():
    assert valid_tag_name("VIS1_In") and valid_tag_name("Stn20_Vision_In") and valid_tag_name("_x")
    for bad in ("", "1abc", "a__b", "ab_", "a-b", "a b", "x" * 41):
        assert not valid_tag_name(bad), bad


def test_check_map_follows_program_order():
    prog = make_program(7)
    rows = check_map(prog, "Stn20_In")
    assert [r["tool_id"] for r in rows] == [t.id for t in prog.tools]
    assert rows[1]["fail_mask_bit"] == 1 and rows[1]["check_status_tag"] == "Stn20_In.Res.CheckStatus[1]"
    assert rows[1]["first_fail_check"] == 2
    text = check_map_csv(prog, "Stn20_In")
    assert text.splitlines()[0].startswith("Program,Revision,Signature,Check,FailMaskBit")
    assert "Stn20_In.Res.CheckStatus[0]" in text


@pytest.fixture()
def client():
    c = TestClient(create_app(build_fake_context(), version="test"))
    c.cookies.set("clcv_user", quote("Tess|technician"))
    return c


def test_tags_csv_uses_the_project_tag_names(client):
    r = client.get("/api/plc/export/tags.csv", params={"module": "Stn20", "in_tag": "Stn20_VisIn", "out_tag": "Stn20_VisOut"})
    assert r.status_code == 200
    assert "Stn20:I.Data[" in r.text and "Stn20_VisIn.Res.FailMask" in r.text and "Stn20_VisOut." in r.text
    plain = client.get("/api/plc/export/tags.csv")
    assert plain.status_code == 200 and "VIS1_In." in plain.text


def test_bad_tag_name_is_refused_with_an_action(client):
    r = client.get("/api/plc/export/tags.csv", params={"in_tag": "bad name"})
    assert r.status_code in (400, 409, 422)
    assert "tag name" in r.text


def test_check_map_endpoints(client):
    progs = client.get("/api/programs").json()["items"]
    n = progs[0]["number"]
    r = client.get(f"/api/plc/checks/{n}")
    assert r.status_code == 200 and r.json()["number"] == n and r.json()["items"]
    assert r.json()["items"][0]["check"] == 1 and r.json()["items"][0]["fail_mask_bit"] == 0
    c = client.get(f"/api/plc/checks/{n}.csv")
    assert c.status_code == 200 and c.text.startswith("Program,Revision") and "attachment" in c.headers["content-disposition"]
