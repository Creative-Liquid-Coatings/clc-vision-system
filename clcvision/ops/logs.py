"""Log files of the station: size-rotated logs in <data_dir>/logs, the last errors for the Health page, and
faulthandler crash dumps (a hard crash - access violation, stack overflow - writes every thread's stack to
logs\faulthandler.log before the process dies; the watchdog then restarts the server).

clcvision.log        10 MB x 5 (everything at INFO and above, including uvicorn's error log)
faulthandler.log     appended; trimmed to its last 2 MB at start-up
"""
from __future__ import annotations

import collections
import datetime as dt
import faulthandler
import logging
import logging.handlers
import os
import re
import threading
from pathlib import Path
from typing import Any

LOG_NAME = "clcvision.log"
FAULT_NAME = "faulthandler.log"
MAX_BYTES = 10 * 1024 * 1024
BACKUPS = 5
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class RingHandler(logging.Handler):
    """Keeps the last WARNING and ERROR records in memory (Health page: last errors)."""

    def __init__(self, size: int = 200) -> None:
        super().__init__(level=logging.WARNING)
        self.items: collections.deque[dict[str, Any]] = collections.deque(maxlen=size)
        self._ring_lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                msg += f" ({type(record.exc_info[1]).__name__}: {record.exc_info[1]})"
        except Exception:  # noqa: BLE001 - logging must never raise
            msg = str(record.msg)
        with self._ring_lock:
            self.items.append({"time": dt.datetime.fromtimestamp(record.created).isoformat(timespec="seconds"),
                               "level": record.levelname, "logger": record.name, "message": msg[:600]})

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._ring_lock:
            return list(self.items)[-limit:][::-1]


_ring: RingHandler | None = None
_fault_file: Any = None
_setup_dir: Path | None = None
_lock = threading.Lock()


def setup(data_dir: str | Path, *, level: int = logging.INFO) -> Path:
    """Install the rotating log file, the error ring and faulthandler (once per process). Returns the logs folder."""
    global _ring, _fault_file, _setup_dir
    logs = Path(data_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with _lock:
        if _setup_dir is not None:
            return _setup_dir
        root = logging.getLogger()
        if root.level > level or root.level == logging.NOTSET:
            root.setLevel(level)
        fh = logging.handlers.RotatingFileHandler(logs / LOG_NAME, maxBytes=MAX_BYTES, backupCount=BACKUPS,
                                                  encoding="utf-8", delay=True)
        fh.setLevel(level)
        fh.setFormatter(logging.Formatter(FORMAT))
        fh.set_name("clcv-file")
        _ring = RingHandler()
        _ring.set_name("clcv-ring")
        root.addHandler(fh)
        root.addHandler(_ring)
        _trim(logs / FAULT_NAME, 2 * 1024 * 1024)
        _fault_file = open(logs / FAULT_NAME, "a", encoding="utf-8")   # noqa: SIM115 - kept open for the process
        _fault_file.write(f"\n--- {dt.datetime.now().isoformat(timespec='seconds')} pid {os.getpid()} started "
                          "(a stack dump below this line = the server crashed)\n")
        _fault_file.flush()
        faulthandler.enable(file=_fault_file, all_threads=True)
        _setup_dir = logs
        return logs


def attach(logger_name: str) -> None:
    """Also send a logger that does not propagate (uvicorn) to the log file and the error ring."""
    lg = logging.getLogger(logger_name)
    for h in logging.getLogger().handlers:
        if h.get_name() in ("clcv-file", "clcv-ring") and h not in lg.handlers:
            lg.addHandler(h)


def _trim(path: Path, keep: int) -> None:
    try:
        if path.is_file() and path.stat().st_size > keep:
            data = path.read_bytes()[-keep:]
            path.write_bytes(data)
    except OSError:
        pass


_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[,.]\d+ (WARNING|ERROR|CRITICAL) (\S+): (.*)$")


def recent_errors(data_dir: str | Path | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Newest first: the in-memory ring when this process set up logging, else the tail of the log file."""
    if _ring is not None:
        return _ring.recent(limit)
    if data_dir is None:
        return []
    path = Path(data_dir) / "logs" / LOG_NAME
    out: list[dict[str, Any]] = []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    for line in reversed(lines):
        m = _LINE.match(line)
        if m:
            out.append({"time": m.group(1).replace(" ", "T"), "level": m.group(2), "logger": m.group(3),
                        "message": m.group(4)[:600]})
            if len(out) >= limit:
                break
    return out


def crash_dumps(data_dir: str | Path) -> dict[str, Any]:
    """Facts about faulthandler.log: size and whether a stack dump was written after the last start line."""
    path = Path(data_dir) / "logs" / FAULT_NAME
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[-200_000:]
    except OSError:
        return {"path": str(path), "dumps": 0}
    dumps = text.count("Fatal Python error") + text.count("Windows fatal exception")
    return {"path": str(path), "dumps": dumps, "bytes": path.stat().st_size}
