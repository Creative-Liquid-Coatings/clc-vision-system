"""PTZ service of one station: camera access, guards, models and jobs (2026-11-25, lane PTZ).

- Cameras are reached through the fleet: every PTZ call borrows the camera's open handle under the fleet's per-camera
  lock (FleetServiceImpl.borrow), so a move or a grab never interleaves with a station grab on that camera.
- Guards (guard()): a camera that a station role uses is never moved while the station is inspecting (station busy ->
  "station-busy") and never in Production mode ("production-camera": moving it would spoil the next inspection, and
  the station would put it back only on its next trigger). Only one PTZ job (calibration, panorama, scour) per camera
  at a time, and manual moves are refused while one runs ("ptz-job-running").
- Aimed programs keep working after any PTZ use: before every trigger the station compares the camera's live
  Pan/Tilt/Zoom with its program (StationService._ensure_profiles / _camera_still_set) and re-applies + settles when
  they differ, and aimed shots confirm their home pose (runtime/aim.py wait_home). Jobs also leave the camera where
  they found it. Tested in tests/test_ptz_routes.py (station re-applies after a PTZ move).
- VISCA: cameras listed in data_dir/ptz/visca.json ({"<serial>": {"port": "COM6", "baud": 9600}}) are driven over
  VISCA (pan/tilt/zoom/focus) with pictures from the fleet; everything else uses the camera's own controls.
- Models: data_dir/ptz/<serial>.json (model.py). Default models come from the camera's ranges (+ known ValueHD numbers).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..inspect import data_dir_of, get_captures, get_jobs
from ..runtime.services import ServiceError
from . import split
from .control import FeaturePtz, PtzError, adapter_for, ptz_capable
from .model import PtzModel, apply_known_usable, default_model

log = logging.getLogger(__name__)

CAPS_TTL_S = 60.0
STATION_WAIT_S = 30.0
_SERVICES: dict[str, PtzService] = {}
_LOCK = threading.Lock()


# job kinds in words for "... is running on camera X" (QA3-B #10: "A ptz-calibrate is running")
JOB_NAMES = {"ptz-calibrate": "A calibration", "ptz-panorama": "A panorama", "scour": "A deep inspection",
             "zoom-read": "A close-up read", "auto-build": "A program build (Build a full program)",
             "ptz-link-test": "A camera link test"}


def job_name(kind: Any) -> str:
    k = str(kind or "")
    if k in JOB_NAMES:
        return JOB_NAMES[k]
    words = k.removeprefix("ptz-").replace("-", " ").replace("_", " ").strip()
    return f"Another camera job ({words})" if words else "Another camera job"


def get_ptz(ctx: Any) -> PtzService:
    key = str(data_dir_of(ctx).resolve())
    with _LOCK:
        svc = _SERVICES.get(key)
        if svc is None or svc.ctx is not ctx:
            svc = _SERVICES[key] = PtzService(ctx)
        return svc


def service_error(exc: Exception) -> ServiceError:
    if isinstance(exc, ServiceError):
        return exc
    return ServiceError("ptz-error", str(exc) or type(exc).__name__, "Check the camera and try again.")


class PtzService:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.folder: Path = data_dir_of(ctx) / "ptz"
        self._lock = threading.RLock()
        self._models: dict[str, PtzModel] = {}
        self._controls: dict[str, FeaturePtz] = {}
        self._jobs: dict[str, tuple[str, str]] = {}           # serial -> (job id, kind)
        self._caps: dict[str, tuple[float, bool, dict[str, Any] | None]] = {}
        self._visca_ports: dict[str, Any] = {}

    # ------------------------------------------------------------------ access
    @property
    def fleet(self) -> Any:
        return self.ctx.fleet

    def borrow(self, serial: str):
        fn = getattr(self.fleet, "borrow", None)
        if not callable(fn):
            raise ServiceError("ptz-unsupported", "This station's camera service cannot lend cameras to PTZ tools.",
                               "Run the real station (not the demo) to move cameras.")
        return fn(serial)

    def visca_config(self) -> dict[str, Any]:
        path = self.folder / "visca.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            log.warning("unreadable %s", path)
            return {}

    def control(self, serial: str) -> FeaturePtz:
        with self._lock:
            ctl = self._controls.get(serial)
        if ctl is not None:
            return ctl
        cfg = self.visca_config().get(serial)
        link = split.link_for(self.folder, serial)
        if link:            # pictures from this camera, motors from another device (split.py, ptz/links.json)
            try:
                ctl = split.split_control(self, serial, link)
            except PtzError as exc:
                raise ServiceError("camera-unavailable", f"Camera {serial}: {exc}",
                                   "Check the camera that moves it and data_dir/ptz/links.json.") from exc
        elif cfg:
            ctl = self._visca_control(serial, cfg)
        else:
            try:
                with self.borrow(serial) as handle:
                    ctl = adapter_for(serial, handle, lambda: self.borrow(serial))
            except ServiceError:
                raise
            except Exception as exc:
                raise ServiceError("camera-unavailable", f"Camera {serial} could not be opened: {exc}",
                                   "Check that it is connected and not used by another program.") from exc
        if ctl is None:
            raise ServiceError("not-ptz", f"Camera {serial} cannot pan, tilt or zoom.",
                               "Inspect deeply still works: a fixed camera uses its full-resolution picture.")
        saved = PtzModel.load(self.folder, serial)
        if saved is not None and saved.motion:
            ctl.set_motion(saved.motion)          # measured (calibration) or known: delay, echo read-back
        with self._lock:
            self._controls[serial] = ctl
        return ctl

    def _visca_control(self, serial: str, cfg: dict[str, Any]) -> FeaturePtz:
        from .visca import ViscaBackend, ViscaCamera, WinSerial
        with self._lock:
            port = self._visca_ports.get(serial)
            if port is None:
                port = self._visca_ports[serial] = WinSerial(str(cfg["port"]), int(cfg.get("baud", 9600)))

        def grab(timeout_ms: int):
            with self.borrow(serial) as h:
                return h.grab(timeout_ms)
        backend = ViscaBackend(ViscaCamera(port, int(cfg.get("address", 1))), grab, ranges=cfg.get("ranges"),
                               pan_speed=int(cfg.get("pan_speed", 16)), tilt_speed=int(cfg.get("tilt_speed", 16)))
        return FeaturePtz(serial, backend)

    def forget(self, serial: str) -> None:
        with self._lock:
            self._controls.pop(serial, None)
            self._caps.pop(serial, None)

    # ------------------------------------------------------------------ inventory
    def records(self) -> list[dict[str, Any]]:
        out = []
        for c in self.fleet.cameras():
            ident = c.get("identity") or {}
            serial = c.get("serial") or ident.get("serial")
            if serial:
                out.append({**c, "serial": serial, "identity": ident})
        return out

    def _record(self, serial: str) -> dict[str, Any] | None:
        return next((r for r in self.records() if r["serial"] == serial), None)

    def is_ptz(self, rec: dict[str, Any]) -> tuple[bool | None, dict[str, Any] | None]:
        """(ptz?, ranges or None) without opening the camera where possible; cached."""
        serial = rec["serial"]
        now = time.monotonic()
        with self._lock:
            hit = self._caps.get(serial)
            if hit and now - hit[0] < CAPS_TTL_S:
                return hit[1], hit[2]
            ctl = self._controls.get(serial)
        ptz: bool | None = None
        ranges: dict[str, Any] | None = None
        driver = rec.get("driver_id") or (rec.get("identity") or {}).get("driver_id")
        try:
            if serial in self.visca_config() or split.link_for(self.folder, serial):
                ptz = True
            elif ctl is not None:
                ranges = ctl.ranges()
                ptz = True
            elif driver == "ptzsim" or (rec.get("details") or {}).get("ptz"):
                ptz = True
            elif driver == "uvc":
                path = (rec.get("identity") or {}).get("interface") or ""
                from ..acquisition import dshow
                if path and dshow.available():
                    controls = dshow.get_controls(path)
                    ptz = ptz_capable(controls)
                    if ptz:
                        ranges = {a: ({"min": c["min"], "max": c["max"], "step": c.get("step", 1),
                                       "default": c.get("default")} if c and c.get("max", 0) > c.get("min", 0) else None)
                                  for a, c in (("pan", controls.get("Pan")), ("tilt", controls.get("Tilt")),
                                               ("zoom", controls.get("Zoom")), ("focus", controls.get("Focus")))}
            else:
                ptz = False
        except Exception:
            log.debug("ptz capability of %s unreadable", serial, exc_info=True)
            ptz = None
        if ranges is None:
            m = PtzModel.load(self.folder, serial)
            if m is not None:
                ranges = m.ranges
                ptz = True if ptz is None else ptz
        with self._lock:
            self._caps[serial] = (now, bool(ptz) if ptz is not None else None, ranges)  # type: ignore[assignment]
        return ptz, ranges

    def cameras(self) -> list[dict[str, Any]]:
        out = []
        for rec in self.records():
            ptz, ranges = self.is_ptz(rec)
            m = PtzModel.load(self.folder, rec["serial"]) if ptz else None
            out.append({"serial": rec["serial"], "name": (rec.get("details") or {}).get("name") or rec.get("model")
                        or rec["serial"], "driver_id": rec.get("driver_id"), "present": rec.get("present"),
                        "ptz": ptz, "ranges": ranges, "calibrated": bool(m and m.calibrated),
                        "panorama": m.panorama if m else None,
                        "via": "visca" if rec["serial"] in self.visca_config() else
                        ("split" if split.link_for(self.folder, rec["serial"]) else ("controls" if ptz else None))})
        return out

    # ------------------------------------------------------------------ models
    def model(self, serial: str, ctl: FeaturePtz | None = None) -> PtzModel:
        with self._lock:
            m = self._models.get(serial)
        if m is not None:
            return m
        m = PtzModel.load(self.folder, serial)
        if m is not None:
            rec = self._record(serial) or {}
            apply_known_usable(m, f"{(rec.get('details') or {}).get('name') or ''} {rec.get('model') or ''}")
        if m is None:
            ctl = ctl or self.control(serial)
            frame = ctl.grab()
            h, w = frame.image.shape[:2]
            rec = self._record(serial) or {}
            name = f"{(rec.get('details') or {}).get('name') or ''} {rec.get('model') or ''} {split.describe(self, serial)}"
            m = default_model(serial, ctl.ranges(), w, h, name=name)
            if serial in self.visca_config():
                from .visca import PAN_DEG_PER_UNIT, TILT_DEG_PER_UNIT
                m.pan_deg_per_unit, m.tilt_deg_per_unit = PAN_DEG_PER_UNIT, TILT_DEG_PER_UNIT
                m.notes.append("VISCA units: 0.066 deg (pan) / 0.068 deg (tilt) per unit, from the original app.")
                m.motion = {}
            if m.motion:
                ctl.set_motion(m.motion)
        with self._lock:
            self._models[serial] = m
        return m

    def save_model(self, m: PtzModel) -> None:
        m.save(self.folder)
        with self._lock:
            self._models[m.serial] = m
            self._caps.pop(m.serial, None)
            ctl = self._controls.get(m.serial)
        if ctl is not None and m.motion:
            ctl.set_motion(m.motion)
        link = split.link_for(self.folder, m.serial)
        delay = (m.motion or {}).get("delay_s")
        if link and delay is not None and (m.motion or {}).get("measured"):
            # a linked camera keeps its measured delay in ptz/links.json too (the split backend's fresh-frame rule)
            split.save_link(self.folder, m.serial, {**link, "settle_s": round(float(delay), 3),
                                                     "measured": (m.motion or {}).get("measured")})

    # ------------------------------------------------------------------ guards
    def bound_roles(self, serial: str) -> list[str]:
        try:
            return [f"{getattr(b, 'station', '')}/{getattr(b, 'role', '')}" for b in self.fleet.bindings()
                    if getattr(b, "serial", None) == serial]
        except Exception:  # noqa: BLE001
            return []

    def station_state(self) -> tuple[bool, str]:
        st = getattr(self.ctx, "station", None)
        if st is None:
            return False, "test"
        busy = getattr(st, "busy", None)
        if callable(busy):
            busy = busy()
        if busy is None:
            try:
                busy = bool((st.status() or {}).get("busy"))
            except Exception:  # noqa: BLE001
                busy = False
        mode = getattr(st, "mode", "test")
        return bool(busy), str(mode() if callable(mode) else mode)

    def active_job(self, serial: str) -> tuple[str, str] | None:
        with self._lock:
            j = self._jobs.get(serial)
        if j is None:
            return None
        job = get_jobs(self.ctx).get(j[0])
        fs = getattr(job, "finished_state", True) if job is not None else True
        if job is None or (fs() if callable(fs) else fs):
            with self._lock:
                if self._jobs.get(serial) == j:
                    self._jobs.pop(serial, None)
            return None
        return j

    def guard(self, serial: str, *, job_id: str | None = None, wait_s: float = 0.0,
              check: Callable[[], None] | None = None) -> None:
        j = self.active_job(serial)
        if j is not None and j[0] != job_id:
            raise ServiceError("ptz-job-running", f"{job_name(j[1])} is running on camera {serial}.",
                               "Wait for it to finish or cancel it first.")
        roles = self.bound_roles(serial)
        moved_by = split.control_serial(self.folder, serial)
        if moved_by and moved_by != serial:
            roles += self.bound_roles(moved_by)
        if not roles:
            return
        busy, mode = self.station_state()
        if mode == "production":
            raise ServiceError("production-camera",
                               f"Camera {serial} is used by the station ({', '.join(roles)}) in Production mode.",
                               "Switch the station to Test mode to move it, or use another camera.")
        deadline = time.monotonic() + max(0.0, wait_s)
        while busy:
            if time.monotonic() >= deadline:
                raise ServiceError("station-busy", f"The station is inspecting with camera {serial} right now.",
                                   "Wait for the result, then try again.")
            if check:
                check()
            time.sleep(0.05)
            busy, mode = self.station_state()

    # ------------------------------------------------------------------ jobs
    def submit(self, kind: str, serial: str, fn: Callable[[Any], Any], *, user: str, params: dict[str, Any],
               moves: bool = True):
        if moves:
            self.guard(serial)
        jobs = get_jobs(self.ctx)
        started = threading.Event()

        def run(jc: Any) -> Any:
            started.wait(5.0)
            try:
                return fn(jc)
            except PtzError as exc:
                raise ServiceError("ptz-error", str(exc), "Check the camera, the area and the settings.") from exc
            finally:
                with self._lock:
                    if self._jobs.get(serial, ("",))[0] == jc.job_id:
                        self._jobs.pop(serial, None)

        with self._lock:
            j = self.active_job(serial)
            if j is not None:
                raise ServiceError("ptz-job-running", f"{job_name(j[1])} is running on camera {serial}.",
                                   "Wait for it to finish or cancel it first.")
            job = jobs.submit(kind, run, user=user, params=params)
            self._jobs[serial] = (job.id, kind)
        started.set()
        return job

    def job_guard(self, serial: str, jc: Any) -> Callable[[], None]:
        """Called before every move of a job: waits (bounded) while the station inspects with this camera."""
        return lambda: self.guard(serial, job_id=jc.job_id, wait_s=STATION_WAIT_S, check=jc.check)

    # ------------------------------------------------------------------ captures
    def save_capture(self, image, *, kind: str, user: str, serial: str, title: str, extra: dict[str, Any],
                     parent: str | None = None, px_per_mm: float | None = None, source: dict[str, Any] | None = None):
        store = get_captures(self.ctx)
        return store.create(image, kind=kind, user=user, source={"camera": serial, "kind": kind, **(source or {})},
                            px_per_mm=px_per_mm, parent=parent, title=title, extra=extra)
