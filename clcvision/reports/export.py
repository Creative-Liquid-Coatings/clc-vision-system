"""Exports: CSV (one row per result with its tool values; the summary), the printable HTML report and the PDF.

The printable report is one self-contained HTML file (styles and pictures inside), so the same file is what the
browser prints, what the automatic shift report keeps on disk and what headless Edge turns into a PDF. Its colours come
from the shared theme (base.css, light theme) and reports.css, read from the web folder when the report is written.

PDF: "msedge --headless --print-to-pdf" with a throw-away profile folder and a time limit; without Edge (or when it
fails) the caller falls back to the browser's "Print -> Save as PDF". No new Python packages.
"""
from __future__ import annotations

import csv
import datetime as dt
import html
import io
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from .data import Filters
from .shifts import ShiftConfig

WEB = Path(__file__).resolve().parents[1] / "web"
EDGE_PATHS = (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
PDF_TIMEOUT_S = 60.0


def csv_cell(value: Any) -> Any:
    """Neutralise spreadsheet formulas in text cells (CSV injection): tool names are user-authored."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _num(v: Any, digits: int = 4) -> Any:
    if v is None:
        return ""
    if isinstance(v, float):
        return round(v, digits)
    return v


def _local(ts: str, tz: dt.tzinfo) -> str:
    try:
        return dt.datetime.fromisoformat(ts).astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return ts or ""


# ===================================================================================== CSV
def results_csv(report: dict[str, Any], source: Any, f: Filters, cfg: ShiftConfig, progs: Any) -> Iterator[str]:
    """One row per result of the period, oldest first, with every measured value as a column (streamed)."""
    tz = cfg.tz
    vals = report["values"]
    one = len({(v["program"], v["revision"]) for v in vals}) <= 1
    cols = [(v["program"], v["revision"], v["tool_id"], v["key"]) for v in vals]
    col_index = {c: i for i, c in enumerate(cols)}
    heads = []
    for v in vals:
        name = f"{v['tool_no']} {v['tool_name']}: {v['key']}" + (f" [{v['unit']}]" if v["unit"] else "")
        heads.append(name if one else f"No.{v['program']:03d} r{v['revision']} {name}")
    from .build import cause_of_row
    lookup = {c["key"]: c["cause"] for c in report["pareto"]}

    def cause(r: Any) -> str:
        return cause_of_row(progs, r, lookup)

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")

    def flush() -> str:
        out = buf.getvalue()
        buf.seek(0)
        buf.truncate()
        return out

    # lane LABEL: what the label readers read, as a last column (only when the period has label reads)
    labels = source.label_texts(f) if hasattr(source, "label_texts") else {}
    w.writerow(["inspection_id", "time_local", "time_utc", "program", "revision", "judgement", "ok", "first_fail",
                "reason_code", "cause", "cycle_ms", *[csv_cell(h) for h in heads], *(["label_text"] if labels else [])])
    yield "\ufeff" + flush()
    from ..model.status import TotalStatus
    values_iter = iter(source.values_by_result(f))
    pending = next(values_iter, None)
    for i, r in enumerate(source.rows(f)):
        row_vals: list[Any] = [""] * len(cols)
        while pending is not None and pending[0] < r.id:
            pending = next(values_iter, None)
        while pending is not None and pending[0] == r.id:
            k = col_index.get((pending[1], pending[2], pending[3], pending[4]))
            if k is not None:
                row_vals[k] = _num(pending[5], 6)
            pending = next(values_iter, None)
        name = TotalStatus(r.total).name if r.total in TotalStatus._value2member_map_ else str(r.total)
        w.writerow([r.id, _local(r.ts, tz), r.ts, r.program, r.revision, name, int(r.total in (1, 7)),
                    csv_cell(r.first_fail or ""), "" if r.reason is None else r.reason, csv_cell(cause(r)),
                    _num(r.cycle_ms, 1), *row_vals, *([csv_cell(labels.get(r.id, ""))] if labels else [])])
        if i % 2000 == 1999:
            yield flush()
    yield flush()


def summary_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    k, p, c = report["kpi"], report["period"], report["cycle"]
    fl = report["filters"]
    w.writerow(["Report", "Creative Liquid Coatings Vision System - inspection report"])
    w.writerow(["Station", report.get("station_id", "")])
    w.writerow(["Period", csv_cell(p["label"])])
    w.writerow(["From", p["start_local"]])
    w.writerow(["To", p["end_local"]])
    w.writerow(["Time zone", report.get("timezone", "")])
    w.writerow(["Results", fl["flag_label"]])
    w.writerow(["Program", "all" if fl["program"] is None else fl["program"]])
    w.writerow(["Revision", "all" if fl["revision"] is None else fl["revision"]])
    w.writerow(["Camera", fl["camera"] or "all"])
    w.writerow(["Generated", report["generated_local"]])
    w.writerow([])
    w.writerow(["Parts", "OK", "NG", "Yield %", "NG rate %", "Cycle mean ms", "Cycle p95 ms", "Cycle max ms"])
    w.writerow([k["parts"], k["ok"], k["ng"], _num(k["yield_pct"], 2), _num(k["ng_rate_pct"], 2), _num(c["mean"], 1),
                _num(c["p95"], 1), _num(c["max"], 1)])
    w.writerow([])
    w.writerow(["NG causes"])
    w.writerow(["Rank", "Cause", "Program", "Revision", "Tool", "Count", "%", "Cumulative %", "Example inspection"])
    for i, g in enumerate(report["pareto"], 1):
        w.writerow([i, csv_cell(g["cause"]), g["program"], g["revision"], csv_cell(g["tool_id"] or ""), g["count"],
                    _num(g["pct"], 2), _num(g["cum_pct"], 2), g["example_id"]])
    w.writerow([])
    w.writerow(["Measured values"])
    w.writerow(["Program", "Revision", "Tool", "Tool name", "Value", "Unit", "Lower limit", "Upper limit", "n", "Mean",
                "Sigma", "Min", "Max", "Cp", "Cpk", "Band", "Note", "NG"])
    for v in report["values"]:
        w.writerow([v["program"], v["revision"], v["tool_no"] or v["tool_id"], csv_cell(v["tool_name"]), csv_cell(v["key"]),
                    v["unit"], _num(v["lo"], 6), _num(v["hi"], 6), v["n"], _num(v["mean"], 6), _num(v["sigma"], 6),
                    _num(v["min"], 6), _num(v["max"], 6), _num(v["cp"], 3), _num(v["cpk"], 3), v["band"], v["note"],
                    v["ng"]])
    w.writerow([])
    w.writerow(["Hourly"])
    w.writerow(["Hour (local)", "Day", "Parts", "OK", "NG", "NG rate %"])
    for h in report["hourly"]:
        w.writerow([h["label"], h["day"], h["parts"], h["ok"], h["ng"], _num(h["ng_rate_pct"], 2)])
    return "\ufeff" + buf.getvalue()


# ===================================================================================== HTML
def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def fmt(v: Any, d: int = 2) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.0f}" if abs(v) >= 1000 else f"{v:.{d}f}"
    return str(v)


def _css() -> str:
    parts = []
    for name in ("base.css", "reports.css"):
        p = WEB / "static" / "css" / name
        try:
            parts.append(p.read_text(encoding="utf-8"))
        except OSError:
            pass
    return "\n".join(parts)


def pareto_svg(causes: list[dict[str, Any]], width: int = 560, height: int = 230, top: int = 10) -> str:
    items = causes[:top]
    if not items:
        return '<div class="rp-none">No NG in this period.</div>'
    left, right, bottom, topm = 36, 40, 74, 12
    pw, ph = width - left - right, height - topm - bottom
    mx = max(g["count"] for g in items)
    bw = pw / len(items)
    out = [f'<svg class="rp-chart" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
           f'aria-label="NG causes, largest first">']
    for i in range(5):
        y = topm + ph * i / 4
        out.append(f'<line class="rp-grid" x1="{left}" x2="{left + pw}" y1="{y:.1f}" y2="{y:.1f}"/>')
        out.append(f'<text class="rp-axis" x="{left - 4}" y="{y + 4:.1f}" text-anchor="end">{round(mx * (4 - i) / 4)}</text>')
        out.append(f'<text class="rp-axis" x="{left + pw + 4}" y="{y + 4:.1f}">{100 - 25 * i}%</text>')
    pts = []
    for i, g in enumerate(items):
        h = ph * g["count"] / mx
        x = left + i * bw
        out.append(f'<rect class="rp-bar-ng" x="{x + bw * 0.15:.1f}" y="{topm + ph - h:.1f}" width="{bw * 0.7:.1f}" '
                   f'height="{h:.1f}"><title>{_e(g["cause"])}: {g["count"]}</title></rect>')
        out.append(f'<text class="rp-val" x="{x + bw / 2:.1f}" y="{topm + ph - h - 3:.1f}" text-anchor="middle">{g["count"]}</text>')
        label = (g["tool_no"] or g["label"])[:14]
        out.append(f'<text class="rp-axis" transform="translate({x + bw / 2:.1f},{topm + ph + 10}) rotate(35)">{_e(label)}</text>')
        pts.append(f"{x + bw / 2:.1f},{topm + ph * (1 - g['cum_pct'] / 100):.1f}")
    out.append(f'<polyline class="rp-cum" points="{" ".join(pts)}"/>')
    out.append("</svg>")
    return "".join(out)


def hourly_svg(hours: list[dict[str, Any]], width: int = 560, height: int = 230) -> str:
    if not hours or not any(h["parts"] for h in hours):
        return '<div class="rp-none">No parts in this period.</div>'
    left, right, bottom, topm = 40, 40, 34, 12
    pw, ph = width - left - right, height - topm - bottom
    mx = max(1, max(h["parts"] for h in hours))
    bw = pw / len(hours)
    out = [f'<svg class="rp-chart" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
           f'aria-label="Parts per hour: OK green, NG red, NG rate line">']
    for i in range(5):
        y = topm + ph * i / 4
        out.append(f'<line class="rp-grid" x1="{left}" x2="{left + pw}" y1="{y:.1f}" y2="{y:.1f}"/>')
        out.append(f'<text class="rp-axis" x="{left - 4}" y="{y + 4:.1f}" text-anchor="end">{round(mx * (4 - i) / 4)}</text>')
    rate_max = max([h["ng_rate_pct"] or 0 for h in hours] + [5.0])
    out.append(f'<text class="rp-axis" x="{left + pw + 4}" y="{topm + 4}">{rate_max:.0f}%</text>')
    pts = []
    step = max(1, len(hours) // 12)
    for i, h in enumerate(hours):
        x = left + i * bw
        hok, hng = ph * h["ok"] / mx, ph * h["ng"] / mx
        out.append(f'<rect class="rp-bar-ok" x="{x + bw * 0.12:.1f}" y="{topm + ph - hok:.1f}" width="{bw * 0.76:.1f}" '
                   f'height="{hok:.1f}"><title>{_e(h["label"])}: {h["ok"]} OK</title></rect>')
        if hng:
            out.append(f'<rect class="rp-bar-ng" x="{x + bw * 0.12:.1f}" y="{topm + ph - hok - hng:.1f}" '
                       f'width="{bw * 0.76:.1f}" height="{hng:.1f}"><title>{_e(h["label"])}: {h["ng"]} NG</title></rect>')
        if h["ng_rate_pct"] is not None:
            pts.append(f"{x + bw / 2:.1f},{topm + ph * (1 - h['ng_rate_pct'] / rate_max):.1f}")
        if i % step == 0:
            out.append(f'<text class="rp-axis" x="{x + bw / 2:.1f}" y="{topm + ph + 14}" text-anchor="middle">{_e(h["label"])}</text>')
    if len(pts) > 1:
        out.append(f'<polyline class="rp-rate" points="{" ".join(pts)}"/>')
    out.append("</svg>")
    return "".join(out)


def render_html(report: dict[str, Any], pictures: dict[int, str] | None = None, *, title: str = "") -> str:
    """The printable report (one self-contained HTML file). pictures: result id -> data URI of its thumbnail."""
    k, p, c, fl = report["kpi"], report["period"], report["cycle"], report["filters"]
    pictures = pictures or {}
    title = title or f"Inspection report - {p['label']}"
    flt = [fl["flag_label"], "all programs" if fl["program"] is None else f"No.{int(fl['program']):03d}"
           + ("" if fl["revision"] is None else f" rev {fl['revision']}"), "all cameras" if not fl["camera"] else
           f"camera {fl['camera']}"]
    tiles = [("Parts", fmt(k["parts"]), ""), ("OK", fmt(k["ok"]), "ok"), ("NG", fmt(k["ng"]), "ng" if k["ng"] else ""),
             ("Yield", fmt(k["yield_pct"], 1) + (" %" if k["yield_pct"] is not None else ""), ""),
             ("NG rate", fmt(k["ng_rate_pct"], 2) + (" %" if k["ng_rate_pct"] is not None else ""), ""),
             ("Cycle time mean", f"{fmt(c['mean'], 0)} ms", "")]
    split = ", ".join(f"{n.replace('_', ' ').lower()} {v}" for n, v in sorted(k["ng_split"].items()))
    rows = []
    for i, g in enumerate(report["pareto"][:15], 1):
        rows.append(f"<tr><td class='num'>{i}</td><td>{_e(g['cause'])}</td><td>No.{g['program']:03d} r{g['revision']}</td>"
                    f"<td class='num'>{g['count']}</td><td class='num'>{g['pct']:.1f}</td><td class='num'>{g['cum_pct']:.1f}</td></tr>")
    pareto_table = ("<table class='t rp-table'><thead><tr><th class='num'>#</th><th>Cause</th><th>Program</th>"
                    "<th class='num'>Count</th><th class='num'>%</th><th class='num'>Cum. %</th></tr></thead><tbody>"
                    + "".join(rows) + "</tbody></table>") if rows else ""
    vrows = []
    for v in report["values"]:
        if not v["limited"]:
            continue
        lim = (f"{fmt(v['lo'], 3)} .. {fmt(v['hi'], 3)}" if v["lo"] is not None and v["hi"] is not None else
               (f">= {fmt(v['lo'], 3)}" if v["lo"] is not None else f"<= {fmt(v['hi'], 3)}"))
        cpk = fmt(v["cpk"]) if v["cpk"] is not None else _e(v["note"] or "-")
        vrows.append(f"<tr><td>No.{v['program']:03d} r{v['revision']}</td><td>{_e(v['tool_no'])} {_e(v['tool_name'])}</td>"
                     f"<td>{_e(v['key'])}</td><td class='num'>{lim} {_e(v['unit'])}</td><td class='num'>{v['n']}</td>"
                     f"<td class='num'>{fmt(v['mean'], 4)}</td><td class='num'>{fmt(v['sigma'], 4)}</td>"
                     f"<td class='num'>{fmt(v['min'], 4)}</td><td class='num'>{fmt(v['max'], 4)}</td>"
                     f"<td class='num'>{fmt(v['cp'])}</td><td class='num rp-cpk rp-band-{v['band']}'>{cpk}"
                     f"{' (one-sided)' if v['sided'] in ('lower', 'upper') and v['cpk'] is not None else ''}</td>"
                     f"<td class='num'>{v['ng']}</td></tr>")
    values_table = ("<table class='t rp-table'><thead><tr><th>Program</th><th>Tool</th><th>Value</th><th class='num'>Limits</th>"
                    "<th class='num'>n</th><th class='num'>Mean</th><th class='num'>Sigma</th><th class='num'>Min</th>"
                    "<th class='num'>Max</th><th class='num'>Cp</th><th class='num'>Cpk</th><th class='num'>NG</th>"
                    "</tr></thead><tbody>" + "".join(vrows) + "</tbody></table>") if vrows else \
        "<div class='rp-none'>No measured values with limits in this period.</div>"
    pics = []
    for w in report["worst"]:
        src = pictures.get(w["id"])
        img = f"<img src='{src}' alt='Inspection {w['id']}'>" if src else "<div class='rp-noimg'>picture not kept</div>"
        pics.append(f"<figure class='rp-pic'>{img}<figcaption><b>#{w['id']}</b> {_e(_short_time(w['ts'], report))}"
                    f"<br>{_e(w['cause'])}{('<br>' + _e(w['detail'])) if w['detail'] else ''}</figcaption></figure>")
    progs = "".join(f"<tr><td>No.{x['program']:03d} r{x['revision']}</td><td>{_e(x['name'])}</td><td class='num'>{x['parts']}</td>"
                    f"<td class='num'>{x['ok']}</td><td class='num'>{x['ng']}</td><td class='num'>{fmt(x['yield_pct'], 1)}</td></tr>"
                    for x in report["programs"])
    return f"""<!doctype html>
<html lang="en" data-theme="light"><head><meta charset="utf-8"><title>{_e(title)}</title><link rel="icon" href="data:,">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{_css()}</style></head>
<body class="rp-doc">
<header class="rp-doc-head"><div><div class="rp-brand">Creative Liquid Coatings Vision System</div>
<h1>{_e(title)}</h1>
<div class="muted small">Station {_e(report.get('station_id', ''))} - {_e(p['start_local'].replace('T', ' '))} to
{_e(p['end_local'].replace('T', ' '))} ({_e(report.get('timezone', ''))}, {p['hours']:g} h) - {_e(', '.join(flt))} -
generated {_e(report['generated_local'])}</div></div></header>
<section class="rp-kpis">{''.join(f"<div class='rp-kpi {cls}'><small>{_e(n)}</small><b>{_e(v)}</b></div>" for n, v, cls in tiles)}</section>
<div class="small muted">Cycle time: mean {fmt(c['mean'], 0)} ms, p95 {fmt(c['p95'], 0)} ms, max {fmt(c['max'], 0)} ms ({c['n']} results).</div>
{f"<div class='small muted'>NG split: {_e(split)}</div>" if split else ""}
<section class="rp-two"><div class="rp-block"><h2>NG causes</h2>{pareto_svg(report['pareto'])}</div>
<div class="rp-block"><h2>Parts per hour</h2>{hourly_svg(report['hourly'])}</div></section>
{f"<section class='rp-block'>{pareto_table}</section>" if pareto_table else ""}
<section class="rp-block"><h2>Measured values (Cp / Cpk; fewer than {report.get('min_n', 25)} values: not enough data)</h2>{values_table}</section>
{f"<section class='rp-block'><h2>Programs</h2><table class='t rp-table'><thead><tr><th>Program</th><th>Name</th><th class='num'>Parts</th><th class='num'>OK</th><th class='num'>NG</th><th class='num'>Yield %</th></tr></thead><tbody>{progs}</tbody></table></section>" if progs else ""}
{f"<section class='rp-block'><h2>Worst NG pictures</h2><div class='rp-pics'>{''.join(pics)}</div></section>" if pics else ""}
<footer class="rp-doc-foot small muted">Cp / Cpk use the program revision's limits and the sample sigma. Colours:
Cpk below 1.00 red, 1.00 to 1.33 yellow, 1.33 and above green. NG counts every judgement that is not OK.</footer>
</body></html>"""


def _short_time(ts: str, report: dict[str, Any]) -> str:
    try:
        from .tz import get_tz
        tzname = report.get("timezone") or ""
        tz = get_tz(tzname) if "/" in tzname or tzname in ("UTC",) else get_tz(None)
        return dt.datetime.fromisoformat(ts).astimezone(tz).strftime("%m-%d %H:%M:%S")
    except Exception:  # noqa: BLE001
        return ts


# ===================================================================================== PDF
def find_edge() -> str | None:
    override = os.environ.get("CLCV_EDGE_PATH")
    if override:
        return override if Path(override).exists() else None
    for p in EDGE_PATHS:
        if Path(p).exists():
            return p
    return shutil.which("msedge")


def html_to_pdf(html_text: str, out_path: Path, *, timeout_s: float = PDF_TIMEOUT_S) -> dict[str, Any]:
    """Print the HTML to a PDF with headless Edge. Returns {ok, path|error, seconds}; never raises for Edge trouble."""
    edge = find_edge()
    if edge is None:
        return {"ok": False, "error": "The browser for PDF printing (Microsoft Edge) is not installed.",
                "action": "Open the printable report and use Print -> Save as PDF."}
    t0 = time.perf_counter()
    work = Path(tempfile.mkdtemp(prefix="clcv-pdf-"))
    try:
        src = work / "report.html"
        src.write_text(html_text, encoding="utf-8")
        tmp_pdf = work / "report.pdf"
        cmd = [edge, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
               "--disable-extensions", "--disable-sync", "--no-pdf-header-footer", f"--user-data-dir={work / 'profile'}",
               f"--print-to-pdf={tmp_pdf}", "--virtual-time-budget=5000", src.as_uri()]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
            return {"ok": False, "error": f"PDF printing took longer than {timeout_s:.0f} s and was stopped.",
                    "action": "Open the printable report and use Print -> Save as PDF.",
                    "seconds": round(time.perf_counter() - t0, 1)}
        deadline = time.monotonic() + 3
        while not (tmp_pdf.exists() and tmp_pdf.stat().st_size > 0) and time.monotonic() < deadline:
            time.sleep(0.1)
        if not tmp_pdf.exists() or tmp_pdf.stat().st_size == 0 or tmp_pdf.read_bytes()[:5] != b"%PDF-":
            return {"ok": False, "error": "The browser did not produce a PDF.",
                    "action": "Open the printable report and use Print -> Save as PDF.",
                    "seconds": round(time.perf_counter() - t0, 1)}
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(tmp_pdf, out_path)
        return {"ok": True, "path": str(out_path), "bytes": out_path.stat().st_size,
                "seconds": round(time.perf_counter() - t0, 1)}
    except OSError as exc:
        return {"ok": False, "error": f"PDF printing failed: {exc}",
                "action": "Open the printable report and use Print -> Save as PDF."}
    finally:
        for _ in range(10):                      # Edge child processes may hold the profile for a moment
            try:
                shutil.rmtree(work)
                break
            except OSError:
                time.sleep(0.3)


def _kill_tree(pid: int) -> None:
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


def write_files(folder: Path, stem: str, files: Iterable[tuple[str, bytes | str]]) -> list[str]:
    """Write report files atomically (temp + rename). Returns the written names."""
    folder.mkdir(parents=True, exist_ok=True)
    names = []
    for ext, data in files:
        path = folder / f"{stem}.{ext}"
        tmp = folder / f".{stem}.{ext}.tmp"
        if isinstance(data, str):
            tmp.write_text(data, encoding="utf-8", newline="")
        else:
            tmp.write_bytes(data)
        os.replace(tmp, path)
        names.append(path.name)
    return names


PictureFn = Callable[[int, str], "bytes | None"]
