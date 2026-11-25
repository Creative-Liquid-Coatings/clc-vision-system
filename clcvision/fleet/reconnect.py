"""Camera lost / camera back (lane OPS, 2026-11-25): the downtime record on top of the camera keeper.

The keeper (fleet/keeper.py + FleetServiceImpl.hold_bound) reopens a bound camera that cannot be opened (unplugged,
power cycle, network drop, held by another program) with a growing pause. This module only watches what the keeper
sees, plus the live state of open handles, and turns it into:

* "fleet.camera_lost" (audit + log) when a bound camera stops working, with the reason;
* "fleet.camera_back" when it works again, with the downtime in seconds and the number of tries;
* a NOT READY reason for the station while the camera is lost (runtime/station.py hook, code 2001);
* the numbers on the Health page: losses, total downtime, last downtime, frame rate, age of the last frame.

A camera counts as lost when the keeper cannot open it, or when an open camera stopped delivering frames for
LOST_AFTER_S (a USB stream that heals itself inside its driver), or when its driver reports that control of the camera
was lost (a GigE camera whose heartbeat failed while idle: the handle is then dropped so the keeper reopens it).
Hooks: FleetServiceImpl.hold_bound() calls observe() after every pass; StationServiceImpl calls lost_reason().
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

LOST_AFTER_S = 3.0           # an open stream without frames for this long is a lost camera
GRACE_S = 4.0                # a camera that was just opened may take a few seconds for its first frame

_tlock = threading.Lock()


class Tracker:
    """Per-camera lost/back state of one fleet."""

    def __init__(self) -> None:
        self.cams: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.audit: Any = None          # audit(event, user, details); wired by the ops services (set_audit)

    def entry(self, serial: str, key: str) -> dict[str, Any]:
        e = self.cams.get(serial)
        if e is None:
            e = self.cams[serial] = {"serial": serial, "key": key, "state": "ok", "lost_since": None, "reason": None,
                                     "losses": 0, "down_total_s": 0.0, "last_down_s": None, "last_lost_at": None,
                                     "last_back_at": None, "tries": 0}
        e["key"] = key
        return e


def tracker(fleet: Any) -> Tracker:
    d = getattr(fleet, "__dict__", None)
    if d is None:
        return Tracker()
    with _tlock:
        t = d.get("_reconnect")
        if t is None:
            t = d["_reconnect"] = Tracker()
        return t


def set_audit(fleet: Any, fn: Any) -> None:
    """Where "camera lost" / "camera back" are audited (the station's audit trail; wired by clcvision.ops at server
    start). Without it the transitions are only logged - the keeper keeps its own "fleet.camera_reopened" record."""
    tracker(fleet).audit = fn


def liveness(handle: Any) -> dict[str, Any]:
    """What an open handle says about itself (duck-typed; every field may be None):
    fps, last_frame_age_s, error, reconnects (inside the driver), control_lost, streaming."""
    out: dict[str, Any] = {"fps": None, "last_frame_age_s": None, "error": None, "reconnects": None,
                           "control_lost": None, "streaming": False}
    if handle is None:
        return out
    fn = getattr(handle, "liveness", None)                 # preferred: a public method on the handle
    if callable(fn):
        try:
            got = fn()
            if isinstance(got, dict):
                out.update(got)
                return out
        except Exception:
            log.debug("liveness() failed", exc_info=True)
    fps = getattr(handle, "measured_fps", None)
    if callable(fps):
        try:
            out["fps"] = fps()
        except Exception:
            log.debug("measured_fps() failed", exc_info=True)
    img_ns = getattr(handle, "_img_ns", None)
    if isinstance(img_ns, int) and img_ns > 0:
        out["last_frame_age_s"] = round(max(0.0, time.time() - img_ns / 1e9), 2)
        out["streaming"] = True
    elif hasattr(handle, "_img_ns"):
        out["streaming"] = True
    err = getattr(handle, "_error", None)
    if isinstance(err, str) and err:
        out["error"] = err
    rc = getattr(handle, "_reconnects", None)
    if isinstance(rc, int):
        out["reconnects"] = rc
    cam = getattr(handle, "camera", None)
    lost = getattr(cam, "control_lost", None) if cam is not None else None
    if lost:
        out["control_lost"] = str(lost)
    return out


def _down_reason(st: dict[str, Any], handle: Any, opened_for_s: float) -> str | None:
    if st.get("state") == "failing":
        return str(st.get("message") or st.get("error") or "the camera cannot be opened")
    if st.get("state") != "open" or handle is None:
        return None
    lv = liveness(handle)
    if lv["control_lost"]:
        return f"control of the camera was lost ({lv['control_lost']})"
    age = lv["last_frame_age_s"]
    if lv["streaming"] and opened_for_s > GRACE_S and lv["error"] and (age is None or age > LOST_AFTER_S):
        return str(lv["error"])
    return None


def observe(fleet: Any, hold: dict[str, dict[str, Any]]) -> None:
    """After a keeper pass: record lost / back transitions of every bound camera (never raises)."""
    try:
        _observe(fleet, hold)
    except Exception:
        log.debug("camera lost/back bookkeeping failed", exc_info=True)


def _observe(fleet: Any, hold: dict[str, dict[str, Any]]) -> None:
    t = tracker(fleet)
    lock = getattr(fleet, "_lock", None)
    handles = getattr(fleet, "_handles", {})
    now = time.time()
    audit = t.audit
    for serial, st in list(hold.items()):
        key = str(st.get("key") or serial)
        if lock is not None:
            with lock:
                handle = handles.get(serial)
        else:
            handle = handles.get(serial)
        since = float(st.get("since") or now)
        reason = _down_reason(st, handle, now - since)
        if reason and handle is not None and st.get("state") == "open" and liveness(handle)["control_lost"]:
            _drop_idle(fleet, serial, handle)          # the keeper reopens it on its next pass
        with t.lock:
            e = t.entry(serial, key)
            if reason and e["state"] == "ok":
                e.update(state="lost", lost_since=now, reason=reason, last_lost_at=now, tries=int(st.get("attempts") or 0))
                e["losses"] += 1
                event = ("fleet.camera_lost", {"serial": serial, "key": key, "reason": reason})
            elif reason:
                e.update(reason=reason, tries=int(st.get("attempts") or 0))
                event = None
            elif e["state"] == "lost" and st.get("state") == "open":
                down = round(now - float(e["lost_since"] or now), 1)
                e.update(state="ok", lost_since=None, reason=None, last_down_s=down, last_back_at=now)
                e["down_total_s"] = round(e["down_total_s"] + down, 1)
                event = ("fleet.camera_back", {"serial": serial, "key": key, "down_s": down, "tries": e["tries"]})
            else:
                event = None
        if event is not None:
            # plain words in the log (the Health page lists it under "Last errors"), not a Python dict (QA3)
            if event[0] == "fleet.camera_lost":
                log.warning("camera lost: %s (%s): %s", serial, key, plain_reason(event[1].get("reason")))
            else:
                log.info("camera back: %s (%s) after %s s, %s tries", serial, key, event[1].get("down_s"),
                         event[1].get("tries"))
            if callable(audit):
                try:
                    audit(event[0], "system", event[1])
                except Exception:
                    log.warning("audit of %s failed", event[0], exc_info=True)
    with t.lock:
        for serial in [s for s in t.cams if s not in hold]:
            t.cams.pop(serial, None)


def _drop_idle(fleet: Any, serial: str, handle: Any) -> None:
    """Drop a handle whose driver lost control, but only when nobody is using the camera (never mid-inspection)."""
    lock_fn = getattr(fleet, "_serial_lock", None)
    drop = getattr(fleet, "_drop_handle", None)
    if not callable(lock_fn) or not callable(drop):
        return
    lock = lock_fn(serial)
    if not lock.acquire(blocking=False):
        return
    try:
        drop(serial, handle)
    finally:
        lock.release()


def status(fleet: Any) -> dict[str, dict[str, Any]]:
    """Per bound camera: state ok / lost, lost_since, reason, losses, down_total_s, last_down_s, tries."""
    t = tracker(fleet)
    with t.lock:
        return {s: dict(e) for s, e in t.cams.items()}


HELD_WORDS = ("another program", "in use by", "held by", "is busy", "already in use", "access denied")


def plain_reason(why: Any) -> str:
    """A lost camera's reason as one clause: no trailing full stop (the sentence goes on) and no Python class name
    (QA3: "...from the lane QA3 copy.. Reconnecting by itself")."""
    import re
    text = " ".join(str(why or "").split())
    text = re.sub(r"^(?:[A-Za-z_][\w.]*(?:Error|Exception)):\s*", "", text)
    text = re.sub(r"^\[(?:WinError|Errno) -?\d+\]\s*", "", text)
    return text.rstrip(" .;:") or "the camera does not answer"


def lost_action(why: Any) -> str:
    """What to do for a lost camera: a camera held by another program needs that program closed, not a cable check."""
    low = str(why or "").lower()
    if any(w in low for w in HELD_WORDS):
        return ("Close the other program that uses the camera (a camera app, a video call or the old inspection "
                "app). The station reconnects on its own and is ready again as soon as the camera is free.")
    return ("Check the camera cable and power. The station reconnects on its own and is ready again as soon as the "
            "camera answers.")


def lost_reason(fleet: Any, serial: str) -> tuple[str, str] | None:
    """(text, action) while the camera is lost, else None - the station's NOT READY reason (code 2001)."""
    t = tracker(fleet)
    with t.lock:
        e = t.cams.get(serial)
        if e is None or e["state"] != "lost":
            return None
        secs = int(time.time() - float(e["lost_since"] or time.time()))
        why, tries = e["reason"], e["tries"]
    text = (f"Camera {serial} lost {secs} s ago: {plain_reason(why)}. Reconnecting by itself"
            + (f" (try {tries})." if tries else "."))
    return text, lost_action(why)
