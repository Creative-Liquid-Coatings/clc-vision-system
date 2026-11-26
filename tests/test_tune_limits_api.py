"""Lane TUNE: "Set limits from good results" for any program (routes/studio_limits.py).

The live case: No.102's "Mounting hole 1 open" was taught as area_pct >= 26.91 from one picture; on the same good part
it read 11.7-58 % and 5 of 18 sharp runs were NG; two out-of-focus close-ups read every hole at 0 %. The page offers
the last N Test results of the revision, leaves the out-of-focus ones unticked, proposes limits with the builder's
rules, previews which stored results change verdict and saves a NEW DRAFT revision (audited, never approved)."""
from __future__ import annotations

from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.model.program import Limits, ROISpec, ToolSpec
from clcvision.model.results import InspectionResult, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.test_tune_rules import HOLE1

NUM = 302


def _program(ctx):
    base = ctx.programs.get(117, 12)
    tools = [t for t in base.tools if t.id == "locator"]
    tools.append(ToolSpec(id="hole", type="presence.area", name="Mounting hole 1 open", fixture="locator",
                          roi=ROISpec(shape="circle", cx=0, cy=0, r=5), params={"threshold": 90},
                          limits={"area_pct": Limits(lo=26.91, unit="%")}))
    prog = base.model_copy(update={"number": NUM, "revision": 0, "name": "RH arch panel (auto)", "tools": tools,
                                   "expressions": []}, deep=True)
    return ctx.programs.save_draft(prog, "builder")


def _res(rid, hole, test=True, total=None, revision=1):
    hs = ToolStatus.OK if hole >= 26.91 else ToolStatus.NG
    tools = [ToolResult("locator", ToolStatus.OK, {"score": 0.8}), ToolResult("hole", hs, {"area_pct": hole})]
    tot = total or (TotalStatus.OK if hs == ToolStatus.OK else TotalStatus.NG)
    return InspectionResult(rid, rid, NUM, revision, 0, 0, tot, tools, first_fail=None if hs == ToolStatus.OK else
                            "hole", started_at=f"2026-11-25T18:{rid % 60:02d}:00", is_test=test, source="trigger")


@pytest.fixture()
def env(tmp_path):
    ctx = build_fake_context(data_dir=tmp_path)
    _program(ctx)
    vals = HOLE1[:11] + [0.0] + HOLE1[11:13] + [0.0] + HOLE1[13:]          # the live order: #852 / #855 out of focus
    rs = [_res(841 + i, v) for i, v in enumerate(vals)]
    rs.append(_res(900, 5.5, test=False))                                    # production: not offered by default
    rs.append(_res(901, 30.0, revision=2))                                   # another revision: never mixed in
    ctx.station._results.extend(rs)
    c = TestClient(create_app(ctx, version="test"))
    return ctx, c


def _as(c, role):
    c.cookies.set("clcv_user", quote(f"{role.title()}|{role}", safe=""))
    return c


def test_candidates_are_the_last_test_results_and_out_of_focus_start_unticked(env):
    ctx, c = env
    r = _as(c, "engineer").get(f"/api/limits/{NUM}/1/results?limit=20")
    assert r.status_code == 200, r.text
    d = r.json()
    ids = [x["id"] for x in d["items"]]
    assert ids == list(range(860, 840, -1))                                 # newest first, Test mode, rev 1 only
    off = {x["id"]: x for x in d["items"] if not x["good"]}
    assert set(off) == {852, 855} and "open area 0.00" in off[852]["suspect"][0]
    ng = [x for x in d["items"] if x["total"] == "NG" and x["good"]]
    assert len(ng) == 5 and all(x["not_ok"][0]["measured"]["value"] == "area_pct" for x in ng)
    allr = c.get(f"/api/limits/{NUM}/1/results?limit=50&flag=all").json()
    assert 900 in [x["id"] for x in allr["items"]] and 901 not in [x["id"] for x in allr["items"]]


def test_propose_previews_limits_and_verdicts(env):
    ctx, c = env
    good = [i for i in range(841, 861) if i not in (852, 855)]
    r = _as(c, "engineer").post("/api/limits/propose", json={"number": NUM, "revision": 1, "result_ids": good})
    assert r.status_code == 200, r.text
    d = r.json()
    hole = next(x for x in d["checks"] if x["key"] == "hole/area_pct")
    assert (hole["old_lo"], hole["lo"], hole["n"]) == (26.91, 5.0, 18)
    assert hole["unstable"] and hole["reasons"] and hole["suggestion"]
    assert hole["min"] == pytest.approx(11.67) and hole["max"] == pytest.approx(58.45)
    flips = {f["id"]: f for f in d["flips"]}
    assert {i for i, f in flips.items() if f["new"] == "OK" and f["marked_good"]} ==         {i for i, v in zip(good, HOLE1) if v < 26.91}
    assert flips[900]["new"] == "OK" and not flips[900]["marked_good"]      # a production result (5.5 %) flips too
    assert 852 not in flips and 855 not in flips                            # area 0: still NG with the new limit
    assert 901 not in flips and d["good_still_not_ok"] == []                # another revision is never looked at
    assert d["preview_of"] == 21 and "hole" in d["unstable"]


