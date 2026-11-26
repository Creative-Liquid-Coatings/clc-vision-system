"""Watch folder: any camera or vision system that saves or FTPs its pictures into a folder becomes a camera.

How a trigger is answered: grab() waits for the newest picture that appears in the folder after the trigger (written
at most lookback_ms before the call, because the device and this station are often triggered by the same PLC signal),
waits until the file has stopped growing (same size for stable_ms and readable: an FTP upload or a camera writing a
large BMP is not complete when the file first appears) and decodes it. A file is never handed out twice. When nothing
arrives within the wait time the frame fails closed (TIMEOUT) with the folder and the time waited.

The live view shows the newest picture in the folder (whatever its age) and its age.

Identity: the folder path + pattern (WEAK, serial "DIR-" + 10 hex digits): nothing proves which device wrote the
file, so frames are NON_PRODUCTION (Test mode only), like the other network sources. Configured folders:
<data_dir>/fleet/watch_folders.json ([{"path", "pattern", "name", "wait_ms", "stable_ms", "lookback_ms"}]).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, failed_frame, read_image_file, settings_digest

log = logging.getLogger(__name__)

DEFAULT_PATTERN = "*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff"
DEFAULT_WAIT_MS = 5000
DEFAULT_STABLE_MS = 150
DEFAULT_LOOKBACK_MS = 500
POLL_S = 0.04
PROBE_TIMEOUT_S = 2.0
"""A folder listing that takes longer than this (a network share that dropped) counts as a folder that does not
answer: liveness() never blocks the camera keeper on it."""
EXTRA_WAIT_CAP_MS = 4500
"""grab() may wait up to the folder's wait_ms when the caller asked for less, but at most this much longer than the
caller's timeout (the station gives a grab its timeout + 5 s before it gives up on the thread)."""


def serial_for_folder(path: str, pattern: str) -> str:
    key = f"{os.path.normcase(os.path.abspath(path))}|{pattern.strip().lower()}"
    return "DIR-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def _patterns(pattern: str) -> list[str]:
    return [p.strip().lower() for p in (pattern or DEFAULT_PATTERN).split(";") if p.strip()] or ["*"]


def scan(folder: Path, pattern: str) -> list[os.DirEntry[str]]:
    """Matching files of a folder (no sub-folders)."""
    pats = _patterns(pattern)
    out = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                name = entry.name.lower()
                if any(fnmatch.fnmatch(name, p) for p in pats):
                    try:
                        if entry.is_file():
                            out.append(entry)
                    except OSError:
                        continue
    except OSError:
        return []
    return out


def _stat(entry: os.DirEntry[str]) -> tuple[float, int] | None:
    try:
        st = entry.stat()
    except OSError:
        return None
    return st.st_mtime, st.st_size


