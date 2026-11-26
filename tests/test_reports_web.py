"""Reports web API, page, roles, exports (CSV / printable HTML / PDF) and the automatic shift report writer."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import threading
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.model.status import TotalStatus
from clcvision.reports import ReportService, export, get_reports
from clcvision.reports.shifts import ShiftConfig
from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.routes._common import refusal_status
from clcvision.web.fakes import build_fake_context
from tests.test_reports_core import ind_config, local, make_ctx, result, seed

STATIC = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static"


@pytest.fixture()
def ctx():
    return build_fake_context()


@pytest.fixture()
def client(ctx) -> TestClient:
    return as_user(TestClient(create_app(ctx, version="test")), "t.tech", "technician")


def as_user(client: TestClient, name: str, role: str) -> TestClient:
    client.cookies.set("clcv_user", quote(f"{name}|{role}", safe=""))
    return client


def refused(r, code: str) -> dict:
    # TIDYA: 403 role / 422 input / 404 missing / 409 state (routes/_common.refusal_status)
    assert r.status_code == refusal_status(ServiceError(code, "")), r.text
    body = r.json()
    assert body["error"] == code and body["message"] and "action" in body
    return body


# ===================================================================================== roles and page
def test_operator_is_refused_and_sees_the_lock_screen(client):
    as_user(client, "o.op", "operator")
    for path in ("/api/reports/config", "/api/reports/summary", "/api/reports/saved", "/api/reports/results.csv",
                 "/api/reports/summary.csv", "/api/reports/report.html", "/api/reports/report.pdf"):
        refused(client.get(path), "forbidden")
    page = client.get("/reports")
    assert page.status_code == 200 and "page-reports.js" in page.text


def test_technician_reads_engineer_edits_shifts_and_it_is_audited(client, ctx):
    r = client.get("/api/reports/config")
    assert r.status_code == 200
    d = r.json()
    assert [s["id"] for s in d["shifts"]] == ["1st", "2nd", "3rd"] and d["shifts"][2]["overnight"] is True
    assert d["can_edit"] is False and {p["key"] for p in d["periods"]} >= {"this_shift", "last_shift", "today", "custom"}
    body = {"shifts": [{"id": "A", "name": "Day", "start": "06:00", "end": "18:00"},
                       {"id": "B", "name": "Night", "start": "18:00", "end": "06:00"}], "keep_days": 120}
    refused(client.post("/api/reports/config", json=body), "forbidden")
    as_user(client, "e.eng", "engineer")
    r = client.post("/api/reports/config", json=body)
    assert r.status_code == 200 and [s["name"] for s in r.json()["shifts"]] == ["Day", "Night"]
    assert client.get("/api/reports/config").json()["config"]["keep_days"] == 120
    entry = next(e for e in ctx.audit.recent(20) if e["event"] == "reports.settings")
    assert entry["user"] == "e.eng" and entry["details"]["to"]["shifts"][1]["name"] == "Night"
    bad = refused(client.post("/api/reports/config", json={"shifts": [{"name": "A", "start": "06:00", "end": "14:00"},
                                                                       {"name": "B", "start": "12:00", "end": "20:00"}]}),
                  "reports_bad_input")
    assert "overlap" in bad["message"]


def test_page_menu_and_assets(client):
    page = client.get("/reports")
    assert page.status_code == 200
    assert 'href="/reports"' in page.text and "/static/css/reports.css" in page.text
    js = (STATIC / "js" / "page-reports.js").read_text(encoding="utf-8")
    for api in ("/api/reports/summary", "/api/reports/value", "/api/reports/results.csv", "/api/reports/report.pdf",
                "/api/reports/saved", "/api/reports/config"):
        assert api in js
    css = (STATIC / "css" / "reports.css").read_text(encoding="utf-8")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", css), "colours only through the theme variables"
    assert "@media print" in css


# ===================================================================================== summary + value detail (fake station)
def test_summary_on_the_demo_station(client):
    r = client.get("/api/reports/summary", params={"period": "last_7_days"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["source"] == "generic" and d["kpi"]["parts"] == d["kpi"]["ok"] + d["kpi"]["ng"] > 0
    assert d["pareto"][0]["cause"] == "T002 Clip 1 seated: Clip 1 missing"
    assert [g["count"] for g in d["pareto"]] == sorted((g["count"] for g in d["pareto"]), reverse=True)
    assert d["options"]["programs"][0]["program"] == 117 and d["options"]["cameras"]
    edge = next(v for v in d["values"] if v["tool_id"] == "edge")
    assert edge["unit"] == "mm" and edge["band"] in ("red", "yellow", "green")
    assert d["worst"] and d["worst"][0]["role"] == "main"
    thumb = client.get(f"/api/results/{d['worst'][0]['id']}/thumb/main.jpg")
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
    v = client.get("/api/reports/value", params={"period": "last_7_days", "vprogram": 117, "vrevision": 12,
                                                "tool": "edge", "key": "position_mm"})
    assert v.status_code == 200
    vd = v.json()
    assert vd["n"] == edge["n"] and vd["cpk"] == pytest.approx(edge["cpk"])
    assert sum(vd["histogram"]["counts"]) == vd["n"] and len(vd["trend"]) == vd["n"]
    assert vd["histogram"]["edges"][0] < 59.5 and vd["histogram"]["edges"][-1] > 60.5


def test_bad_period_and_flag_are_explained(client):
    refused(client.get("/api/reports/summary", params={"period": "fortnight"}), "reports_bad_input")
    refused(client.get("/api/reports/summary", params={"flag": "golden"}), "reports_bad_input")
    b = refused(client.get("/api/reports/summary", params={"period": "custom", "since": "2026-11-20T10:00"}),
                "reports_bad_input")
    assert "start and an end" in b["message"]


def test_summary_on_a_real_database_uses_the_stats_cache(ctx, tmp_path):
    from clcvision.store.db import Store
    store = Store(tmp_path / "clcvision.db")
    try:
        t0 = local(2026, 11, 24, 14, 0)
        ex = seed(store, t0)
        ctx.station._store = store                       # the fake station on top of a real results database
        c = as_user(TestClient(create_app(ctx, version="test")), "t.tech", "technician")
        tzname = ShiftConfig.load(Path(ctx.settings.data_dir) / "reports").tz
        since = t0.astimezone(tzname).strftime("%Y-%m-%dT%H:%M")
        until = ex["end"].astimezone(tzname).strftime("%Y-%m-%dT%H:%M")
        d = c.get("/api/reports/summary", params={"period": "custom", "since": since, "until": until}).json()
        assert d["source"].startswith("sql") and (d["kpi"]["parts"], d["kpi"]["ng"]) == (51, 10)
        assert d["cache"]["added"] == ex["last_id"]
    finally:
        get_reports(ctx).stop()
        store.close()


# ===================================================================================== exports
def test_results_csv_has_one_row_per_result_with_tool_values(client):
    s = client.get("/api/reports/summary", params={"period": "last_7_days"}).json()
    r = client.get("/api/reports/results.csv", params={"period": "last_7_days"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and ".csv" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    head = rows[0]
    assert head[:11] == ["inspection_id", "time_local", "time_utc", "program", "revision", "judgement", "ok",
                         "first_fail", "reason_code", "cause", "cycle_ms"]
    assert "T004 Trim edge: position_mm [mm]" in head and "T002 Clip 1 seated: area_px [px]" in head
    assert len(rows) - 1 == s["kpi"]["parts"]
    ids = [int(x[0]) for x in rows[1:]]
    assert ids == sorted(ids)
    ng = next(x for x in rows[1:] if x[5] == "NG" and x[7] == "clip1")
    assert ng[6] == "0" and ng[9] == "T002 Clip 1 seated: Clip 1 missing"
    col = head.index("T004 Trim edge: position_mm [mm]")
    assert all(x[col] == "" or 50 < float(x[col]) < 70 for x in rows[1:])


def test_summary_csv_sections(client):
    r = client.get("/api/reports/summary.csv", params={"period": "last_7_days"})
    assert r.status_code == 200
    text = r.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    flat = [x[0] for x in rows if x]
    for section in ("Period", "Parts", "NG causes", "Measured values", "Hourly"):
        assert section in flat
    vh = rows[[i for i, x in enumerate(rows) if x and x[0] == "Measured values"][0] + 1]
    assert vh[:5] == ["Program", "Revision", "Tool", "Tool name", "Value"] and "Cpk" in vh and "Band" in vh


def test_csv_cells_cannot_start_a_formula():
    assert export.csv_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and export.csv_cell("-3") == "'-3"
    assert export.csv_cell(-3.0) == -3.0 and export.csv_cell("Clip") == "Clip"


def test_printable_report_is_self_contained(client):
    r = client.get("/api/reports/report.html", params={"period": "last_7_days"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    t = r.text
    assert 'data-theme="light"' in t and "<svg" in t and "NG causes" in t and "Measured values" in t
    assert "data:image/jpeg;base64," in t                                    # worst NG pictures embedded
    assert "/static/" not in t                                               # no outside files: prints and archives alone
    assert "window.print" not in t
    assert "window.print" in client.get("/api/reports/report.html", params={"period": "last_7_days", "print": 1}).text


def test_pdf_falls_back_when_edge_is_missing(client, monkeypatch):
    monkeypatch.setenv("CLCV_EDGE_PATH", str(Path("C:/nowhere/msedge.exe")))
    b = refused(client.get("/api/reports/report.pdf", params={"period": "last_7_days"}), "pdf_unavailable")
    assert "Print -> Save as PDF" in b["action"]
    assert client.get("/api/reports/config").json()["pdf_available"] is False


@pytest.mark.skipif(export.find_edge() is None, reason="Microsoft Edge is not installed")
def test_pdf_through_headless_edge(client):
    r = client.get("/api/reports/report.pdf", params={"period": "last_7_days"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf" and r.content[:5] == b"%PDF-" and len(r.content) > 20_000


def test_pdf_time_limit_stops_a_hanging_browser(tmp_path, monkeypatch):
    """A 'browser' that never finishes is stopped after the time limit and reported, not waited for forever."""
    fake = tmp_path / "hang.cmd"
    fake.write_text("@ping -n 30 127.0.0.1 >nul\r\n", encoding="ascii")
    monkeypatch.setenv("CLCV_EDGE_PATH", str(fake))
    t = dt.datetime.now()
    out = export.html_to_pdf("<html><body>x</body></html>", tmp_path / "x.pdf", timeout_s=2)
    assert out["ok"] is False and "longer than 2 s" in out["error"]
    assert (dt.datetime.now() - t).total_seconds() < 20 and not (tmp_path / "x.pdf").exists()


# ===================================================================================== automatic shift reports
@pytest.fixture()
def station(tmp_path):
    from clcvision.store.db import Store
    store = Store(tmp_path / "clcvision.db")
    yield tmp_path, store
    store.close()


def test_shift_report_written_after_the_shift_with_csv_html_json_and_kept_90_days(station, monkeypatch):
    tmp_path, store = station
    t0 = local(2026, 11, 24, 14, 0)                    # 2nd shift of Nov 24: 14:00 - 22:00
    seed(store, t0)
    extra = tmp_path / "share"
    ind_config(tmp_path / "reports", pdf=False, extra_folder=str(extra))
    svc = ReportService(make_ctx(tmp_path, store))
    old = tmp_path / "reports" / "2026-08-01"
    old.mkdir(parents=True)
    (old / "1st.html").write_text("old", encoding="utf-8")
    keep = tmp_path / "reports" / "2026-09-01"
    keep.mkdir()
    # first start: the shifts that ended in the last 26 h are caught up; the 2nd shift is still in its 2-minute grace
    first = svc.run_due(local(2026, 11, 24, 22, 1))
    assert [(w["day"], w["shift"], w["parts"]) for w in first] == [("2026-11-23", "2nd", 0), ("2026-11-23", "3rd", 0),
                                                                   ("2026-11-24", "1st", 0)]
    written = svc.run_due(local(2026, 11, 24, 22, 3))
    assert [(w["day"], w["shift"], w["parts"]) for w in written] == [("2026-11-24", "2nd", 51)]
    folder = tmp_path / "reports" / "2026-11-24"
    assert sorted(p.name for p in folder.iterdir()) == ["1st.csv", "1st.html", "1st.json", "2nd.csv", "2nd.html", "2nd.json"]
    rep = json.loads((folder / "2nd.json").read_text(encoding="utf-8"))
    assert rep["kpi"]["parts"] == 51 and rep["period"]["shift"]["id"] == "2nd" and rep["filters"]["flag"] == "production"
    assert rep["title"] == "Shift report - 2nd shift 2026-11-24"
    html = (folder / "2nd.html").read_text(encoding="utf-8")
    assert "Shift report - 2nd shift 2026-11-24" in html and "T002 Clip 1 seated: Clip 1 missing" in html
    text = (folder / "2nd.csv").read_text(encoding="utf-8-sig")
    assert text.startswith("Report,") and "inspection_id,time_local" in text
    results_part = text[text.index("inspection_id,time_local"):].splitlines()[1:]
    assert len(results_part) == 51 and all(",117,12," in line for line in results_part)
    assert (extra / "line-7" / "2026-11-24" / "2nd.html").exists()               # copy on the "network share"
    assert not old.exists() and keep.exists()                                   # older than 90 days: removed
    assert svc.run_due(local(2026, 11, 24, 22, 30)) == []                       # written once
    saved = svc.saved()
    assert [(s["day"], s["shift"]) for s in saved[:2]] == [("2026-11-24", "2nd"), ("2026-11-24", "1st")]
    assert saved[0]["parts"] == 51 and saved[0]["files"][0] == "2nd.html"
    assert svc.saved_file("2026-11-24", "2nd.csv") is not None
    for day, name in (("2026-11-24", "..\\stats.db"), ("..", "2nd.csv"), ("2026-11-24", "2nd.exe"), ("2026-11-25", "2nd.csv")):
        assert svc.saved_file(day, name) is None


def test_extra_folder_down_is_retried(station):
    tmp_path, store = station
    seed(store, local(2026, 11, 24, 14, 0))
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")                                  # a file where the folder should be
    ind_config(tmp_path / "reports", pdf=False, extra_folder=str(blocker / "share"))
    svc = ReportService(make_ctx(tmp_path, store))
    svc.run_due(local(2026, 11, 24, 22, 3))
    assert svc.status["extra_error"] and "retried" in svc.status["extra_error"]["action"]
    blocker.unlink()
    svc.run_due(local(2026, 11, 24, 22, 10))
    assert (blocker / "share" / "line-7" / "2026-11-24" / "2nd.html").exists() and svc.status["extra_error"] is None


def test_automatic_off_writes_nothing_and_manual_write_works(station):
    tmp_path, store = station
    seed(store, local(2026, 11, 24, 14, 0))
    ind_config(tmp_path / "reports", pdf=False, auto=False)
    svc = ReportService(make_ctx(tmp_path, store))
    assert svc.run_due(local(2026, 11, 24, 22, 3)) == []
    w = svc.config().period("last_shift", local(2026, 11, 24, 22, 3))
    info = svc.write_shift_report(w)
    assert info["files"] == ["2nd.html", "2nd.csv", "2nd.json"] and info["parts"] == 51


@pytest.mark.skipif(export.find_edge() is None, reason="Microsoft Edge is not installed")
def test_shift_report_pdf_with_edge(station):
    tmp_path, store = station
    seed(store, local(2026, 11, 24, 14, 0))
    ind_config(tmp_path / "reports", pdf=True)
    svc = ReportService(make_ctx(tmp_path, store))
    info = svc.write_shift_report(svc.config().period("last_shift", local(2026, 11, 24, 22, 3)))
    pdf = tmp_path / "reports" / "2026-11-24" / "2nd.pdf"
    assert info["pdf"]["ok"], info["pdf"]
    assert "2nd.pdf" in info["files"] and pdf.read_bytes()[:5] == b"%PDF-"


def test_writer_thread_starts_only_on_a_real_station_and_stops(station, ctx, monkeypatch):
    tmp_path, store = station
    assert ReportService(ctx).start() is False                                 # demo app: nothing to write
    svc = ReportService(make_ctx(tmp_path, store))
    assert svc.start() is True and svc.start() is True
    names = [t.name for t in threading.enumerate()]
    assert names.count("clcv-shift-reports") >= 1
    svc.stop()
    assert svc._thread is not None and not svc._thread.is_alive()
    monkeypatch.setenv("CLCV_REPORTS_AUTO", "0")
    assert ReportService(make_ctx(tmp_path, store)).start() is False


def test_app_lifespan_runs_with_the_reports_router(ctx):
    with TestClient(create_app(ctx, version="test")) as c:                    # startup + shutdown hooks run
        assert as_user(c, "t.tech", "technician").get("/api/reports/config").status_code == 200


def test_saved_reports_routes(client, ctx):
    folder = Path(ctx.settings.data_dir) / "reports" / "2026-11-24"
    folder.mkdir(parents=True)
    (folder / "2nd.html").write_text("<html>ok</html>", encoding="utf-8")
    (folder / "2nd.json").write_text(json.dumps({"kpi": {"parts": 5, "ok": 4, "ng": 1, "yield_pct": 80.0},
                                                 "period": {"label": "x"}}), encoding="utf-8")
    d = client.get("/api/reports/saved").json()
    assert d["items"][0]["day"] == "2026-11-24" and d["items"][0]["parts"] == 5 and d["writer"]["enabled"] is False
    r = client.get("/api/reports/saved/2026-11-24/2nd.html")
    assert r.status_code == 200 and r.text == "<html>ok</html>"
    assert client.get("/api/reports/saved/2026-11-24/3rd.html").status_code == 404
    assert client.get("/api/reports/saved/2026-11-24/..%5Cshifts.json").status_code == 404
    refused(client.post("/api/reports/saved/write", json={"period": "last_shift"}), "forbidden")
    as_user(client, "e.eng", "engineer")
    refused(client.post("/api/reports/saved/write", json={"period": "today"}), "reports_bad_input")
