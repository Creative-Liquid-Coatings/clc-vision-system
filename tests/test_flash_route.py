"""Lane FLASH: Studio "Teach outline from good pictures" (POST /api/studio/programs/{n}/teach-outline) and the
program builder's outline teaching over its rounds (auto_build._good_outline).

The live case: No.102 rev 1 was built with the outline check LEFT OUT ("position not unique here": the drawing compare
moved with the locator's pose). The route adds an outline check that judges flash / short shots against the good part
(it lines itself up with the part), teaches it from the revision's good results and saves the draft in place."""
from __future__ import annotations

from urllib.parse import quote

import cv2
import pytest
from fastapi.testclient import TestClient

from clcvision.engine import execute
from clcvision.inspect import auto_build as ab
from clcvision.model.results import InspectionResult, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.cad import cad_program, make_library
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.test_flash_outline import drawing_outline, make_scene

NUM = 304


@pytest.fixture(scope="module")
def lib_dir(tmp_path_factory):
    return make_library(tmp_path_factory.mktemp("flashroute"))


@pytest.fixture(scope="module")
def goods(lib_dir):
    outline = drawing_outline(lib_dir)
    return [make_scene(outline, s) for s in range(4)]


def _env(tmp_path, lib_dir, goods, silhouette):
    ctx = build_fake_context(data_dir=tmp_path)
    prog = cad_program(lib_dir, silhouette=silhouette)
    prog = prog.model_copy(update={"number": NUM, "revision": 0, "name": "RH arch panel on filter (auto)"})
    saved = ctx.programs.save_draft(prog, "builder")
    rs = []
    for i, g in enumerate(goods):
        path = tmp_path / f"ev{i}.png"
        cv2.imwrite(str(path), g)
        rs.append(InspectionResult(973 + i, 973 + i, NUM, saved.revision, 0, 0, TotalStatus.OK,
                                   [ToolResult("cad", ToolStatus.OK, {"score": 0.8})], started_at=f"2026-11-26T00:{i:02d}:00",
                                   is_test=True, source="trigger", evidence={"main": str(path)}))
    ng = tmp_path / "ng.png"
    cv2.imwrite(str(ng), goods[0])
    rs.append(InspectionResult(990, 990, NUM, saved.revision, 0, 0, TotalStatus.NG, [], started_at="2026-11-26T00:30:00",
                               is_test=True, source="trigger", evidence={"main": str(ng)}))
    ctx.station._results.extend(rs)
    return ctx, TestClient(create_app(ctx, version="test")), saved


def _as(c, role):
    c.cookies.set("clcv_user", quote(f"{role.title()}|{role}", safe=""))
    return c


def test_teach_outline_adds_the_check_saves_the_draft_in_place_and_audits(tmp_path, lib_dir, goods):
    ctx, c, saved = _env(tmp_path, lib_dir, goods, silhouette=False)
    refused = _as(c, "operator").post(f"/api/studio/programs/{NUM}/teach-outline", json={})
    assert refused.status_code in (403, 409) and "cannot do this" in refused.text            # engineer and above
    r = _as(c, "engineer").post(f"/api/studio/programs/{NUM}/teach-outline", json={"revision": saved.revision})
    assert r.status_code == 200, r.text
    d = r.json()
    out = d["outline"]
    assert out["added"] and out["tool_id"] == "outline" and sorted(out["results"]) == [973, 974, 975, 976]  # OK only
    new = ctx.programs.get(NUM, saved.revision)                               # the draft, replaced in place
    assert new.state == "draft" and len([p for p in ctx.programs.list() if p.number == NUM]) >= 1
    t = new.tool("outline")
    assert t.type == "inspect.silhouette" and t.fixture == "cad" and t.params["cad_tool"] == "cad"
    assert {"flash_mm2", "short_mm2", "missing_pct", "extra_pct", "out_of_view_pct"} <= set(t.limits)
    assert t.limits["missing_pct"].hi >= 10.0                                 # drawing compare: big errors only
    assert new.resources["good_outline"]["outline"]
    assert new.content_sha256() != saved.content_sha256()
    ev = [e for e in ctx.audit.recent(50) if e["event"] == "program.outline_taught"]
    assert len(ev) == 1 and ev[0]["details"]["tool_added"] and ev[0]["details"]["results"] == out["results"]
    res = {x.tool_id: x for x in execute(new, {"main": goods[0]}).tools}["outline"]
    assert res.status == ToolStatus.OK, res.message
    assert "flash_mm2" in res.values


def test_teach_outline_on_an_existing_check_keeps_its_drawing_limits(tmp_path, lib_dir, goods):
    ctx, c, saved = _env(tmp_path, lib_dir, goods, silhouette=True)
    before = saved.tool("sil").limits
    r = _as(c, "engineer").post(f"/api/studio/programs/{NUM}/teach-outline", json={"result_ids": [973, 974, 975]})
    assert r.status_code == 200, r.text
    new = ctx.programs.get(NUM, saved.revision)
    lim = new.tool("sil").limits
    assert not r.json()["outline"]["added"] and set(lim) == set(before) | {"flash_mm2", "short_mm2"}
    assert all(lim[k] == v for k, v in before.items())
    bad = _as(c, "engineer").post(f"/api/studio/programs/{NUM}/teach-outline", json={"result_ids": [990]})
    assert bad.status_code >= 400 and "not OK" in bad.text


def test_builder_keeps_the_outline_check_with_a_good_outline_when_the_position_is_not_unique(lib_dir, goods):
    prog = cad_program(lib_dir)
    sets = [{"main": g} for g in goods]
    runs = [execute(prog, s) for s in sets]
    notes: list[str] = []
    good = ab._good_outline(prog, sets, runs, {"locator", "sil"}, notes)
    assert good["taught"] == ["sil"] and good["kept"] == ["sil"]
    lim = prog.tool("sil").limits
    assert lim["flash_mm2"].hi > 0 and lim["short_mm2"].hi > 0 and lim["missing_pct"].hi >= 10.0
    assert prog.resources["good_outline"]["sil"] and any("own outline" in n for n in notes)
    assert all(x.status == ToolStatus.OK for x in execute(prog, sets[1]).tools), execute(prog, sets[1]).tools