class WatchFolderHandle:
    def __init__(self, identity: CameraIdentity, cfg: dict[str, Any]) -> None:
        self.identity = identity
        self._cfg = dict(cfg)
        self._folder = Path(cfg["path"])
        self._pattern = cfg.get("pattern") or DEFAULT_PATTERN
        self._served: set[tuple[str, float, int]] = set()
        self._lock = threading.RLock()
        self._closed = False
        self._counter = 0
        self._applied: AppliedSettings | None = None
        self._live: tuple[tuple[str, float, int], Frame] | None = None
        self._last: dict[str, Any] = {"waited_ms": None, "file": None, "error": ""}
        self._probe_lock = threading.Lock()
        self._probe: dict[str, Any] = {"error": None, "newest": None, "at": 0.0, "started": None}
        # files already there when the camera was opened are old pictures: never a trigger's answer
        for entry in scan(self._folder, self._pattern):
            st = _stat(entry)
            if st:
                self._served.add((entry.name, st[0], st[1]))

    @property
    def closed(self) -> bool:
        return self._closed

    def _frame(self, path: Path, mtime: float, status: FrameStatus, **meta: Any) -> Frame:
        image = read_image_file(path)
        self._counter += 1
        return Frame(image=image, frame_id=self._counter, timestamp_ns=int(mtime * 1e9),
                     camera_serial=self.identity.serial, status=status,
                     settings_hash=self._applied.settings_sha256 if self._applied else None,
                     meta={"source": f"folder:{self._folder}", "file": path.name, "defect": None,
                           "file_age_ms": round(max(0.0, time.time() - mtime) * 1000.0, 1), **meta})

    def _stable(self, path: Path, size: int, deadline: float) -> bool:
        """Same size for stable_ms and openable for reading (a file still being written is locked or growing)."""
        stable_s = max(0.0, float(self._cfg.get("stable_ms", DEFAULT_STABLE_MS))) / 1000.0
        last = size
        since = time.monotonic()
        while time.monotonic() < deadline:
            time.sleep(min(POLL_S, stable_s or POLL_S))
            try:
                now = path.stat().st_size
            except OSError:
                return False
            if now != last or now == 0:
                last, since = now, time.monotonic()
                continue
            if time.monotonic() - since >= stable_s:
                try:
                    with open(path, "rb") as fh:
                        fh.read(1)
                    return True
                except OSError:
                    since = time.monotonic()
        return False

    @property
    def min_grab_timeout_ms(self) -> int:
        """The folder's configured wait: the fleet never gives it less, so a slow device or upload gets its time."""
        try:
            return max(0, int(self._cfg.get("wait_ms") or DEFAULT_WAIT_MS))
        except (TypeError, ValueError):
            return DEFAULT_WAIT_MS

    def grab(self, timeout_ms: int = 1000) -> Frame:
        with self._lock:
            if self._closed:
                raise RuntimeError(f"camera handle {self.identity.serial} is closed")
            called = time.time()
            t0 = time.monotonic()
            wait_ms = max(int(timeout_ms), int(self._cfg.get("wait_ms") or DEFAULT_WAIT_MS))
            wait_ms = min(wait_ms, int(timeout_ms) + EXTRA_WAIT_CAP_MS)
            deadline = t0 + wait_ms / 1000.0
            not_before = called - max(0.0, float(self._cfg.get("lookback_ms", DEFAULT_LOOKBACK_MS))) / 1000.0
            if not self._folder.is_dir():
                self._last["error"] = "folder not found"
                return failed_frame(self.identity.serial, FrameStatus.TIMEOUT, f"folder {self._folder} not found",
                                    code="folder-missing", action="Check the folder path and the network share.")
            while time.monotonic() < deadline:
                fresh = []
                for entry in scan(self._folder, self._pattern):
                    st = _stat(entry)
                    if st and st[0] >= not_before and (entry.name, st[0], st[1]) not in self._served:
                        fresh.append((st[0], entry.name, st[1]))
                if fresh:
                    mtime, name, size = max(fresh)
                    path = self._folder / name
                    if self._stable(path, size, deadline):
                        try:
                            st2 = path.stat()
                            self._served.add((name, st2.st_mtime, st2.st_size))
                            for m, n, s in fresh:                 # older new files of this trigger are spent too
                                self._served.add((n, m, s))
                            waited = (time.monotonic() - t0) * 1000.0
                            self._last = {"waited_ms": round(waited, 1), "file": name, "error": ""}
                            return self._frame(path, st2.st_mtime, FrameStatus.NON_PRODUCTION, fresh=True,
                                               trigger_to_frame_ms=round(waited, 1))
                        except (OSError, ValueError) as exc:
                            self._served.add((name, mtime, size))
                            self._last["error"] = f"{name}: {exc}"
                            return failed_frame(self.identity.serial, FrameStatus.INCOMPLETE,
                                                f"{name} could not be read: {exc}", code="folder-bad-file")
                    continue
                time.sleep(POLL_S)
            self._last = {"waited_ms": round(wait_ms, 1), "file": None, "error": "no new picture"}
            return failed_frame(self.identity.serial, FrameStatus.TIMEOUT,
                                f"no new picture in {self._folder} within {wait_ms} ms", code="folder-timeout",
                                action="Check that the device saves its picture into this folder on every trigger "
                                       "(and the file pattern).")

    def latest(self, max_wait_ms: int = 3000) -> Frame | None:
        with self._lock:
            files = [(st[0], e.name, st[1]) for e in scan(self._folder, self._pattern) if (st := _stat(e))]
            if not files:
                return None
            mtime, name, size = max(files)
            key = (name, mtime, size)
            if self._live is not None and self._live[0] == key:
                return self._live[1]
            try:
                frame = self._frame(self._folder / name, mtime, FrameStatus.NON_PRODUCTION, fresh=False, live=True)
            except (OSError, ValueError):
                return self._live[1] if self._live else None
            self._live = (key, frame)
            return frame

    # ------------------------------------------------------------------ lost / back (camera keeper)
    def _probe_once(self) -> None:
        """List the folder once (a background thread: a dropped network share may block for a long time)."""
        error: str | None = None
        newest: float | None = None
        try:
            if not self._folder.is_dir():
                error = f"the folder {self._folder} is not there (or the network share is not connected)"
            else:
                pats = _patterns(self._pattern)
                with os.scandir(self._folder) as it:
                    for entry in it:
                        if any(fnmatch.fnmatch(entry.name.lower(), p) for p in pats):
                            st = _stat(entry)
                            if st and (newest is None or st[0] > newest):
                                newest = st[0]
        except OSError as exc:
            error = f"the folder {self._folder} cannot be read ({exc.strerror or exc})"
        with self._probe_lock:
            self._probe.update(error=error, newest=newest, at=time.monotonic(), started=None)

    def liveness(self) -> dict[str, Any]:
        """What the camera keeper's lost / back record reads (fleet/reconnect.py): a folder that is gone, cannot be
        listed or does not answer within PROBE_TIMEOUT_S is reported as an error, so the station says "Camera ...
        lost" (NOT READY 2001) like any lost camera and "camera back" when the folder can be read again. Never
        blocks: the listing runs in a background thread and its last answer is returned."""
        now = time.monotonic()
        with self._probe_lock:
            started = self._probe.get("started")
            if started is None:
                self._probe["started"] = now
                threading.Thread(target=self._probe_once, name="clcv-folder-probe", daemon=True).start()
            stuck = started is not None and now - float(started) > PROBE_TIMEOUT_S
            probe = dict(self._probe)
        if probe["at"] == 0.0 and not stuck:              # first look still running: wait for it a moment
            deadline = now + min(PROBE_TIMEOUT_S, 0.5)
            while time.monotonic() < deadline:
                time.sleep(0.01)
                with self._probe_lock:
                    if self._probe["at"]:
                        probe = dict(self._probe)
                        break
        error = probe["error"]
        if stuck:
            error = f"the folder {self._folder} does not answer (a network share that dropped?)"
        if error and "check that" not in error:
            error += " - check that the folder or network share is there and readable"
        age = round(max(0.0, time.time() - probe["newest"]), 2) if probe["newest"] and not error else None
        return {"fps": None, "last_frame_age_s": age, "error": error or None, "reconnects": None,
                "control_lost": None, "streaming": True}

    def diagnostics(self) -> dict[str, Any]:
        return {**folder_status(self._folder, self._pattern), "last_grab": dict(self._last),
                "served": len(self._served), "wait_ms": int(self._cfg.get("wait_ms") or DEFAULT_WAIT_MS),
                "stable_ms": int(self._cfg.get("stable_ms", DEFAULT_STABLE_MS)),
                "lookback_ms": int(self._cfg.get("lookback_ms", DEFAULT_LOOKBACK_MS))}

    def controls(self) -> dict[str, Any]:
        d = self.diagnostics()
        return {"device": self.identity.model, "path": str(self._folder), "modes": [], "format": {}, "controls": {},
                "error": d.get("error", ""), "frames": self._counter,
                "note": "A watch folder has no camera settings: set exposure on the device that writes the pictures."}

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        requested = dict(profile.features)
        read_back = {k: None for k in requested}
        self._applied = AppliedSettings(requested=requested, read_back=read_back,
                                        mismatches={k: (v, None) for k, v in requested.items()},
                                        settings_sha256=settings_digest(read_back))
        return self._applied

    def close(self) -> None:
        self._closed = True


