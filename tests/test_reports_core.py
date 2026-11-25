"""Reports (Casey's item 8): local time / shifts across midnight and daylight saving, capability maths, report figures
from both data sources (the SQLite stats cache and the generic results() path) on synthetic results with known values."""
from __future__ import annotations

import datetime as dt
import math
import statistics
from pathlib import Path
from types import SimpleNamespace

import pytest

from clcvision.model.results import InspectionResult, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.reports import ReportService
from clcvision.reports.build import Programs, pareto
from clcvision.reports.data import Count, Filters, GenericSource, StatsCache
from clcvision.reports.shifts import ShiftConfig, ShiftError
from clcvision.reports.stats import band, capability, histogram, moments, percentile
from clcvision.reports.tz import PosixTZ, get_tz
from clcvision.store.db import Store, iso
from clcvision.web.fakes import demo_program

UTC = dt.timezone.utc
IND = "America/Indianapolis"
EDGE_LO, EDGE_HI = 59.5, 60.5       # demo program T004 Trim edge position_mm
CLIP_LO, CLIP_HI = 1800.0, 4200.0   # T002 Clip 1 seated area_px


# ===================================================================================== helpers (also used by the web tests)
class ProgramsStub:
    def __init__(self, *programs):
        self._p = {(p.number, p.revision): p for p in programs}

    def get(self, number, revision=None):
        try:
            return self._p[(int(number), int(revision))]
        except KeyError as exc:
            raise KeyError(f"no program {number} rev {revision}") from exc


