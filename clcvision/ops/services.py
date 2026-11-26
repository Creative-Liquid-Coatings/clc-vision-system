"""OpsServices: the disk guard, the picture janitor, backups and the daily backup timer of one data folder."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from . import backup as backup_mod
from . import data_dir_of
from . import settings as ops_settings
from .disk import DiskGuard
from .janitor import RetentionJanitor, picture_stats

log = logging.getLogger(__name__)


class OpsServices:
    PICTURE_CACHE_S = 300.0
    TIMER_S = 30.0

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.data_dir = data_dir_of(ctx)
        self.disk = DiskGuard(self.data_dir, settings_fn=self.settings)
        self.janitor = RetentionJanitor(self.data_dir, self._classify, audit=getattr(ctx, "audit", None),
                                        busy=self._busy, settings_fn=self.settings)
        self._stop = threading.Event()
        self._timer: threading.Thread | None = None
        self._backup_lock = threading.Lock()
        self._pics: tuple[float, dict[str, Any]] | None = None
        self._pics_lock = threading.Lock()
        self.server: Any = None                  # the uvicorn server when started by clcvision.ops.serve
        self.restart_requested: str | None = None
        self.restart_by: str | None = None       # "watchdog" (exit 3) or "itself" (no watchdog: a new server process)
        self.started = False

    # ------------------------------------------------------------------ settings
    def settings(self) -> ops_settings.OpsSettings:
        return ops_settings.load(self.data_dir)

    def update_settings(self, changes: dict[str, Any], user: str) -> ops_settings.OpsSettings:
        old = self.settings()
        new = ops_settings.validate(changes, base=old)
        diff = {k: [getattr(old, k), getattr(new, k)] for k in new.to_dict() if getattr(old, k) != getattr(new, k)}
        if diff:
            self._audit("ops.settings", user, {"changes": diff})
            ops_settings.save(self.data_dir, new)
            self.disk.status(fresh=True)
        return new

    # ------------------------------------------------------------------ helpers
    def _audit(self, event: str, user: str, details: dict[str, Any]) -> None:
        audit = getattr(self.ctx, "audit", None)
        if audit is None:
            return
        try:
            audit.log(event, user, details)
        except Exception:
            log.exception("audit %s failed", event)
            raise

    def _busy(self) -> bool:
        station = getattr(self.ctx, "station", None)
        busy = getattr(station, "_busy", None)
        if isinstance(busy, bool):
            return busy
        return False

    def _classify(self, ids: list[int]) -> dict[int, tuple[int, bool]]:
        """inspection id -> (total code, challenge) read-only from the station database."""
        store = getattr(getattr(self.ctx, "station", None), "_store", None)
        fn = getattr(store, "result_classes", None)
        if callable(fn):
            return fn(ids)
        db = self.data_dir / "clcvision.db"
        out: dict[int, tuple[int, bool]] = {}
        if not db.is_file():
            return out
        with contextlib.closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)) as c:
            for start in range(0, len(ids), 500):
                chunk = [int(i) for i in ids[start:start + 500]]
                q = f"SELECT id, total, challenge_part FROM results WHERE id IN ({','.join('?' * len(chunk))})"
                for rid, total, ch in c.execute(q, chunk):
                    out[int(rid)] = (int(total), bool(ch))
        return out

    def picture_stats(self) -> dict[str, Any]:
        with self._pics_lock:
            if self._pics is not None and time.monotonic() - self._pics[0] < self.PICTURE_CACHE_S:
                return dict(self._pics[1])
        st = picture_stats(self.data_dir)
        with self._pics_lock:
            self._pics = (time.monotonic(), st)
        return dict(st)

    def station_id(self) -> str:
        return str(getattr(getattr(self.ctx, "settings", None), "station_id", "station-1") or "station-1")

    # ------------------------------------------------------------------ retention
    def run_janitor(self, user: str) -> dict[str, Any]:
        summary = self.janitor.run_once("manual", user=user)     # audited as the person who pressed it
        with self._pics_lock:
            self._pics = None
        if not summary.get("removed_results"):
            with contextlib.suppress(Exception):
                self._audit("evidence.retention", user, {**summary, "note": "manual run, nothing to remove"})
        return summary

    # ------------------------------------------------------------------ backups
    def _state_path(self) -> Path:
        return self.data_dir / "ops" / "backup-state.json"

    def backup_state(self) -> dict[str, Any]:
        try:
            st = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        s = self.settings()
        st["daily"] = {"enabled": s.backup_daily, "time": s.backup_time, "keep": s.backup_keep,
                       "extra_dir": s.backup_extra_dir or None, "next": self._next_daily(s)}
        return st

    def _save_state(self, st: dict[str, Any]) -> None:
        p = self._state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        keep = {k: v for k, v in st.items() if k != "daily"}
        p.write_text(json.dumps(keep, indent=1), encoding="utf-8")

    def _next_daily(self, s: ops_settings.OpsSettings) -> str | None:
        if not s.backup_daily:
            return None
        hh, mm = (int(x) for x in s.backup_time.split(":"))
        now = dt.datetime.now()
        at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        try:
            st = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        if st.get("last_daily") == now.date().isoformat():
            at += dt.timedelta(days=1)          # done today: tomorrow; not done and past the time: due now
        return at.isoformat(timespec="minutes")

    def make_backup(self, user: str, *, reason: str = "manual", include: list[str] | None = None) -> dict[str, Any]:
        s = self.settings()
        cats = list(include) if include else list(backup_mod.DEFAULT)
        if include is None:
            if s.backup_results:
                cats.append("results")
            if s.backup_library:
                cats.append("library")
        if not self._backup_lock.acquire(blocking=False):
            from ..runtime.services import ServiceError
            raise ServiceError("backup_busy", "A backup is already running.", "Wait a moment and refresh.")
        st = self.backup_state()
        try:
            summary = backup_mod.create_backup(self.data_dir, reason=reason, user=user, station=self.station_id(),
                                               include=cats, keep=s.backup_keep, extra_dir=s.backup_extra_dir or None)
            st["last"] = {"ok": True, "at": dt.datetime.now().isoformat(timespec="seconds"), "name": summary["name"],
                          "bytes": summary["bytes"], "files": summary["files"], "reason": reason, "user": user,
                          "extra_error": summary.get("extra_error")}
            if reason == "daily":
                st["last_daily"] = dt.date.today().isoformat()
            self._save_state(st)
            with contextlib.suppress(Exception):
                self._audit("ops.backup", user, {k: summary.get(k) for k in ("name", "bytes", "files", "sha256",
                                                                             "categories", "counts", "reason",
                                                                             "extra_copy", "extra_error", "pruned")})
            return summary
        except Exception as exc:
            msg = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
            st["last"] = {"ok": False, "at": dt.datetime.now().isoformat(timespec="seconds"), "error": msg,
                          "reason": reason, "user": user}
            if reason == "daily":
                st["last_daily"] = dt.date.today().isoformat()      # one try per day; Health shows the failure
            self._save_state(st)
            with contextlib.suppress(Exception):
                self._audit("ops.backup_failed", user, {"error": msg, "reason": reason})
            log.exception("backup failed")
            raise
        finally:
            self._backup_lock.release()

    def daily_due(self, now: dt.datetime | None = None) -> bool:
        s = self.settings()
        if not s.backup_daily:
            return False
        now = now or dt.datetime.now()
        hh, mm = (int(x) for x in s.backup_time.split(":"))
        if (now.hour, now.minute) < (hh, mm):
            return False
        try:
            st = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        return st.get("last_daily") != now.date().isoformat()

    def _timer_loop(self) -> None:
        while not self._stop.wait(self.TIMER_S):
            try:
                if self.daily_due() and not self._busy():
                    self.make_backup("system", reason="daily")
            except Exception:
                log.warning("daily backup failed", exc_info=True)

    # ------------------------------------------------------------------ restore
    def stage_restore(self, name: str, user: str, categories: list[str] | None = None) -> dict[str, Any]:
        path = backup_mod.resolve(self.data_dir, name)
        out = backup_mod.stage_restore(self.data_dir, path, user=user, station=self.station_id(),
                                       categories=categories)
        self._audit("ops.restore_requested", user, {"backup": name, "categories": out["categories"],
                                                    "safety_backup": out["safety_backup"], "total": out.get("total")})
        out["restarting"] = self.request_restart(f"restore of {name}")
        return out

    def audit_restore_result(self) -> dict[str, Any] | None:
        res = backup_mod.take_result_for_audit(self.data_dir)
        if res is not None:
            with contextlib.suppress(Exception):
                self._audit("ops.restore", res.get("user") or "system",
                            {k: res.get(k) for k in ("backup", "ok", "error", "categories", "counts", "safety_backup",
                                                     "at", "applied_at")})
        return res

    # ------------------------------------------------------------------ restart
    def request_restart(self, why: str) -> bool:
        """Ask the server to stop for a restart. Under the watchdog (CLCV_SUPERVISED) it exits with code 3 and the
        watchdog starts it again at once; without the watchdog (start.ps1 -NoSupervisor, python -m clcvision serve)
        clcvision.ops.serve starts a new server process itself once this one has closed the port, cameras and
        database (relaunch_command). False when this server was not started by clcvision.ops.serve (tests, a
        bare create_app): the caller tells the user exactly how to restart."""
        if self.server is None:
            return False
        self.restart_requested = why
        self.restart_by = "watchdog" if os.environ.get("CLCV_SUPERVISED") else "itself"
        log.warning("restart requested (%s): %s", "by the watchdog" if self.restart_by == "watchdog"
                    else "no watchdog - the server starts itself again", why)

        def later() -> None:
            time.sleep(1.5)                      # let the HTTP answer reach the browser first
            self.server.should_exit = True

        threading.Thread(target=later, name="clcv-restart", daemon=True).start()
        return True

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self.started:
            return
        self.started = True
        self._stop.clear()
        self.audit_restore_result()
        audit = getattr(self.ctx, "audit", None)
        fleet = getattr(self.ctx, "fleet", None)
        if audit is not None and fleet is not None:     # "camera lost" / "camera back" go to the audit trail
            from ..fleet.reconnect import set_audit
            set_audit(fleet, lambda event, user, details: audit.log(event, user, details))
        self.janitor.start()
        self._timer = threading.Thread(target=self._timer_loop, name="clcv-backup-timer", daemon=True)
        self._timer.start()

    def stop(self) -> None:
        self._stop.set()
        self.janitor.close()
        t = self._timer
        if t is not None:
            t.join(timeout=5.0)
        self._timer = None
        self.started = False
