"""Lane CAMFIX: the Cameras page texts (QA4-C m7 / TIDYB follow-up) and Find cameras saying what a failed look kept.

- An IP camera at an address of this PC that does not answer is an ordinary camera that does not answer, never "relay
  of a camera on this PC" (that text is only for a relay that answered with a picture).
- POST /api/cameras/discover answers with the fleet's notes about a look that failed or missed a streaming camera.
"""
from __future__ import annotations

from types import SimpleNamespace

from clcvision.fleet import finder
from clcvision.web.routes import cameras as routes

STATION = "station-1"


def _ctx(rows):
    fleet = SimpleNamespace(cameras=lambda: rows, bindings=lambda: [], look_notes=lambda: [
        {"driver_id": "uvc", "text": "The USB camera look failed (...). The camera list is kept as it was: no camera "
                                     "was marked unplugged. Press Find cameras again.", "failed": True}],
                            discover=lambda: [])
    return SimpleNamespace(fleet=fleet, settings=SimpleNamespace(station_id=STATION))


def _cam(serial, url, *, present=True, error=None, cause=None, open_=False):
    details = {"url": url, "name": serial}
    if error:
        details["error"], details["cause"] = error, cause
    return {"identity": {"serial": serial, "driver_id": "netcam", "model": "IP camera", "vendor": "IP"},
            "present": present, "open": open_, "details": details, "bindings": []}


def test_a_local_address_that_does_not_answer_is_not_called_a_relay():
    dead = _cam("NET-dead", "http://127.0.0.1:9/api/live-relay/frame", error="Nothing listens on port 9 at "
                "127.0.0.1: check the port number", cause="refused")
    live = _cam("NET-relay", "http://127.0.0.1:8765/api/live-relay/frame")
    rows = {r["serial"]: r for r in routes._device_rows(_ctx([dead, live]))}
    assert rows["NET-dead"]["status"] == "offline" and rows["NET-dead"]["relay"] is False
    assert "relay" not in rows["NET-dead"]["status_text"]
    assert rows["NET-relay"]["relay"] is True and rows["NET-relay"]["status_text"].startswith("relay of a camera")


def test_a_local_address_not_seen_by_the_last_look_is_not_called_a_relay():
    gone = _cam("NET-gone", "http://127.0.0.1:8765/api/live-relay/frame", present=False)
    row = routes._device_rows(_ctx([gone]))[0]
    assert row["relay"] is False and "relay" not in row["status_text"]


def test_the_generic_note_is_left_out_when_the_cause_is_known():
    from clcvision.model.camera import CameraIdentity, CameraInfo, IdentityStrength
    ident = CameraIdentity(serial="NET-x", vendor="IP", model="IP camera", driver_id="netcam",
                           strength=IdentityStrength.WEAK, production_allowed=False)
    fleet = SimpleNamespace(_production_allowed=lambda i: False)
    known = CameraInfo(ident, reachable=False, details={"url": "http://127.0.0.1:9/x", "cause": "refused",
                                                        "error": "Nothing listens on port 9 at 127.0.0.1"})
    unknown = CameraInfo(ident, reachable=False, details={"url": "http://127.0.0.1:9/x", "error": "no picture"})
    generic = "check the port, the path and the user / password"
    assert not any(generic in n for n in finder.camera_card(fleet, known, STATION, {}, {})["notes"])
    assert any(generic in n for n in finder.camera_card(fleet, unknown, STATION, {}, {})["notes"])


def test_discover_answers_with_what_a_failed_look_kept(monkeypatch):
    ctx = _ctx([])
    monkeypatch.setattr(routes, "get_ctx", lambda request: ctx)
    monkeypatch.setattr(routes, "require_at_least", lambda request, role: {"name": "eng"})
    out = routes.discover(SimpleNamespace())
    assert out["items"] == [] and "no camera was marked unplugged" in out["looks"][0]["text"]


def test_the_cameras_pages_show_the_look_notes():
    from pathlib import Path
    js = Path(routes.__file__).resolve().parents[1] / "static" / "js"
    assert "x.looks" in (js / "page-cameras.js").read_text(encoding="utf-8")
    assert "f.looks" in (js / "page-cameras-add.js").read_text(encoding="utf-8")
