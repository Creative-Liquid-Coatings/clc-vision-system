"""Station health: one green / yellow / red answer with the facts behind it (Health page, GET /api/health).

Every section is gathered on its own; a failing section shows its error instead of blanking the page.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import __version__
from . import PROCESS_STARTED

REPO = Path(__file__).resolve().parents[2]
_commit: list[str | None] = []
_cpu = {"wall": 0.0, "cpu": 0.0, "pct": None}
_cpu_lock = threading.Lock()


# ---------------------------------------------------------------- version
def git_commit() -> str | None:
    """Short commit of the running software (cached; None outside a git checkout)."""
    if _commit:
        return _commit[0]
    value = None
    try:
        out = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short=12", "HEAD"], capture_output=True,
                             text=True, timeout=5, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.returncode == 0 and out.stdout.strip():
            value = out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        value = None
    _commit.append(value)
    return value


# ---------------------------------------------------------------- process
def process_stats() -> dict[str, Any]:
    """CPU % of this process since the previous call (all cores = 100 %), memory, threads, uptime."""
    now = time.monotonic()
    t = os.times()
    cpu = t.user + t.system
    with _cpu_lock:
        if _cpu["wall"]:
            dw = now - _cpu["wall"]
            if dw >= 0.5:
                _cpu["pct"] = round(max(0.0, (cpu - _cpu["cpu"]) / dw / (os.cpu_count() or 1) * 100.0), 1)
                _cpu["wall"], _cpu["cpu"] = now, cpu
        else:
            _cpu["wall"], _cpu["cpu"] = now, cpu
        pct = _cpu["pct"]
    out: dict[str, Any] = {"pid": os.getpid(), "cpu_pct": pct, "cpu_seconds": round(cpu, 1),
                           "threads": threading.active_count(), "cores": os.cpu_count(),
                           "uptime_s": int(time.time() - PROCESS_STARTED),
                           "started": dt.datetime.fromtimestamp(PROCESS_STARTED).isoformat(timespec="seconds"),
                           "python": sys.version.split()[0]}
    out.update(_memory())
    return out


def _memory() -> dict[str, Any]:
    if sys.platform != "win32":
        try:
            import resource
            return {"memory_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)}
        except Exception:  # noqa: BLE001
            return {}
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                        ("PrivateUsage", ctypes.c_size_t)]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return {"memory_mb": round(pmc.WorkingSetSize / 1e6, 1), "private_mb": round(pmc.PrivateUsage / 1e6, 1),
                    "peak_mb": round(pmc.PeakWorkingSetSize / 1e6, 1)}
    except Exception:  # noqa: BLE001, S110 - memory figures are optional
        pass
    return {}


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))         # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == 259                      # STILL_ACTIVE
            return False
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def supervisor_state(data_dir: str | Path) -> dict[str, Any]:
    """The watchdog's own state file (logs/supervisor.json) plus whether it is running."""
    p = Path(data_dir) / "logs" / "supervisor.json"
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"supervised": False, "running": False,
                "text": "Not started by the watchdog (development start): it will not restart by itself."}
    st["running"] = pid_alive(int(st.get("pid") or 0))
    st["supervised"] = bool(st["running"] and int(st.get("server_pid") or 0) == os.getpid()) or st["running"]
    return st


# ---------------------------------------------------------------- data
def database_stats(data_dir: str | Path) -> dict[str, Any]:
    db = Path(data_dir) / "clcvision.db"
    size = sum(p.stat().st_size for p in (db, db.with_name(db.name + "-wal")) if p.is_file())
    out: dict[str, Any] = {"path": str(db), "mb": round(size / 1e6, 1)}
    if db.is_file():
        try:
            with contextlib.closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=2.0)) as c:
                out["results"] = int(c.execute("SELECT COUNT(*) FROM results").fetchone()[0])
                out["program_revisions"] = int(c.execute("SELECT COUNT(*) FROM programs").fetchone()[0])
                out["audit_entries"] = int(c.execute("SELECT COUNT(*) FROM audit").fetchone()[0])
                out["schema"] = int(c.execute("PRAGMA user_version").fetchone()[0])
        except sqlite3.Error as exc:
            out["error"] = str(exc)
    return out


