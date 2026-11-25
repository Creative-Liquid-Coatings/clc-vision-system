"""Reports on 100 000 results: the statistics cache is filled once (in the background on the station), then a report
of the whole period - KPI, NG causes, Cp/Cpk of every value, hours, cycle p95, worst NG - must take under 2 s."""
from __future__ import annotations

import datetime as dt
import json
import random
import time

from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.reports import ReportService
from clcvision.store.db import Store, iso
from tests.test_reports_core import ind_config, local, make_ctx

N = 100_000


def _rows(t0: dt.datetime):
    rng = random.Random(7)
    for i in range(1, N + 1):
        at = t0 + dt.timedelta(seconds=6 * i)
        edge = rng.gauss(60.0, 0.1)
        clip = rng.gauss(2600.0, 150.0) if rng.random() > 0.02 else 140.0
        edge_st = 1 if 59.5 <= edge <= 60.5 else 2
        clip_st = 1 if 1800 <= clip <= 4200 else 2
        total = 2 if 2 in (edge_st, clip_st) else 1
        first = "clip1" if clip_st == 2 else ("edge" if edge_st == 2 else None)
        tools = [{"tool_id": "locator", "status": 1, "values": {"score": rng.uniform(0.9, 0.99), "x_px": 300.0,
                                                                  "y_px": 240.0, "angle_deg": 0.1}},
                 {"tool_id": "clip1", "status": clip_st, "values": {"area_px": clip}},
                 {"tool_id": "clip2", "status": 1, "values": {"area_px": rng.gauss(2700.0, 120.0)}},
                 {"tool_id": "edge", "status": edge_st, "values": {"position_mm": edge}},
                 {"tool_id": "color", "status": 1, "values": {"delta_e": abs(rng.gauss(0.8, 0.3))}},
                 {"tool_id": "brightness", "status": 4, "values": {"mean": rng.gauss(110.0, 5.0)}}]
        cycle = rng.uniform(100, 180)
        data = {"inspection_id": i, "part_seq": i, "program_number": 117, "program_revision": 12, "total": total,
                "tools": tools, "first_fail": first, "reason_code": {"clip1": 201, "edge": 401}.get(first or ""),
                "camera_serials": {"main": "40123456"}, "evidence": {"main": f"e{i}.png"}, "finished_at": iso(at)}
        yield (i, iso(at), 117, 12, 0, total, 0, None, "trigger", i, first, cycle, json.dumps(data))


def test_report_of_100k_results_in_under_two_seconds(tmp_path):
    store = Store(tmp_path / "clcvision.db")
    try:
        t0 = local(2026, 11, 2, 6, 0)
        with store.transaction() as c:
            c.executemany("INSERT INTO results(id, ts, program, revision, signature, total, is_test, challenge_part, "
                          "source, part_seq, first_fail, cycle_ms, json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", _rows(t0))
        ind_config(tmp_path / "reports")
        svc = ReportService(make_ctx(tmp_path, store))
        s0 = time.perf_counter()
        sync = svc.sync()
        sync_s = time.perf_counter() - s0
        assert sync["added"] == N and sync["behind"] == 0
        cfg = svc.config()
        end = t0 + dt.timedelta(seconds=6 * N + 1)
        w = cfg.period("custom", end, t0.astimezone(cfg.tz).strftime("%Y-%m-%dT%H:%M"),
                       (end + dt.timedelta(minutes=1)).astimezone(cfg.tz).strftime("%Y-%m-%dT%H:%M"))
        times = []
        for camera in (None, None, "40123456"):
            a = time.perf_counter()
            rep = svc.report(w, svc.filters(w, camera=camera), now=end)
            times.append(time.perf_counter() - a)
            assert rep["kpi"]["parts"] == N
        print(f"\n100k: sync {sync_s:.1f} s, report {', '.join(f'{x:.3f}' for x in times)} s, timings {rep['timings_ms']}")
        assert max(times[1:]) < 2.0, times
        assert rep["pareto"][0]["tool_id"] == "clip1" and rep["kpi"]["ng"] == sum(g["count"] for g in rep["pareto"])
        edge = next(v for v in rep["values"] if v["tool_id"] == "edge")
        assert edge["n"] == N and abs(edge["mean"] - 60.0) < 0.002 and abs(edge["sigma"] - 0.1) < 0.002
        assert abs(edge["cpk"] - 0.5 / 0.3) < 0.05 and edge["band"] == "green"
        assert len(rep["hourly"]) >= 166 and rep["cycle"]["p95"] > rep["cycle"]["mean"]
        # one value's histogram + trend over all 100k points
        a = time.perf_counter()
        d = svc.value_detail(svc.filters(w), 117, 12, "edge", "position_mm")
        assert time.perf_counter() - a < 3.0 and d["n"] == N and len(d["trend"]) <= 400 and d["trend_grouped"]
    finally:
        store.close()
