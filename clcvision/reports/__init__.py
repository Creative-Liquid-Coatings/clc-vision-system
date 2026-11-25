"""Statistics and shift reports (Casey's item 8: NG causes ranked, Cp/Cpk, trends, export to CSV or PDF).

get_reports(ctx) -> ReportService (one per data folder):
  config() / save_config()     shifts + automatic report settings (data_dir/reports/shifts.json)
  report(period, ...)          the report dict of a period with filters (build.py)
  value_detail(...)            histogram + trend of one measured value
  results_csv / summary_csv / html / pdf      exports (export.py)
  saved() / saved_file()       automatic shift reports data_dir/reports/<date>/<shift>.{html,csv,pdf,json}
  run_due(now)                 write the reports of shifts that ended (called by the background writer)
  start() / stop()             background writer thread (started from the web app's lifespan, real stations only)

Modules: tz (local time + daylight saving without tzdata), shifts (shift windows, periods), data (stats cache and
the report queries), stats (Cp/Cpk, percentiles, histogram), build (report figures), export (CSV/HTML/PDF).
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .build import Programs, build
from .data import Filters, GenericSource, StatsCache
from .export import find_edge, html_to_pdf, render_html, results_csv, summary_csv, write_files
from .shifts import PERIOD_LABELS, PERIODS, ShiftConfig, ShiftError, Window
from .stats import MIN_N, downsample, histogram, moments, capability

log = logging.getLogger("clcvision.reports")

FLAGS = ("production", "test", "challenge", "all")
GRACE = dt.timedelta(minutes=2)          # results of a shift's last parts are stored a moment after the shift ends
CATCH_UP = dt.timedelta(hours=26)        # after a restart, write the reports of shifts that ended in this time
TICK_S = 30.0
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,15}\.(html|csv|pdf|json)$")
_services: dict[str, "ReportService"] = {}
_services_lock = threading.Lock()

__all__ = ["FLAGS", "PERIODS", "PERIOD_LABELS", "ReportService", "ShiftConfig", "ShiftError", "get_reports"]


def _data_dir(ctx: Any) -> Path:
    settings = getattr(ctx, "settings", None)
    return Path(getattr(settings, "data_dir", None) or ".")


def get_reports(ctx: Any) -> "ReportService":
    key = str(_data_dir(ctx).resolve())
    with _services_lock:
        svc = _services.get(key)
        if svc is None or svc.ctx is not ctx:
            if svc is not None:
                svc.stop()
            svc = _services[key] = ReportService(ctx)
        return svc


class ReportService:
    def __init__(self, ctx: Any, *, picture: Callable[[int, str], bytes | None] | None = None) -> None:
        self.ctx = ctx
        self.data_dir = _data_dir(ctx)
        self.folder = self.data_dir / "reports"
        self.picture = picture                       # (inspection id, role) -> JPEG bytes; set by the web layer
        store = getattr(getattr(ctx, "station", None), "_store", None)
        store_path = getattr(store, "path", None)
        self.cache: StatsCache | None = None
        if store_path is not None and Path(store_path).exists():
            self.cache = StatsCache(Path(store_path), self.folder / "stats.db")
            self.source: Any = self.cache
        else:
            self.source = GenericSource(getattr(ctx, "station", None))
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.status: dict[str, Any] = {"running": False, "last_tick": None, "last_written": None, "last_error": None,
                                       "extra_error": None}

    # ------------------------------------------------------------------ settings
    def config(self) -> ShiftConfig:
        return ShiftConfig.load(self.folder)

    def save_config(self, data: dict[str, Any], user: str) -> ShiftConfig:
        cfg = ShiftConfig.from_dict(data)
        old = self.config().to_dict()
        cfg.save(self.folder)
        audit = getattr(self.ctx, "audit", None)
        if audit is not None:
            try:
                audit.log("reports.settings", user, {"from": old, "to": cfg.to_dict()})
            except Exception:  # noqa: BLE001 - the settings are saved; the audit failure is logged
                log.exception("audit of report settings failed")
        return cfg

    # ------------------------------------------------------------------ reports
    def sync(self, max_seconds: float | None = None) -> dict[str, Any] | None:
        if self.cache is None:
            return None
        return self.cache.sync(max_seconds)

    def filters(self, window: Window, *, program: int | None = None, revision: int | None = None,
                flag: str = "production", camera: str | None = None) -> Filters:
        if flag not in FLAGS:
            raise ShiftError(f"Unknown result kind '{flag}'.", "Use production, test, challenge or all.")
        return Filters(window.start, window.end, program, revision, flag, (camera or "").strip() or None)

    def window(self, period: str, *, since: str | None = None, until: str | None = None,
               now: dt.datetime | None = None) -> Window:
        return self.config().period(period, now or dt.datetime.now(dt.timezone.utc), since, until)

    def report(self, window: Window, f: Filters, *, now: dt.datetime | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        synced = self.sync()
        rep = build(self.ctx, self.source, self.config(), window, f, now=now, station_id=self._station_id())
        rep["timings_ms"]["sync"] = round((time.perf_counter() - t0) * 1000 - rep["timings_ms"]["total"], 1)
        rep["cache"] = synced
        return rep

    def options(self, window: Window) -> dict[str, Any]:
        self.sync()
        return self.source.options(Filters(window.start, window.end, flag="all"))

    def value_detail(self, f: Filters, program: int, revision: int, tool: str, key: str) -> dict[str, Any]:
        self.sync()
        pts = self.source.series(f, program, revision, tool, key)
        progs = Programs(self.ctx)
        _, t = progs.tool(program, revision, tool)
        lim = t.limits.get(key) if t is not None else None
        lo, hi, unit = (lim.lo, lim.hi, lim.unit) if lim is not None else (None, None, "")
        vals = [p[2] for p in pts]
        n = len(vals)
        ref = vals[0] if vals else 0.0
        s1 = sum(v - ref for v in vals)
        s2 = sum((v - ref) ** 2 for v in vals)
        mean, sigma = moments(n, s1, s2, ref)
        trend, grouped = downsample(pts)
        return {"program": program, "revision": revision, "tool_id": tool, "key": key,
                "tool_label": progs.tool_label(program, revision, tool), "unit": unit or "", "lo": lo, "hi": hi,
                "n": n, "mean": mean, "sigma": sigma, "min": min(vals) if vals else None,
                "max": max(vals) if vals else None, **capability(n, mean, sigma, lo, hi),
                "histogram": histogram(vals, lo, hi), "trend": trend, "trend_grouped": grouped}

    def _station_id(self) -> str:
        return str(getattr(getattr(self.ctx, "settings", None), "station_id", "") or "station-1")

    # ------------------------------------------------------------------ exports
    def results_csv(self, rep: dict[str, Any], f: Filters):
        return results_csv(rep, self.source, f, self.config(), Programs(self.ctx))

    @staticmethod
    def summary_csv(rep: dict[str, Any]) -> str:
        return summary_csv(rep)

    def pictures(self, rep: dict[str, Any]) -> dict[int, str]:
        out: dict[int, str] = {}
        if self.picture is None:
            return out
        for w in rep.get("worst", []):
            if not w.get("role"):
                continue
            try:
                data = self.picture(int(w["id"]), str(w["role"]))
            except Exception:  # noqa: BLE001 - evidence may have been removed by retention
                data = None
            if data:
                out[int(w["id"])] = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        return out

    def html(self, rep: dict[str, Any], *, title: str = "") -> str:
        return render_html(rep, self.pictures(rep), title=title)

    def pdf(self, rep: dict[str, Any], out: Path, *, title: str = "") -> dict[str, Any]:
        return html_to_pdf(self.html(rep, title=title), out)

    @staticmethod
    def pdf_available() -> bool:
        return find_edge() is not None

    # ------------------------------------------------------------------ saved shift reports
    def write_shift_report(self, window: Window, *, now: dt.datetime | None = None) -> dict[str, Any]:
        """HTML + CSV (summary and results) + PDF (when possible) + JSON of one shift, all results of production."""
        cfg = self.config()
        f = Filters(window.start, window.end, flag="production")
        rep = self.report(window, f, now=now)
        day = window.day.isoformat() if window.day else window.start.astimezone(cfg.tz).date().isoformat()
        stem = window.shift.id if window.shift else "period"
        folder = self.folder / day
        title = f"Shift report - {window.shift.name if window.shift else window.label} {day}"
        html_text = self.html(rep, title=title)
        files: list[tuple[str, bytes | str]] = [
            ("html", html_text), ("csv", rep_summary_and_results(self, rep, f)),
            ("json", json.dumps({**rep, "title": title}, indent=1, default=str))]
        names = write_files(folder, stem, files)
        pdf_info: dict[str, Any] = {"ok": False, "error": "PDF switched off in the report settings."}
        if cfg.settings.get("pdf", True):
            pdf_info = html_to_pdf(html_text, folder / f"{stem}.pdf")
            if pdf_info.get("ok"):
                names.append(f"{stem}.pdf")
        extra = self._copy_extra(day, stem, names)
        info = {"day": day, "shift": stem, "files": names, "pdf": pdf_info, "extra": extra,
                "parts": rep["kpi"]["parts"], "ng": rep["kpi"]["ng"]}
        self.status["last_written"] = {**info, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        return info

    def _copy_extra(self, day: str, stem: str, names: list[str]) -> dict[str, Any] | None:
        folder = (self.config().settings.get("extra_folder") or "").strip()
        if not folder:
            return None
        dest = Path(folder) / self._station_id() / day
        try:
            dest.mkdir(parents=True, exist_ok=True)
            for n in names:
                shutil.copyfile(self.folder / day / n, dest / n)
            self.status["extra_error"] = None
            return {"ok": True, "folder": str(dest)}
        except OSError as exc:
            self.status["extra_error"] = {"error": f"Copy to {folder} failed: {exc}", "day": day, "shift": stem,
                                          "action": "Check that the folder exists and the station may write there; "
                                                    "the copy is retried."}
            return {"ok": False, "error": str(exc)}

    def _retry_extra(self) -> None:
        """Copy saved reports of the last 3 days that are missing in the extra folder (a share that was down)."""
        folder = (self.config().settings.get("extra_folder") or "").strip()
        if not folder:
            return
        for item in self.saved(limit=12):
            dest = Path(folder) / self._station_id() / item["day"]
            missing = [n for n in item["files"] if not (dest / n).exists()]
            if missing:
                self._copy_extra(item["day"], item["shift"], missing)

    def saved(self, limit: int = 200) -> list[dict[str, Any]]:
        out = []
        if not self.folder.exists():
            return out
        days = sorted((p for p in self.folder.iterdir() if p.is_dir() and _DAY.match(p.name)), reverse=True)
        cfg = self.config()
        order = {s.id: i for i, s in enumerate(cfg.shifts)}
        for d in days:
            stems: dict[str, list[str]] = {}
            for f in d.iterdir():
                if f.is_file() and _FILE.match(f.name):
                    stems.setdefault(f.stem, []).append(f.name)
            for stem in sorted(stems, key=lambda s: -order.get(s, -1)):
                summary: dict[str, Any] = {}
                j = d / f"{stem}.json"
                if j.exists():
                    try:
                        data = json.loads(j.read_text(encoding="utf-8"))
                        summary = {"parts": data["kpi"]["parts"], "ok": data["kpi"]["ok"], "ng": data["kpi"]["ng"],
                                   "yield_pct": data["kpi"]["yield_pct"], "label": data["period"]["label"],
                                   "title": data.get("title", "")}
                    except (OSError, ValueError, KeyError, TypeError):
                        summary = {}
                sh = cfg.shift(stem)
                out.append({"day": d.name, "shift": stem, "shift_name": sh.name if sh else stem,
                            "files": sorted(stems[stem], key=lambda n: ("html", "pdf", "csv", "json").index(n.rsplit(".", 1)[1])),
                            **summary})
                if len(out) >= limit:
                    return out
        return out

    def saved_file(self, day: str, name: str) -> Path | None:
        if not _DAY.match(day or "") or not _FILE.match(name or ""):
            return None
        path = (self.folder / day / name)
        try:
            path.resolve().relative_to(self.folder.resolve())
        except ValueError:
            return None
        return path if path.is_file() else None

    def prune(self, now: dt.datetime | None = None) -> list[str]:
        """Remove saved report days older than keep_days (the extra folder is never pruned)."""
        keep = int(self.config().settings.get("keep_days", 90))
        today = (now or dt.datetime.now(dt.timezone.utc)).astimezone(self.config().tz).date()
        removed = []
        if not self.folder.exists():
            return removed
        for d in self.folder.iterdir():
            if d.is_dir() and _DAY.match(d.name):
                try:
                    age = (today - dt.date.fromisoformat(d.name)).days
                except ValueError:
                    continue
                if age > keep:
                    shutil.rmtree(d, ignore_errors=True)
                    removed.append(d.name)
        return removed

    def due(self, now: dt.datetime) -> list[Window]:
        cfg = self.config()
        out = []
        for w in cfg.ended_between(now - CATCH_UP - GRACE, now - GRACE):
            day = w.day.isoformat() if w.day else ""
            if not (self.folder / day / f"{w.shift.id}.html").exists():
                out.append(w)
        return out

    def run_due(self, now: dt.datetime | None = None) -> list[dict[str, Any]]:
        """Write the report of every shift that ended (2 min grace) in the last 26 h and has none yet; prune."""
        now = now or dt.datetime.now(dt.timezone.utc)
        written = []
        with self._lock:
            if not self.config().settings.get("auto", True):
                return written
            for w in self.due(now):
                try:
                    written.append(self.write_shift_report(w, now=now))
                except Exception as exc:  # noqa: BLE001 - one failing report must not stop the writer
                    log.exception("shift report %s failed", w.label)
                    self.status["last_error"] = {"error": f"{w.label}: {exc}",
                                                 "at": now.isoformat(timespec="seconds")}
            self._retry_extra()
            self.prune(now)
        return written

    # ------------------------------------------------------------------ background writer
    def start(self) -> bool:
        if self.cache is None or os.environ.get("CLCV_REPORTS_AUTO", "1") == "0":
            return False                          # demo / test apps without the station database: nothing to write
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="clcv-shift-reports", daemon=True)
            self._thread.start()
            self.status["running"] = True
            return True

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=5)
        self.status["running"] = False

    def _loop(self) -> None:
        if self._stop.wait(20.0):                 # let the station finish starting
            return
        while not self._stop.is_set():
            try:
                self.sync(max_seconds=20.0)       # the first run fills the cache in steps
                self.run_due()
                self.status["last_tick"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            except Exception as exc:  # noqa: BLE001 - keep the writer alive
                log.exception("shift report writer")
                self.status["last_error"] = {"error": str(exc),
                                             "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            self._stop.wait(TICK_S)


def rep_summary_and_results(svc: ReportService, rep: dict[str, Any], f: Filters) -> str:
    """The CSV of a saved shift report: the summary, an empty line, then one row per result."""
    body = "".join(svc.results_csv(rep, f)).lstrip("\ufeff")
    return svc.summary_csv(rep) + "\r\n" + body