def background_threads() -> list[dict[str, Any]]:
    names: dict[str, int] = {}
    for t in threading.enumerate():
        n = t.name
        if not n.startswith("clcv"):
            continue
        base = n.split("-")[0:3]
        key = "-".join(base) if n.startswith(("clcv-uvc", "clcv-held")) else n
        names[key] = names.get(key, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(names.items())]


# ---------------------------------------------------------------- the whole picture
def _section(errors: dict[str, str], name: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - see module docstring
        errors[name] = f"{type(exc).__name__}: {exc}"
        return None


def cameras_view(ctx: Any) -> list[dict[str, Any]]:
    from ..fleet import reconnect
    fleet = ctx.fleet
    hold_fn = getattr(fleet, "camera_hold_status", None)
    hold = hold_fn() if callable(hold_fn) else {}
    lost = reconnect.status(fleet)
    cams = {c.get("serial"): c for c in (fleet.cameras() or []) if isinstance(c, dict)}
    handles = getattr(fleet, "_handles", {})
    out = []
    for b in fleet.bindings() or []:
        serial = b.serial
        cam = cams.get(serial, {})
        h = hold.get(serial, {})
        lv = reconnect.liveness(handles.get(serial)) if isinstance(handles, dict) else {}
        t = lost.get(serial, {})
        timing = None
        handle = handles.get(serial) if isinstance(handles, dict) else None
        tfn = getattr(handle, "timing", None)
        if callable(tfn):
            with contextlib.suppress(Exception):
                timing = tfn()
        held = cam.get("held") if isinstance(cam.get("held"), dict) else None
        state = "open" if cam.get("open") else (h.get("state") or "closed")
        if t.get("state") == "lost" or h.get("state") == "failing":
            state = "lost"
        error = t.get("reason") or h.get("message") or (held or {}).get("message") or lv.get("error")
        out.append({"key": b.key, "role": b.role, "station": b.station, "serial": serial,
                    "name": cam.get("name") or serial, "driver": cam.get("driver_id"), "binding": b.state.value
                    if hasattr(b.state, "value") else str(b.state), "present": cam.get("present"),
                    "open": bool(cam.get("open")), "state": state, "keeper": h.get("state"),
                    "tries": h.get("attempts"), "fps": lv.get("fps") or (timing or {}).get("fps"),
                    "last_frame_age_s": lv.get("last_frame_age_s"), "error": error,
                    "action": h.get("action") or (held or {}).get("action"),
                    "losses": t.get("losses", 0), "down_total_s": t.get("down_total_s", 0.0),
                    "last_down_s": t.get("last_down_s"), "lost_since": t.get("lost_since"),
                    "driver_reconnects": lv.get("reconnects"),
                    "grab_ms": (timing or {}).get("avg_ms")})
    return out


def collect(ctx: Any, ops: Any, app: Any = None, *, detail: bool = True) -> dict[str, Any]:
    from ..web.routes._views import plc_view
    from . import logs
    from .backup import last_result, pending
    data_dir = ops.data_dir
    errors: dict[str, str] = {}
    problems: list[dict[str, str]] = []

    def problem(level: str, area: str, text: str, action: str = "") -> None:
        problems.append({"level": level, "area": area, "text": text, "action": action})

    route_errors = list(getattr(getattr(app, "state", None), "route_errors", []) or [])
    sup = _section(errors, "supervisor", lambda: supervisor_state(data_dir)) or {}
    proc = _section(errors, "process", process_stats) or {}
    out: dict[str, Any] = {
        "version": getattr(app, "version", None) or __version__, "commit": git_commit(),
        "station_id": getattr(getattr(ctx, "settings", None), "station_id", "station-1"),
        "time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "uptime_s": proc.get("uptime_s"),
        "supervisor": {k: sup.get(k) for k in ("supervised", "running", "pid", "restarts", "requested_restarts",
                                               "starts", "started_at", "last_exit", "last_restart", "text",
                                               "health_timeout_s")},
        "route_errors": route_errors,
    }
    disk = _section(errors, "disk", ops.disk.status) or {}
    out["disk"] = disk
    if disk.get("level") == "critical":
        problem("red", "Disk", disk.get("text", ""), disk.get("action", ""))
    elif disk.get("level") == "warn":
        problem("yellow", "Disk", disk.get("text", ""), disk.get("action", ""))
    if route_errors:
        problem("yellow", "Software", f"{len(route_errors)} page module(s) failed to load: "
                + ", ".join(e.get("module", "?") for e in route_errors), "Restart; if it repeats, call engineering.")
    rs = sup.get("recent_restarts") or []
    day_ago = time.time() - 86400
    unexpected = [r for r in rs if isinstance(r, dict) and float(r.get("at_epoch") or 0) > day_ago
                  and not r.get("requested")]
    if unexpected:
        problem("yellow", "Restarts", f"The watchdog restarted the server {len(unexpected)} time(s) in the last "
                f"24 h (last: {unexpected[-1].get('reason')}).", "See the last errors below and logs\\supervisor.log.")
    if not detail:
        # QA3: the short answer (monitoring) said green while the bound camera was lost: add the cheap station facts
        st = _section(errors, "station", lambda: ctx.station.status()) or {}
        if st.get("state") == "FAULT":
            problem("red", "Station", "The station is in FAULT.", "Open Diagnostics for the fault and its action.")
        for reason in st.get("not_ready_reasons") or []:
            try:
                code = int(reason.get("code") or 0)
            except (TypeError, ValueError):
                code = 0
            if 2000 <= code < 3000:                 # camera reasons (lost, not bound, wrong model)
                problem("yellow", "Camera", str(reason.get("text") or "Camera not ready."), str(reason.get("action") or ""))
        out["level"] = _level(problems)
        out["problems"] = problems
        return out
    out["process"] = proc
    st = _section(errors, "station", lambda: ctx.station.status()) or {}
    out["station"] = {"state": st.get("state"), "mode": st.get("mode"), "ready": st.get("ready"),
                      "busy": st.get("busy"), "reasons": [{"code": r.get("code"), "text": r.get("text"),
                                                           "action": r.get("action")}
                                                          for r in st.get("not_ready_reasons") or []]}
    if st.get("state") == "FAULT":
        problem("red", "Station", "The station is in FAULT.", "Open Diagnostics for the fault and its action.")
    cams = _section(errors, "cameras", lambda: cameras_view(ctx)) or []
    out["cameras"] = cams
    for c in cams:
        if c["state"] == "lost":
            since = c.get("lost_since")
            long_lost = since is not None and time.time() - float(since) > 60
            why = reconnect_words(c.get("error"))
            problem("red" if long_lost else "yellow", "Camera",
                    f"{c['name']} ({c['role']}) is not working: {why}.",
                    c.get("action") or lost_action(c.get("error")))
    plc = _section(errors, "plc", lambda: plc_view(ctx.plc.snapshot()))
    out["plc"] = ({k: plc.get(k) for k in ("connection", "heartbeat", "owner", "fault", "online", "mode")}
                  if isinstance(plc, dict) else None)
    out["retention"] = {"settings": ops.settings().to_dict(), "last": ops.janitor.last or None,
                        "next_at": _iso(ops.janitor.next_at), "running": ops.janitor.running}
    pics = _section(errors, "pictures", ops.picture_stats) or {}
    out["pictures"] = pics
    out["database"] = _section(errors, "database", lambda: database_stats(data_dir))
    out["backup"] = {**ops.backup_state(), "pending_restore": pending(data_dir), "last_restore": last_result(data_dir)}
    lb = out["backup"].get("last") or {}
    if lb and not lb.get("ok"):
        problem("yellow", "Backup", f"The last backup failed: {lb.get('error')}", "Check the backup folder; retry.")
    elif ops.settings().backup_daily:
        age = _age_h(lb.get("at")) if lb else None
        if age is None or age > 36:
            problem("yellow", "Backup", "No backup in the last 36 hours." if lb else "No backup made yet.",
                    "Press 'Back up now' (Health page, engineer).")
    lr = out["backup"].get("last_restore") or {}
    if lr and not lr.get("ok") and _age_h(lr.get("applied_at")) is not None and _age_h(lr.get("applied_at")) < 48:
        problem("yellow", "Restore", f"The last restore failed: {lr.get('error')}", "The station kept its setup.")
    out["errors_log"] = logs.recent_errors(data_dir, 20)
    out["crash_dumps"] = logs.crash_dumps(data_dir)
    hour_ago = (dt.datetime.now() - dt.timedelta(hours=1)).isoformat(timespec="seconds")
    recent_err = [e for e in out["errors_log"] if e.get("level") in ("ERROR", "CRITICAL") and e.get("time", "") >= hour_ago
                  and not _noise(e)]
    if recent_err:
        problem("yellow", "Errors", f"{len(recent_err)} error(s) in the log in the last hour (newest: "
                f"{recent_err[0]['message'][:120]}).", "Read the last errors below.")
    jobs: list[dict[str, Any]] = background_threads()
    with contextlib.suppress(Exception):
        from ..inspect import get_jobs
        running = [j for j in get_jobs(ctx).list(limit=30) if j.get("state") in ("queued", "running")]
        jobs.append({"name": "inspect jobs running", "count": len(running)})
    out["jobs"] = jobs
    out["errors"] = errors
    out["level"] = _level(problems)
    out["problems"] = problems
    return out


def reconnect_words(error: Any) -> str:
    from ..fleet.reconnect import plain_reason
    return plain_reason(error) if error else "reconnecting"


def lost_action(error: Any) -> str:
    from ..fleet.reconnect import lost_action as action
    return action(error)


# "GET ", "POST", "HEAD", "PUT ", "OPTI" as the Modbus server prints them: a web client knocked on the PLC port
_HTTP_ON_MODBUS = ("0x47 0x45 0x54 0x20", "0x50 0x4f 0x53 0x54", "0x48 0x45 0x41 0x44", "0x50 0x55 0x54 0x20",
                   "0x4f 0x50 0x54 0x49")


def _noise(e: dict[str, Any]) -> bool:
    """Windows asyncio reports a browser that closed its connection as an ERROR; it is listed, not alarmed on.
    The same for a web request that reached the station's Modbus (PLC) port: the Modbus server logs it as "Invalid
    Modbus protocol id" with the HTTP bytes; it is not a PLC or station fault (QA3: Health turned yellow)."""
    msg = str(e.get("message") or "")
    if e.get("logger") == "asyncio" and ("_call_connection_lost" in msg or "ConnectionResetError" in msg):
        return True
    low = msg.lower()
    return "invalid modbus protocol id" in low and any(h in low for h in _HTTP_ON_MODBUS)


def _level(problems: list[dict[str, str]]) -> str:
    if any(p["level"] == "red" for p in problems):
        return "red"
    return "yellow" if problems else "green"


def _iso(epoch: float | None) -> str | None:
    return dt.datetime.fromtimestamp(epoch).isoformat(timespec="seconds") if epoch else None


def _age_h(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        t = dt.datetime.fromisoformat(iso)
    except ValueError:
        return None
    if t.tzinfo is not None:
        t = t.astimezone().replace(tzinfo=None)
    return (dt.datetime.now() - t).total_seconds() / 3600.0
