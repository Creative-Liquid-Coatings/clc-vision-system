"""Keyence pass (2026-11-25, lane RUN): the Run screen as a controller's operation screen.

Pins the statistics API behind the Statistics / Trend / Histogram tabs (GET /api/stats/tools: read-only, one SQL query on
the station store, the same answer as the generic path) and the front-end contracts: tabs, status line, tool numbers
on the image, Hold NG, NG-only image history, keyboard. The browser walk is in the lane folder (cdp_check.mjs).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.store.db import Store
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context, scenario
from clcvision.web.routes._trend import judged_keys, tool_no, tool_stats

WEB = Path(__file__).resolve().parents[1] / "clcvision" / "web"
STATIC = WEB / "static"
NODE = shutil.which("node")


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    return text[text.index(start):text.index(end, text.index(start))]


@pytest.fixture()
def ctx(tmp_path: Path):
    return build_fake_context(data_dir=tmp_path)


def client_for(ctx, role: str = "operator") -> TestClient:
    c = TestClient(create_app(ctx, version="test"))
    c.cookies.set("clcv_user", quote("kr|" + role, safe=""))
    return c


def add_results(ctx, n: int) -> None:
    prog = ctx.programs.get(117, 12)
    now = dt.datetime.now().astimezone()
    for i in range(n):
        ctx.station.make(prog, 5000 + i, now + dt.timedelta(seconds=i), defect=scenario(5000 + i))


# ------------------------------------------------------------------------------------------------ API
def test_stats_api_follows_the_program_order_and_counts_the_window(ctx) -> None:
    add_results(ctx, 40)
    c = client_for(ctx, "operator")                                  # read-only: an operator may look
    r = c.get("/api/stats/tools", params={"program": 117, "revision": 12, "limit": 50})
    assert r.status_code == 200
    s = r.json()
    prog = ctx.programs.get(117, 12)
    assert [t["tool_id"] for t in s["tools"]] == [t.id for t in prog.tools]
    assert [t["no"] for t in s["tools"]] == [tool_no(i) for i in range(len(prog.tools))] and s["tools"][0]["no"] == "T001"
    assert s["count"] == 50 and s["limit"] == 50 and len(s["results"]) == 50
    assert s["ok"] + s["ng"] + s["not_evaluated"] <= s["count"]
    assert s["ng_rate_pct"] == pytest.approx(100.0 * (s["ng"] + s["not_evaluated"]) / s["count"])
    ids = [x[0] for x in s["results"]]
    assert ids == sorted(ids) and s["window"]["first_id"] == ids[0] and s["window"]["last_id"] == ids[-1]
    cyc = s["cycle"]
    assert cyc["max"] >= cyc["avg"] > 0 and cyc["last"] is not None
    edge = next(t for t in s["tools"] if t["tool_id"] == "edge")
    assert edge["key"] == "position_mm" and (edge["lo"], edge["hi"]) == (59.5, 60.5) and edge["unit"] == "mm"
    assert all(p[0] in set(ids) for p in edge["points"])


def test_stats_are_computed_from_the_judged_values_only(ctx) -> None:
    add_results(ctx, 60)
    prog = ctx.programs.get(117, 12)
    s = tool_stats(ctx, prog, 12, 1000)
    results = [r for r in ctx.station._results if r.program_revision == 12 and r.challenge_part is None]
    for t in s["tools"]:
        if not t["key"]:
            assert t["n"] == 0 and all(p[1] is None for p in t["points"])       # a tool without limits has no series
            continue
        vals = []
        for r in results:
            tr = next((x for x in r.tools if x.tool_id == t["tool_id"]), None)
            if tr is not None and tr.status.name in ("OK", "NG", "REPORT_ONLY") and isinstance(tr.values.get(t["key"]), (int, float)):
                vals.append(float(tr.values[t["key"]]))
        assert t["n"] == len(vals), t["tool_id"]
        if len(vals) > 1:
            mean = sum(vals) / len(vals)
            assert t["mean"] == pytest.approx(mean)
            assert t["sigma"] == pytest.approx(math.sqrt(sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)))
            assert (t["min"], t["max"]) == (min(vals), max(vals))
        assert t["ng"] == sum(1 for r in results for x in r.tools if x.tool_id == t["tool_id"] and x.status.name == "NG")
        for p in t["points"]:                                            # numbers only, never a bool or text
            assert p[1] is None or (isinstance(p[1], (int, float)) and not isinstance(p[1], bool))


def test_stats_api_limits_and_defaults(ctx) -> None:
    c = client_for(ctx)
    assert c.get("/api/stats/tools", params={"limit": 1001}).status_code == 422          # N is at most 1000
    assert c.get("/api/stats/tools", params={"limit": 0}).status_code == 422
    assert c.get("/api/stats/tools", params={"program": 998, "revision": 1}).status_code == 404
    d = c.get("/api/stats/tools").json()                                                 # the station's program
    st = c.get("/api/station/status").json()
    assert (d["program"], d["revision"]) == (st["active_program"]["number"], st["active_program"]["revision"])
    assert c.post("/api/stats/tools").status_code == 405                                 # read-only


def test_sql_path_is_one_query_and_matches_the_generic_path(ctx, tmp_path: Path) -> None:
    add_results(ctx, 120)
    prog = ctx.programs.get(117, 12)
    generic = tool_stats(ctx, prog, 12, 100)
    store = Store(tmp_path / "kr.db")
    for r in ctx.station._results:
        store.add_result(r)
    calls = []
    real = store._query
    store._query = lambda sql, params=(): calls.append(sql) or real(sql, params)
    ctx.station._store = store
    sql = tool_stats(ctx, prog, 12, 100)
    assert sql["source"] == "sql" and generic["source"] == "generic"
    assert len(calls) == 1 and "json_each" in calls[0] and "LIMIT ?" in calls[0]
    a = json.loads(json.dumps({k: v for k, v in generic.items() if k != "source"}))
    b = json.loads(json.dumps({k: v for k, v in sql.items() if k != "source"}))
    assert a == b


def test_judged_value_is_the_first_limit(ctx) -> None:
    keys = judged_keys(ctx.programs.get(117, 12))
    assert keys["edge"] == "position_mm" and keys["clip1"] == "area_px" and keys["label"] is None


# ------------------------------------------------------------------------------------------------ front end
def test_run_page_has_status_line_tabs_hold_and_history_filter(ctx) -> None:
    html = (WEB / "templates" / "run.html").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/static/css/run.css">' in html
    view = between(html, 'class="run-view"', "</section>")
    assert view.index('id="rv-status"') < view.index('id="rv-bar"') < view.index('id="rv-stage"') < view.index('id="filmstrip"')
    assert 'id="rs-judge"' in view and 'id="rv-hold"' in view and 'id="fs-tools"' in view
    side = html[html.index('class="run-side"'):]
    tabs = re.findall(r'role="tab" id="tab-(\w+)"', side)
    assert tabs == ["result", "stats", "trend", "hist"]
    assert side.index('id="run-judge"') < side.index('id="run-tabs"')
    for panel in ('id="run-checks"', 'id="run-stats"', 'id="run-trend"', 'id="run-hist"', 'id="run-counters"'):
        assert panel in side
    page = client_for(ctx, "engineer").get("/run")
    assert page.status_code == 200 and 'id="tab-trend"' in page.text and "/static/css/run.css" in page.text
    assert client_for(ctx).get("/static/css/run.css").status_code == 200


def test_tool_numbers_on_the_image_and_in_the_result_list() -> None:
    ov = src("js/overlay.js")
    assert 'export const toolNo = (index) => "T" + String(index + 1).padStart(3, "0");' in ov
    assert "if (opts.numbers) drawNumber(g, t, index, scale, placed, width, height);" in ov
    assert "drawOverlays(svg, tools, role, nat.w, nat.h, { numbers });" in ov
    run = src("js/page-run.js")
    assert "numbers: true," in run
    assert "toolNos = new Map((r.tools || []).map((t, i) => [t.tool_id, toolNo(i)]));" in run      # program order, disabled included
    row = between(run, "function checkRow(t)", "\nfunction ")
    assert 'class: "ck-no tnum"' in row and row.count('class: "ck-lim tnum"') == 2
    css = src("css/run.css")
    for cls in ("ok", "ng", "ne", "ro"):
        assert ".zv svg.ovl text.tno." + cls in css


def test_hold_ng_freezes_until_release_and_counts_keep_moving() -> None:
    run = src("js/page-run.js")
    hold = between(run, "function checkHold()", "\nfunction ")
    assert "if (!holdOn || !isReject(r.total_name)) return;" in hold
    assert 'view = "hist"; hist = r; holding = true;' in hold
    assert "seenId === null" in hold                                     # never freezes on the result already there
    assert 'stored("clcv_run_hold") === "1"' in run and 'store("clcv_run_hold", on ? "1" : null)' in run
    assert "NG HOLD" in between(run, "function updateHold()", "\nfunction ")
    trig = between(run, "async function doTrigger(b)", "\n}\n")
    assert 'if (view !== "last" && !holding)' in trig and "checkHold();" in trig
    back = between(run, "function backToLive()", "\n}\n")
    assert "holding = false;" in back
    keys = between(run, 'document.addEventListener("keydown", (e) => {\n  if (e.defaultPrevented', "\n});")
    assert 'if (e.key === " " && holding) { e.preventDefault(); release(); return; }' in keys
    assert 'stepHistory(e.key === "ArrowLeft" ? -1 : 1);' in keys
    assert 'closest("input, select, textarea, dialog, [contenteditable]")' in keys
    assert "if (e.key !== \"F5\") return;" in run                        # F5 trigger stays


def test_ng_only_history_filter() -> None:
    run = src("js/page-run.js")
    fl = between(run, "function filmList(recent)", "\n}\n")
    assert 'if (filmFilter !== "ng") return all;' in fl and "isReject(r.total_name)" in fl
    assert '"/api/results?total=NOT_OK&limit=16"' in run   # NG only = every result that is not OK (lead, 2026-11-25)
    film = between(run, "function updateFilm(recent)", "\nfunction ")
    assert "const list = filmList(recent);" in film and "filmFilter" in film


def test_statistics_are_fetched_once_per_result_and_only_when_shown() -> None:
    run = src("js/page-run.js")
    load = between(run, "async function loadStats(force)", "\nfunction ")
    assert 'if (tab === "result" || !data) return;' in load
    assert '"/api/stats/tools?program="' in load
    assert "if (!force && key === statsKey) return;" in load and "statsAgain = true" in load
    assert '(data.result ? data.result.id : 0)' in load
    chart = between(run, "function updateChart(kind)", "\nfunction ")
    assert "if (!changed(kind, [statsVer," in chart                       # redraw only on a new answer / subject / width
    assert "[50, 200, 1000]" in run
    assert "showHistory(pts[at(e)][0])" in run                            # a trend point opens that result
    assert "<script" not in between(run, "function trendChart(", "function chartFacts(")   # no chart library


def test_run_css_uses_theme_colours_only() -> None:
    css = src("css/run.css")
    body = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", body)


def test_changed_modules_keep_the_house_rules() -> None:
    for rel in ("js/page-run.js", "js/overlay.js"):
        text = src(rel)
        assert "`" not in text, rel                                       # no template literals
        assert "console.log" not in text, rel


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_tool_no_and_the_modules_parse(tmp_path: Path) -> None:
    for rel in ("js/page-run.js", "js/overlay.js"):
        copy = tmp_path / (Path(rel).stem + ".mjs")
        copy.write_text(src(rel), encoding="utf-8")
        done = subprocess.run([NODE, "--check", str(copy)], check=False, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
    ov = src("js/overlay.js")
    start = ov.index("export const toolNo")
    code = ov[start:ov.index("\n", start)].replace("export ", "") + "\nconsole.log(JSON.stringify([toolNo(0), toolNo(11), toolNo(999)]));\n"
    script = tmp_path / "tno.mjs"
    script.write_text(code, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], check=False, capture_output=True, text=True, timeout=60)
    assert json.loads(done.stdout) == ["T001", "T012", "T1000"]