class StoreStation:
    """The parts of StationService the reports use, over a real Store."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def results(self, limit=50, offset=0, filters=None):
        return self._store.query_results(limit, offset, filters)

    def result(self, inspection_id):
        r = self._store.get_result(inspection_id)
        if r is None:
            raise KeyError(inspection_id)
        return r


class GenericStation(StoreStation):
    """Same results, but no _store attribute: the report takes the generic path."""

    def __init__(self, store: Store) -> None:
        self._s = store

    def results(self, limit=50, offset=0, filters=None):
        return self._s.query_results(limit, offset, filters)

    def result(self, inspection_id):
        return self._s.get_result(inspection_id)


def make_ctx(data_dir: Path, store: Store, *, generic: bool = False, programs=None):
    station = GenericStation(store) if generic else StoreStation(store)
    return SimpleNamespace(settings=SimpleNamespace(data_dir=data_dir, station_id="line-7"),
                           programs=programs or ProgramsStub(demo_program()), station=station, audit=None)


def result(iid: int, at: dt.datetime, *, edge: float | None = 60.0, clip: float = 2600.0, total: TotalStatus | None = None,
           first_fail: str | None = None, reason: int | None = None, is_test: bool = False, challenge: str | None = None,
           cams: dict | None = None, cycle: float | None = 150.0, revision: int = 12) -> InspectionResult:
    edge_st = ToolStatus.NOT_EXECUTED if edge is None else (ToolStatus.OK if EDGE_LO <= edge <= EDGE_HI else ToolStatus.NG)
    clip_st = ToolStatus.OK if CLIP_LO <= clip <= CLIP_HI else ToolStatus.NG
    tools = [ToolResult("locator", ToolStatus.OK, {"score": 0.95, "x_px": 300.0}),
             ToolResult("clip1", clip_st, {"area_px": clip}, reason=1 if clip_st == ToolStatus.NG else None,
                        message="Clip 1 missing." if clip_st == ToolStatus.NG else ""),
             ToolResult("edge", edge_st, {} if edge is None else {"position_mm": edge},
                        reason=1 if edge_st == ToolStatus.NG else None,
                        message="Trim edge out of tolerance." if edge_st == ToolStatus.NG else "")]
    if total is None:
        total = TotalStatus.NG if ToolStatus.NG in (edge_st, clip_st) else TotalStatus.OK
    if first_fail is None and total != TotalStatus.OK:
        first_fail = "clip1" if clip_st == ToolStatus.NG else ("edge" if edge_st == ToolStatus.NG else None)
        reason = {"clip1": 201, "edge": 401}.get(first_fail or "", reason)
    return InspectionResult(iid, iid, 117, revision, 0, 0, total, tools, first_fail, reason,
                            cams if cams is not None else {"main": "40123456"}, {}, {"cycle": cycle} if cycle else {},
                            iso(at - dt.timedelta(milliseconds=200)), iso(at), is_test, challenge, {"main": f"r{iid}.png"},
                            "trigger")


@pytest.fixture()
def store(tmp_path):
    s = Store(tmp_path / "clcvision.db")
    yield s
    s.close()


def ind_config(folder: Path, **settings) -> ShiftConfig:
    cfg = ShiftConfig.from_dict({"shifts": [{"id": "1st", "name": "1st shift", "start": "06:00", "end": "14:00"},
                                            {"id": "2nd", "name": "2nd shift", "start": "14:00", "end": "22:00"},
                                            {"id": "3rd", "name": "3rd shift", "start": "22:00", "end": "06:00"}],
                                 "timezone": IND, **settings})
    cfg.save(folder)
    return cfg


def local(y, mo, d, h, mi=0) -> dt.datetime:
    """Indianapolis wall time -> UTC (fold=0)."""
    return dt.datetime(y, mo, d, h, mi, tzinfo=get_tz(IND)).astimezone(UTC)


# ===================================================================================== local time
def test_indianapolis_offsets_across_both_daylight_saving_changes():
    tz = get_tz(IND)
    off = lambda *a, fold=0: dt.datetime(*a, fold=fold, tzinfo=tz).utcoffset()  # noqa: E731
    assert off(2026, 3, 8, 1, 59) == dt.timedelta(hours=-5)
    assert off(2026, 3, 8, 3, 0) == dt.timedelta(hours=-4)
    assert off(2026, 3, 8, 2, 30) == dt.timedelta(hours=-5)              # skipped hour: offset before the change
    assert off(2026, 11, 1, 0, 59) == dt.timedelta(hours=-4)
    assert off(2026, 11, 1, 1, 30) == dt.timedelta(hours=-4)             # repeated hour, first pass
    assert off(2026, 11, 1, 1, 30, fold=1) == dt.timedelta(hours=-5)     # second pass
    assert off(2026, 11, 1, 2, 0) == dt.timedelta(hours=-5)
    # every UTC minute of both change days maps to local time and back
    for start in (dt.datetime(2026, 3, 8, 4, tzinfo=UTC), dt.datetime(2026, 11, 1, 4, tzinfo=UTC)):
        for m in range(0, 6 * 60, 7):
            u = start + dt.timedelta(minutes=m)
            assert u.astimezone(tz).astimezone(UTC) == u


def test_posix_rule_matches_python_zoneinfo_when_tzdata_exists():
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        ref = zoneinfo.ZoneInfo(IND)
    except Exception:  # noqa: BLE001 - no tzdata on the station: the built-in rule is all there is
        pytest.skip("no tzdata")
    mine = PosixTZ("EST5EDT,M3.2.0,M11.1.0")
    t = dt.datetime(2026, 1, 1, tzinfo=UTC)
    while t.year == 2026:
        assert t.astimezone(mine).utcoffset() == t.astimezone(ref).utcoffset()
        t += dt.timedelta(hours=5)


def test_station_zone_without_a_name_is_usable():
    tz = get_tz(None)
    now = dt.datetime.now(UTC)
    assert now.astimezone(tz).astimezone(UTC) == now


# ===================================================================================== shifts
def test_default_shifts_and_the_night_shift_belongs_to_its_start_date(tmp_path):
    cfg = ind_config(tmp_path)
    night = cfg.window(cfg.shift("3rd"), dt.date(2026, 11, 24))
    assert night.start == local(2026, 11, 24, 22) == dt.datetime(2026, 11, 25, 3, tzinfo=UTC)
    assert night.end == dt.datetime(2026, 11, 25, 11, tzinfo=UTC)
    now = local(2026, 11, 25, 3, 15)
    cur = cfg.current_shift(now)
    assert cur.shift.id == "3rd" and cur.day == dt.date(2026, 11, 24)
    assert cfg.last_shift(now).shift.id == "2nd" and cfg.last_shift(now).day == dt.date(2026, 11, 24)
    assert cfg.period("last_shift", now).start == local(2026, 11, 24, 14)
    assert cfg.current_shift(local(2026, 11, 25, 6)).shift.id == "1st"           # boundaries belong to the next shift


def test_night_shift_is_nine_hours_in_november_and_seven_in_march(tmp_path):
    cfg = ind_config(tmp_path)
    fall = cfg.window(cfg.shift("3rd"), dt.date(2026, 10, 31))
    spring = cfg.window(cfg.shift("3rd"), dt.date(2026, 3, 7))
    assert fall.end - fall.start == dt.timedelta(hours=9)
    assert spring.end - spring.start == dt.timedelta(hours=7)
    assert fall.to_dict(cfg.tz)["hours"] == 9 and spring.to_dict(cfg.tz)["hours"] == 7
    # shifts tile the change days without gaps or overlaps
    for day in (dt.date(2026, 11, 1), dt.date(2026, 3, 8)):
        ws = cfg.windows_between(local(day.year, day.month, day.day, 6), local(day.year, day.month, day.day, 23))
        for a, b in zip(ws, ws[1:]):
            assert a.end == b.start
    # the 1:30 that happens twice on Nov 1 is inside the same night shift both times
    first = dt.datetime(2026, 11, 1, 5, 30, tzinfo=UTC)     # 01:30 EDT
    second = dt.datetime(2026, 11, 1, 6, 30, tzinfo=UTC)    # 01:30 EST
    assert cfg.current_shift(first).key == cfg.current_shift(second).key == "shift:2026-10-31:3rd"
    assert cfg.period("today", second).start == dt.datetime(2026, 11, 1, 4, tzinfo=UTC)
    assert cfg.period("today", second).end - cfg.period("today", second).start == dt.timedelta(hours=25)


def test_periods_today_yesterday_week_and_custom(tmp_path):
    cfg = ind_config(tmp_path)
    now = local(2026, 11, 25, 13, 8)                          # a Wednesday
    assert cfg.period("today", now).start == local(2026, 11, 25, 0)
    y = cfg.period("yesterday", now)
    assert (y.start, y.end) == (local(2026, 11, 24, 0), local(2026, 11, 25, 0))
    assert cfg.period("this_week", now).start == local(2026, 11, 23, 0)
    c = cfg.period("custom", now, "2026-11-20T06:00", "2026-11-21T06:00")
    assert (c.start, c.end) == (local(2026, 11, 20, 6), local(2026, 11, 21, 6))
    for bad in (("custom", None, None), ("custom", "2026-11-21", "2026-11-20"), ("nope", None, None)):
        with pytest.raises(ShiftError):
            cfg.period(bad[0], now, bad[1], bad[2])


def test_between_shifts_and_gaps(tmp_path):
    cfg = ShiftConfig.from_dict({"shifts": [{"name": "Day", "start": "07:00", "end": "15:30"},
                                            {"name": "Late", "start": "16:00", "end": "23:00"}], "timezone": IND})
    now = local(2026, 11, 25, 15, 45)
    assert cfg.current_shift(now) is None
    w = cfg.period("this_shift", now)
    assert w.shift.name == "Day" and w.label.startswith("Between shifts")
    assert cfg.period("last_shift", local(2026, 11, 25, 17)).shift.name == "Day"
    assert cfg.period("last_shift", local(2026, 11, 25, 6)).shift.name == "Late"


@pytest.mark.parametrize("shifts, words", [
    ([{"name": "A", "start": "06:00", "end": "14:00"}, {"name": "B", "start": "13:00", "end": "22:00"}], "overlap"),
    ([{"name": "A", "start": "22:00", "end": "06:00"}, {"name": "B", "start": "05:00", "end": "09:00"}], "overlap"),
    ([{"name": "A", "start": "6:00", "end": "14:00"}], "not a time"),
    ([{"name": "A", "start": "25:00", "end": "14:00"}], "not a time"),
    ([{"id": "x", "name": "A", "start": "06:00", "end": "08:00"}, {"id": "X", "name": "B", "start": "08:00", "end": "09:00"}], "same id"),
    ([], "At least one"),
    ([{"name": "", "start": "06:00", "end": "08:00"}], "needs a name"),
])
def test_shift_validation(shifts, words):
    with pytest.raises(ShiftError) as e:
        ShiftConfig.from_dict({"shifts": shifts})
    assert words in e.value.message


def test_settings_validation_and_round_trip(tmp_path):
    with pytest.raises(ShiftError):
        ShiftConfig.from_dict({"shifts": [{"name": "A", "start": "06:00", "end": "14:00"}], "keep_days": 3})
    with pytest.raises(ShiftError):
        ShiftConfig.from_dict({"shifts": [{"name": "A", "start": "06:00", "end": "14:00"}], "extra_folder": "relative\\x"})
    with pytest.raises(ShiftError):
        ShiftConfig.from_dict({"shifts": [{"name": "A", "start": "06:00", "end": "14:00"}], "timezone": "Mars/Base"})
    cfg = ShiftConfig.from_dict({"shifts": [{"name": "Day shift", "start": "06:00", "end": "18:00"}],
                                 "extra_folder": "\\\\server\\share\\vision", "keep_days": 30})
    cfg.save(tmp_path)
    back = ShiftConfig.load(tmp_path)
    assert back.to_dict() == cfg.to_dict() and back.shifts[0].id == "Day-shift"
    (tmp_path / "shifts.json").write_text("{broken", encoding="utf-8")
    assert [s.id for s in ShiftConfig.load(tmp_path).shifts] == ["1st", "2nd", "3rd"]     # a broken file never stops reports


# ===================================================================================== statistics
def test_capability_two_sided_exact():
    vals = [60.0 + 0.01 * k for k in (-3, -1, 0, 1, 3, 2, -2, 0, 1, -1) * 3]
    mean, sd = statistics.fmean(vals), statistics.stdev(vals)
    c = capability(len(vals), mean, sd, EDGE_LO, EDGE_HI)
    assert c["cp"] == pytest.approx(1.0 / (6 * sd), rel=1e-12)
    assert c["cpk"] == pytest.approx(min(EDGE_HI - mean, mean - EDGE_LO) / (3 * sd), rel=1e-12)
    assert c["sided"] == "two" and c["band"] == "green" and c["note"] == ""


def test_capability_one_sided_and_not_enough_data():
    lower = capability(30, 0.95, 0.01, 0.7, None)
    assert lower["cp"] is None and lower["cpk"] == pytest.approx(0.25 / 0.03) and lower["sided"] == "lower"
    assert lower["note"] == "one-sided"
    upper = capability(30, 2.0, 0.25, None, 2.5)
    assert upper["cpk"] == pytest.approx(0.5 / 0.75) and upper["band"] == "red" and upper["sided"] == "upper"
    few = capability(24, 60.0, 0.01, EDGE_LO, EDGE_HI)
    assert few["cpk"] is None and few["band"] == "grey" and few["note"] == "not enough data (24 of 25)"
    flat = capability(40, 60.0, 0.0, EDGE_LO, EDGE_HI)
    assert flat["cpk"] is None and flat["band"] == "grey" and "no variation" in flat["note"]
    none = capability(40, 60.0, 0.1, None, None)
    assert none["band"] == "none" and none["note"] == "no limits"


def test_colour_bands_at_their_boundaries():
    assert [band(x) for x in (0.999, 1.0, 1.329, 1.33, 2.0, None)] == ["red", "yellow", "yellow", "green", "green", "grey"]


def test_shifted_sums_keep_precision_where_raw_squares_fail():
    vals = [1000.001 + 1e-6 * k for k in range(-50, 51)]
    ref = vals[17]
    s1 = sum(v - ref for v in vals)
    s2 = sum((v - ref) ** 2 for v in vals)
    mean, sd = moments(len(vals), s1, s2, ref)
    assert mean == pytest.approx(statistics.fmean(vals), abs=1e-12)
    assert sd == pytest.approx(statistics.stdev(vals), rel=1e-6)


def test_percentile_and_histogram():
    vals = sorted(float(v) for v in range(1, 101))
    assert percentile(vals, 0.95) == 95.0 and percentile(vals, 1.0) == 100.0 and percentile([], 0.5) is None
    h = histogram([60.0, 60.1, 59.9, 61.0], EDGE_LO, EDGE_HI, bins=10)
    assert sum(h["counts"]) == 4 and h["edges"][0] < EDGE_LO and h["edges"][-1] > 61.0
    assert h["above"] == 1 and h["below"] == 0


# ===================================================================================== report figures, both sources
EDGES = [60.0 + 0.02 * k for k in (-2, -1, 0, 1, 2, 1, 0, -1, 0, 0)] * 4          # 40 OK edge values


def seed(store: Store, t0: dt.datetime) -> dict:
    """40 OK parts (known edge values), 6 clip NG, 3 edge NG, 1 timeout, 1 test result, 1 challenge result, one part
    from another camera, over ~3 hours (one result every 4 minutes)."""
    iid = 0
    expect = {"edge_ok": list(EDGES), "edge_ng": [57.0, 63.2, 59.3]}
    t = t0
    def add(**kw):
        nonlocal iid, t
        iid += 1
        t += dt.timedelta(minutes=4)
        store.add_result(result(iid, t, cycle=100.0 + iid, **kw))
        return iid
    for i, e in enumerate(EDGES):
        add(edge=e)
        if i % 7 == 3:
            add(clip=140.0, edge=60.0)
    for e in expect["edge_ng"]:
        add(edge=e)
    add(total=TotalStatus.TIMEOUT, edge=None, first_fail="edge", reason=None)
    add(is_test=True, edge=60.4)
    add(challenge="CH-101", total=TotalStatus.CHALLENGE_PASS, clip=140.0)
    add(edge=60.0, cams={"main": "40999999"})
    expect["last_id"], expect["end"] = iid, t + dt.timedelta(minutes=1)
    return expect


@pytest.fixture(params=["sql", "generic"])
def svc_and_seed(request, tmp_path, store):
    t0 = local(2026, 11, 24, 14, 0)
    expect = seed(store, t0)
    ind_config(tmp_path / "reports")
    svc = ReportService(make_ctx(tmp_path, store, generic=request.param == "generic"))
    assert (svc.cache is not None) == (request.param == "sql")
    return svc, expect, t0


def report(svc, t0, end, **f):
    cfg = svc.config()
    w = cfg.period("custom", end, t0.astimezone(cfg.tz).strftime("%Y-%m-%dT%H:%M"), end.astimezone(cfg.tz).strftime("%Y-%m-%dT%H:%M"))
    return svc.report(w, svc.filters(w, **f), now=end)


def test_kpi_pareto_capability_and_cycle(svc_and_seed):
    svc, ex, t0 = svc_and_seed
    rep = report(svc, t0, ex["end"])
    k = rep["kpi"]
    # production: 40 + 6 + 3 + 1 timeout + 1 other camera = 51 parts; the test and challenge results are not counted
    assert (k["parts"], k["ok"], k["ng"]) == (51, 41, 10)
    assert k["ng_split"] == {"NG": 9, "TIMEOUT": 1}
    assert k["yield_pct"] == pytest.approx(100 * 41 / 51)
    causes = [(g["cause"], g["count"]) for g in rep["pareto"]]
    assert causes == [("T002 Clip 1 seated: Clip 1 missing", 6), ("T004 Trim edge: Trim edge out of tolerance", 3),
                      ("T004 Trim edge (timeout)", 1)]
    assert rep["pareto"][0]["cum_pct"] == pytest.approx(60.0) and rep["pareto"][-1]["cum_pct"] == pytest.approx(100.0)
    edge = next(v for v in rep["values"] if v["tool_id"] == "edge" and v["key"] == "position_mm")
    vals = ex["edge_ok"] + [60.0] * 6 + ex["edge_ng"] + [60.0]          # clip NG parts measured 60.0, other camera 60.0
    assert edge["n"] == len(vals) == 50
    assert edge["mean"] == pytest.approx(statistics.fmean(vals), abs=1e-12)
    assert edge["sigma"] == pytest.approx(statistics.stdev(vals), rel=1e-9)
    sd, mean = statistics.stdev(vals), statistics.fmean(vals)
    assert edge["cp"] == pytest.approx(1.0 / (6 * sd), rel=1e-9)
    assert edge["cpk"] == pytest.approx(min(EDGE_HI - mean, mean - EDGE_LO) / (3 * sd), rel=1e-9)
    assert (edge["min"], edge["max"], edge["ng"], edge["lo"], edge["hi"], edge["unit"]) == (57.0, 63.2, 3, 59.5, 60.5, "mm")
    assert edge["band"] == "red" and edge["judged"] and edge["tool_no"] == "T004"
    clip = next(v for v in rep["values"] if v["tool_id"] == "clip1")
    assert clip["n"] == 51 and clip["ng"] == 6
    loc = next(v for v in rep["values"] if v["tool_id"] == "locator" and v["key"] == "score")
    assert loc["sided"] == "lower" and loc["band"] == "grey" and loc["note"].startswith("no variation")
    assert [v["limited"] for v in rep["values"]].index(False) == sum(v["limited"] for v in rep["values"])   # limited first
    cycles = sorted(100.0 + i for i in range(1, ex["last_id"] + 1) if i not in (ex["last_id"] - 2, ex["last_id"] - 1))
    assert rep["cycle"]["n"] == 51 and rep["cycle"]["max"] == max(cycles)
    assert rep["cycle"]["mean"] == pytest.approx(statistics.fmean(cycles))
    assert rep["cycle"]["p95"] == cycles[math.ceil(0.95 * 51) - 1]


def test_worst_ng_pictures_rank_the_largest_miss_first(svc_and_seed):
    svc, ex, t0 = svc_and_seed
    w = report(svc, t0, ex["end"])["worst"]
    # 63.2 mm is 2.7 tolerance widths above 60.5; 57.0 mm is 2.5 below 59.5
    assert w[0]["detail"] == "T004 Trim edge position_mm 63.2 mm (limit 59.5 .. 60.5)"
    assert w[1]["detail"].startswith("T004 Trim edge position_mm 57 mm")
    assert w[0]["role"] == "main" and w[0]["cause"] == "T004 Trim edge: Trim edge out of tolerance"
    assert len(w) == 8 and w[0]["score"] > w[1]["score"] >= w[-1]["score"]


def test_filters_flag_program_revision_and_camera(svc_and_seed):
    svc, ex, t0 = svc_and_seed
    assert report(svc, t0, ex["end"], flag="test")["kpi"]["parts"] == 1
    ch = report(svc, t0, ex["end"], flag="challenge")["kpi"]
    assert (ch["parts"], ch["ok"]) == (1, 1)                                   # CHALLENGE_PASS counts as OK
    assert report(svc, t0, ex["end"], flag="all")["kpi"]["parts"] == 53
    assert report(svc, t0, ex["end"], camera="40999999")["kpi"]["parts"] == 1
    assert report(svc, t0, ex["end"], camera="40123456")["kpi"]["parts"] == 50
    assert report(svc, t0, ex["end"], program=117, revision=12)["kpi"]["parts"] == 51
    assert report(svc, t0, ex["end"], program=117, revision=11)["kpi"]["parts"] == 0
    assert report(svc, t0, ex["end"], program=5)["kpi"]["parts"] == 0
    opts = svc.options(svc.config().period("custom", ex["end"], t0.astimezone(svc.config().tz).strftime("%Y-%m-%dT%H:%M"),
                                           ex["end"].astimezone(svc.config().tz).strftime("%Y-%m-%dT%H:%M")))
    assert opts["programs"] == [{"program": 117, "revision": 12, "count": 53}]
    assert [c["serial"] for c in opts["cameras"]] == ["40123456", "40999999"]


def test_hourly_trend_buckets_in_local_hours(svc_and_seed):
    svc, ex, t0 = svc_and_seed
    hours = report(svc, t0, ex["end"])["hourly"]
    assert hours[0]["label"] == "14:00" and sum(h["parts"] for h in hours) == 51
    assert all(h["parts"] == h["ok"] + h["ng"] for h in hours)
    assert sum(h["ng"] for h in hours) == 10


def test_part_hour_edges_match_whole_hours(tmp_path, store):
    """The cache adds whole-hour sums and raw rows of the part-hours at both ends: any window gives the raw answer."""
    t0 = local(2026, 11, 24, 14, 0)
    ex = seed(store, t0)
    ind_config(tmp_path / "reports")
    sql = ReportService(make_ctx(tmp_path, store))
    gen = ReportService(make_ctx(tmp_path / "g", store, generic=True))
    ind_config(tmp_path / "g" / "reports")
    for a_min, b_min in ((0, 400), (7, 130), (61, 119), (33, 34), (125, 290)):
        a, b = t0 + dt.timedelta(minutes=a_min), t0 + dt.timedelta(minutes=b_min)
        r1, r2 = report(sql, a, b), report(gen, a, b)
        assert r1["kpi"] == r2["kpi"], (a_min, b_min)
        assert [(g["cause"], g["count"]) for g in r1["pareto"]] == [(g["cause"], g["count"]) for g in r2["pareto"]]
        for v1, v2 in zip(r1["values"], r2["values"]):
            assert (v1["key"], v1["n"], v1["min"], v1["max"], v1["ng"]) == (v2["key"], v2["n"], v2["min"], v2["max"], v2["ng"])
            if v1["sigma"] is not None:
                assert v1["mean"] == pytest.approx(v2["mean"], abs=1e-9) and v1["sigma"] == pytest.approx(v2["sigma"], abs=1e-9)
        assert r1["cycle"] == pytest.approx(r2["cycle"]) and r1["hourly"] == r2["hourly"]


def test_cache_is_incremental_and_rebuilds_for_another_database(tmp_path, store):
    t0 = local(2026, 11, 24, 14, 0)
    for i in range(1, 6):
        store.add_result(result(i, t0 + dt.timedelta(minutes=i)))
    cache = StatsCache(store.path, tmp_path / "reports" / "stats.db")
    assert cache.sync()["added"] == 5 and cache.sync()["added"] == 0
    store.add_result(result(6, t0 + dt.timedelta(minutes=6), clip=100.0))
    assert cache.sync()["added"] == 1
    data = cache.load(Filters(t0, t0 + dt.timedelta(hours=1)))
    assert sum(c.n for c in data.counts) == 6 and [r.id for r in data.ng_rows] == [6]
    # a different station database under the same data folder (restored backup): the cache starts over
    other = Store(tmp_path / "other.db")
    try:
        for i in range(1, 4):
            other.add_result(result(i, t0 + dt.timedelta(hours=2, minutes=i)))
        cache.store_path = Path(other.path)
        assert cache.sync()["added"] == 3
        assert sum(c.n for c in cache.load(Filters(t0, t0 + dt.timedelta(hours=4))).counts) == 3
    finally:
        other.close()


def test_pareto_order_ties_and_plain_words():
    progs = Programs(SimpleNamespace(programs=ProgramsStub(demo_program())))
    counts = [Count("2026-11-25T18", 117, 12, 2, "edge", 401, 3, 10),
              Count("2026-11-25T18", 117, 12, 2, "clip1", 201, 3, 12),
              Count("2026-11-25T19", 117, 12, 2, "edge", 401, 2, 30),
              Count("2026-11-25T19", 117, 12, 3, None, None, 1, 31),
              Count("2026-11-25T19", 117, 12, 1, None, None, 50, 40),
              Count("2026-11-25T19", 117, 12, 2, "ghost", 901, 1, 41)]
    out = pareto(progs, counts)
    assert [(g["cause"], g["count"], g["example_id"]) for g in out] == [
        ("T004 Trim edge: Trim edge out of tolerance", 5, 30), ("T002 Clip 1 seated: Clip 1 missing", 3, 12),
        ("Not judged: a check could not run", 1, 31), ("ghost (ng)", 1, 41)]