def test_save_makes_a_new_draft_revision_and_audits_it(env):
    ctx, c = env
    good = [i for i in range(841, 861) if i not in (852, 855)]
    r = _as(c, "engineer").post("/api/limits/save", json={"number": NUM, "revision": 1, "result_ids": good,
                                                         "note": "after 20 test runs"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["number"], d["revision"], d["state"], d["based_on"]) == (NUM, 2, "draft", 1)
    new, old = ctx.programs.get(NUM, 2), ctx.programs.get(NUM, 1)
    assert new.state == "draft" and new.tool("hole").limits["area_pct"].lo == 5.0
    assert old.tool("hole").limits["area_pct"].lo == 26.91                  # the revision it came from is untouched
    assert "Limits from 18 good results (#841-#860)" in new.revision_note and "after 20 test runs" in new.revision_note
    ev = [e for e in ctx.audit.recent(50) if e["event"] == "program.limits_from_results"]
    assert len(ev) == 1 and ev[0]["user"] == "Engineer"
    det = ev[0]["details"]
    assert det["results"] == good and det["revision"] == 2 and det["based_on"] == 1
    assert any(ch["key"] == "hole/area_pct" and ch["new"]["lo"] == 5.0 for ch in det["changes"])
    # saving again while rev 2 is a draft makes rev 3 - it never replaces a draft or approves anything
    r = c.post("/api/limits/save", json={"number": NUM, "revision": 1, "result_ids": good})
    assert r.status_code == 200 and r.json()["revision"] == 3
    assert ctx.programs.get(NUM, 2).tool("hole").limits["area_pct"].lo == 5.0
    assert all(getattr(ctx.programs.get(NUM, k), "approved_by", None) in (None, "") for k in (1, 2, 3))


def test_accept_picks_values_and_nothing_to_change_is_refused(env):
    ctx, c = env
    good = [i for i in range(841, 861) if i not in (852, 855)]
    _as(c, "engineer")
    r = c.post("/api/limits/save", json={"number": NUM, "revision": 1, "result_ids": good, "accept": []})
    assert r.status_code in (400, 409) and "No limit would change" in r.text
    r = c.post("/api/limits/save", json={"number": NUM, "revision": 1, "result_ids": good, "accept": ["hole/area_pct"]})
    assert r.status_code == 200, r.text
    new = ctx.programs.get(NUM, r.json()["revision"])
    assert [ch["key"] for ch in r.json()["changes"]] == ["hole/area_pct"]
    assert new.tool("locator").limits == ctx.programs.get(NUM, 1).tool("locator").limits


@pytest.mark.parametrize("role,code", [("operator", 409), ("technician", 409), ("engineer", 200), ("quality", 200),
                                       ("admin", 200)])
def test_engineer_and_above_only(env, role, code):
    ctx, c = env
    _as(c, role)
    r = c.get(f"/api/limits/{NUM}/1/results")
    assert r.status_code == code and (code == 200 or r.json()["error"] == "forbidden")
    assert c.post("/api/limits/propose", json={"number": NUM, "revision": 1, "result_ids": [841]}).status_code == code
    before = len(ctx.programs.list())
    r = c.post("/api/limits/save", json={"number": NUM, "revision": 1, "result_ids": list(range(841, 852))})
    assert r.status_code == code
    if code != 200:
        assert len(ctx.programs.list()) == before
        assert not [e for e in ctx.audit.recent(50) if e["event"] == "program.limits_from_results"]


def test_results_of_another_program_or_revision_are_refused(env):
    ctx, c = env
    _as(c, "engineer")
    r = c.post("/api/limits/propose", json={"number": NUM, "revision": 1, "result_ids": [841, 901]})
    assert r.status_code in (400, 409) and "not of No.302 rev 1" in r.text
    r = c.post("/api/limits/propose", json={"number": NUM, "revision": 1, "result_ids": [999999]})
    assert r.status_code == 404
    r = c.post("/api/limits/propose", json={"number": 777, "revision": 1, "result_ids": [841]})
    assert r.status_code == 404


def test_the_page_and_its_entry_points(env):
    ctx, c = env
    r = _as(c, "engineer").get(f"/programs/{NUM}/limits?rev=1")
    assert r.status_code == 200 and "/static/js/limits.js" in r.text and "Set limits from good results" in r.text
    assert _as(c, "operator").get(f"/programs/{NUM}/limits").status_code == 200     # the page itself shows the lock
    from pathlib import Path
    web = Path(__file__).resolve().parents[1] / "clcvision" / "web"
    assert "btn-limits" in (web / "templates" / "studio.html").read_text(encoding="utf-8")
    run = (web / "static" / "js" / "page-run.js").read_text(encoding="utf-8")
    assert "limitsButton(s)" in run and '"/limits?rev="' in run
    js = (web / "static" / "js" / "limits.js").read_text(encoding="utf-8")
    assert "/api/limits/propose" in js and "/api/limits/save" in js and 'can("engineer")' in js


def test_real_program_service_makes_a_new_revision_after_a_draft(tmp_path):
    from clcvision.runtime.audit import AuditServiceImpl
    from clcvision.runtime.programs import ProgramServiceImpl
    from clcvision.store.db import Store
    from tests.test_runtime_fakes import FakeEngine, FakeLibrary, make_program
    store = Store(tmp_path / "p.db")
    try:
        svc = ProgramServiceImpl(store, AuditServiceImpl(store), FakeLibrary({}), FakeEngine())
        p1 = svc.save_draft(make_program(), "alice")
        assert (p1.revision, p1.state) == (1, "draft")
        with pytest.raises(Exception):                                     # without the flag: one open draft
            svc.save_draft(p1.model_copy(update={"revision": 2}), "bob")
        p2 = svc.save_draft(p1.model_copy(update={"name": "tuned"}), "bob", new_revision=True)
        assert (p2.revision, p2.state, p2.author, p2.name) == (2, "draft", "bob", "tuned")
        assert svc.get(p1.number, 1).name == p1.name                         # rev 1 untouched
        assert store.program_meta(p1.number, 2)["editors"] == ["bob"]
    finally:
        store.close()