def folder_status(folder: Path, pattern: str) -> dict[str, Any]:
    exists = folder.is_dir()
    files = [(st[0], e.name) for e in scan(folder, pattern) if (st := _stat(e))] if exists else []
    newest = max(files) if files else None
    return {"path": str(folder), "pattern": pattern, "exists": exists, "files": len(files),
            "newest_file": newest[1] if newest else None,
            "last_file_age_s": round(max(0.0, time.time() - newest[0]), 1) if newest else None,
            "error": "" if exists else "folder not found (or the network share is not connected)"}


class WatchFolderDriver:
    driver_id = "folder"

    def __init__(self, config_path: Path | None = None) -> None:
        self._path = config_path
        self._lock = threading.Lock()

    def configured(self) -> list[dict[str, Any]]:
        if self._path is None or not self._path.is_file():
            return []
        try:
            items = [dict(x) for x in json.loads(self._path.read_text(encoding="utf-8")) if x.get("path")]
        except Exception as exc:  # noqa: BLE001
            log.error("watch folder list %s unreadable: %s", self._path, exc)
            return []
        for i in items:
            i.setdefault("pattern", DEFAULT_PATTERN)
            i.setdefault("name", Path(i["path"]).name or i["path"])
            i["serial"] = serial_for_folder(i["path"], i["pattern"])
        return items

    def add(self, path: str, pattern: str = DEFAULT_PATTERN, name: str = "", *, wait_ms: int = DEFAULT_WAIT_MS,
            stable_ms: int = DEFAULT_STABLE_MS, lookback_ms: int = DEFAULT_LOOKBACK_MS) -> dict[str, Any]:
        folder = Path(path.strip().strip('"'))
        if not str(folder) or not folder.is_absolute():
            raise ValueError("Enter the full folder path, for example D:\\camera\\images or \\\\server\\share\\cam1")
        if not folder.is_dir():
            raise ValueError(f"Folder {folder} does not exist (or the network share is not connected)")
        pattern = (pattern or DEFAULT_PATTERN).strip()
        if any(c in pattern for c in "/\\"):
            raise ValueError("The file pattern is a name pattern such as *.bmp or *.png;*.jpg (no folders)")
        if self._path is None:
            raise ValueError("no configuration file for watch folders")
        entry = {"path": str(folder), "pattern": pattern, "name": name.strip() or folder.name or str(folder),
                 "wait_ms": int(max(200, min(int(wait_ms or DEFAULT_WAIT_MS), 60000))),
                 "stable_ms": int(max(0, min(int(stable_ms), 5000))),
                 "lookback_ms": int(max(0, min(int(lookback_ms), 10000)))}
        serial = serial_for_folder(entry["path"], pattern)
        with self._lock:
            items = [{k: v for k, v in i.items() if k != "serial"} for i in self.configured() if i["serial"] != serial]
            items.append(entry)
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, indent=1), encoding="utf-8")
            tmp.replace(self._path)
        return {**entry, "serial": serial}

    def remove(self, serial: str) -> bool:
        with self._lock:
            items = self.configured()
            keep = [{k: v for k, v in i.items() if k != "serial"} for i in items if i["serial"] != serial]
            if len(keep) == len(items):
                return False
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(keep, indent=1), encoding="utf-8")
            tmp.replace(self._path)
            return True

    def info(self) -> DriverInfo:
        n = len(self.configured())
        return DriverInfo(driver_id=self.driver_id, label="Watch folders (pictures saved by another device)",
                          installed=True, ready=True, version="file system", production=False,
                          notes=f"{n} configured. The newest picture written after the trigger is the frame. "
                                "Identity = folder (WEAK): Test mode only.")

    def _identity(self, item: dict[str, Any]) -> CameraIdentity:
        return CameraIdentity(serial=item["serial"], vendor="Watch folder", model=item["name"],
                              driver_id=self.driver_id, interface=f"{item['path']} ({item['pattern']})",
                              strength=IdentityStrength.WEAK, production_allowed=False)

    def discover(self) -> list[CameraInfo]:
        out = []
        for item in self.configured():
            st = folder_status(Path(item["path"]), item["pattern"])
            details = {**st, "name": item["name"], "wait_ms": item.get("wait_ms", DEFAULT_WAIT_MS)}
            out.append(CameraInfo(identity=self._identity(item), reachable=st["exists"],
                                  status="weak-identity" if st["exists"] else "not-detected", details=details))
        return out

    def diagnose(self, serial: str) -> dict[str, Any]:
        item = next((i for i in self.configured() if i["serial"] == serial), None)
        if item is None:
            raise CameraNotFoundError(f"watch folder {serial} is not configured")
        return folder_status(Path(item["path"]), item["pattern"])

    def open(self, serial: str) -> WatchFolderHandle:
        item = next((i for i in self.configured() if i["serial"] == serial), None)
        if item is None:
            raise CameraNotFoundError(f"watch folder {serial} is not configured")
        return WatchFolderHandle(self._identity(item), item)

