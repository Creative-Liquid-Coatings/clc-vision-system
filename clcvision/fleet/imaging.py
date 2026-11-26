"""The station owns its camera's image (lane PIN, 2026-11-25).

Why (live station, 21:13-21:20): program No.102 judged the good part OK 9 of 10 times. The station was restarted; in
the 6 s gap another program on this PC held the PTZ camera, and afterwards every picture was ~13 % brighter and No.102
judged "Mounting hole 1" NG 19 of 20 times on the same good part. No.102's camera profile pinned only Pan / Tilt / Zoom /
FocusAuto, the camera had no station default, and nothing noticed that someone else had changed the exposure.

The rules (one place, used by the builders, Save settings to program and the station):

* An imaging profile is the camera's full picture state: exposure mode + time, gain mode + value, white balance mode +
  temperature, brightness, contrast, saturation, hue, sharpness, gamma, backlight compensation (USB / DirectShow
  names), or for GenICam cameras ExposureAuto / ExposureTime, GainAuto / Gain, BlackLevel, Gamma, BalanceWhiteAuto /
  BalanceRatio and the like. Focus belongs to it only on a camera that does not move (pan / tilt / zoom): on a PTZ
  camera the focus is the aim's job, like Pan / Tilt / Zoom / Roll / Iris, which are never part of it.
* A value under an automatic mode is not pinned (ExposureAuto Continuous: the camera sets the time itself, and writing
  the time would switch the exposure to manual). The write order stays the drivers' own (uvc.py / dshow.py: auto off
  before the manual value, white balance temperature after BalanceWhiteAuto Off).
* Programs carry it in each camera role's features (the main role and every aimed close-up role of the same camera),
  and resources["imaging_pin"] says which roles were pinned, from which camera, when, by which rules. The station is
  strict only for pinned roles: a pinned imaging setting the camera does not take is NOT READY, also in Test mode.
"""
from __future__ import annotations

from typing import Any

from .store import utc_now

RULES = "pin-1"
PIN_KEY = "imaging_pin"

UVC_IMAGING = ("ExposureAuto", "ExposureTime", "GainAuto", "Gain", "BalanceWhiteAuto", "WhiteBalanceTemperature",
               "Brightness", "Contrast", "Saturation", "Hue", "Sharpness", "Gamma", "BacklightCompensation")
GENICAM_IMAGING = ("ExposureMode", "ExposureAuto", "ExposureTime", "ExposureTimeAbs", "ExposureTimeRaw", "GainAuto",
                   "GainSelector", "Gain", "GainRaw", "BlackLevelSelector", "BlackLevel", "BlackLevelRaw", "GammaEnable",
                   "Gamma", "BalanceWhiteAuto", "BalanceRatioSelector", "BalanceRatio", "BalanceRatioAbs",
                   "LightSourcePreset", "LightSourceSelector", "Sharpness", "SharpnessEnable")
FIXED_ONLY = ("FocusAuto", "Focus")
"""Imaging on a camera that does not move; on a PTZ camera the focus follows the aim and is never pinned."""
NEVER = frozenset({"Pan", "Tilt", "Zoom", "Roll", "Iris", "GevSCPSPacketSize", "GevSCPD", "DeviceLinkThroughputLimit"})
IMAGING = frozenset(UVC_IMAGING) | frozenset(GENICAM_IMAGING)

AUTO_OF = {"ExposureTime": "ExposureAuto", "ExposureTimeAbs": "ExposureAuto", "ExposureTimeRaw": "ExposureAuto",
           "Gain": "GainAuto", "GainRaw": "GainAuto", "WhiteBalanceTemperature": "BalanceWhiteAuto",
           "BalanceRatio": "BalanceWhiteAuto", "BalanceRatioAbs": "BalanceWhiteAuto", "Focus": "FocusAuto"}
"""Manual value -> the automatic mode that owns it."""
AUTOS = frozenset(AUTO_OF.values())


def _group(name: str) -> str:
    """Settings that belong together: a value and its automatic mode (and the selectors of that value)."""
    if name in AUTOS:
        return name
    if name in AUTO_OF:
        return AUTO_OF[name]
    if name.startswith("BalanceRatio") or name.startswith("LightSource"):
        return "BalanceWhiteAuto"
    if name.startswith("BlackLevel"):
        return "BlackLevel"
    return name


def is_auto(value: Any) -> bool:
    return str(value).strip().lower() in ("continuous", "once", "on", "true", "1", "auto")


def is_imaging(name: str, moving: bool) -> bool:
    if name in NEVER:
        return False
    if name in FIXED_ONLY:
        return not moving
    return name in IMAGING


def imaging_part(features: dict[str, Any] | None, moving: bool) -> dict[str, Any]:
    """The imaging settings among features (program features, a station default, a read-back), without the manual
    values an automatic mode owns."""
    out = {k: v for k, v in (features or {}).items() if is_imaging(k, moving)}
    for value, auto in AUTO_OF.items():
        if value in out and auto in out and is_auto(out[auto]):
            out.pop(value)
    return out


def moves(controls: dict[str, Any] | None) -> bool:
    """A camera with an adjustable pan, tilt or zoom (DirectShow ranges; a fixed webcam reports min == max)."""
    for k in ("Pan", "Tilt", "Zoom"):
        c = (controls or {}).get(k)
        if isinstance(c, dict):
            lo, hi = c.get("min"), c.get("max")
            if lo is None or hi is None or hi != lo:
                return True
    return False


def imaging_from_info(info: dict[str, Any] | None) -> dict[str, Any]:
    """The camera's current imaging state from fleet.controls() (USB / DirectShow or a GenICam settings panel)."""
    info = dict(info or {})
    controls = info.get("controls") or {}
    if info.get("genicam"):
        from .station_defaults import genicam_features
        feats = genicam_features(controls)
    else:
        from ..acquisition.dshow import features_from_controls
        try:
            feats = features_from_controls(controls)
        except (KeyError, TypeError, AttributeError):
            feats = {}
    caps = info.get("capabilities") or {}
    moving = bool(caps.get("ptz")) if "ptz" in caps else moves(controls)
    return imaging_part(feats, moving)


def read_camera_imaging(fleet: Any, serial: str | None) -> dict[str, Any]:
    """What the builders record: the camera's imaging state now ({} when it cannot be read)."""
    if not serial or fleet is None or not callable(getattr(fleet, "controls", None)):
        return {}
    try:
        return imaging_from_info(fleet.controls(serial))
    except Exception:  # noqa: BLE001 - a camera without readable settings: the program keeps its other settings
        return {}


def merge(features: dict[str, Any] | None, imaging: dict[str, Any]) -> dict[str, Any]:
    """features with imaging laid over it: every group the imaging sets replaces that group (an ExposureAuto
    Continuous from the camera removes an older manual ExposureTime)."""
    groups = {_group(k) for k in imaging}
    out = {k: v for k, v in (features or {}).items() if _group(k) not in groups or k in imaging}
    out.update(imaging)
    return out


def pin_program(program: Any, role: str, imaging: dict[str, Any], *, source: str, serial: str | None = None) -> Any:
    """The program with imaging recorded for role and for every aimed close-up role taken with role's camera, and
    resources["imaging_pin"] naming them. Returns a copy; an empty imaging changes nothing."""
    if not imaging:
        return program
    roles: list[str] = []
    cams = []
    for c in program.cameras:
        if c.role == role or (c.aim is not None and c.aim.camera_role == role):
            roles.append(c.role)
            c = c.model_copy(update={"features": merge(c.features, imaging)})
        cams.append(c)
    old = dict((program.resources or {}).get(PIN_KEY) or {})
    pinned = sorted(set(old.get("roles") or []) | set(roles))
    entry = {"rules": RULES, "roles": pinned, "source": source, "camera": serial, "at": utc_now(),
             "keys": sorted(imaging)}
    return program.model_copy(update={"cameras": cams, "resources": {**dict(program.resources or {}), PIN_KEY: entry}})


def pinned_roles(program: Any) -> set[str]:
    entry = (getattr(program, "resources", None) or {}).get(PIN_KEY)
    if not isinstance(entry, dict):
        return set()
    return {str(r) for r in entry.get("roles") or []}


def matches(name: str, want: Any, got: Any, controls: dict[str, Any] | None = None) -> bool:
    """A read-back equals the setting asked for (USB: DirectShow steps and the log2 exposure; else the common rule)."""
    if got is None:
        return False
    if name in AUTOS:
        return is_auto(want) == is_auto(got)
    if isinstance(want, str) or isinstance(got, str):
        return str(want) == str(got)
    if controls is not None:
        from ..acquisition.uvc import control_matches
        return control_matches(name, want, got, controls)
    from ..acquisition.common import values_match
    try:
        return bool(values_match(want, got))
    except Exception:  # noqa: BLE001
        return bool(want == got)


def differences(want: dict[str, Any], got: dict[str, Any], controls: dict[str, Any] | None = None) \
        -> dict[str, tuple[Any, Any]]:
    """Settings of want the camera reports differently. A setting the camera does not report at all (not supported
    by this camera) is not a difference: it can never be checked."""
    out: dict[str, tuple[Any, Any]] = {}
    for k, v in want.items():
        if k in got and not matches(k, v, got.get(k), controls):
            out[k] = (v, got.get(k))
    return out


def with_partners(want: dict[str, Any], keys: Any) -> dict[str, Any]:
    """The settings to write back for keys: each key with its automatic mode (the driver writes the mode first, so the
    manual value lands) and the manual value of a mode that changed (turning auto-WB off resets the temperature)."""
    out: dict[str, Any] = {}
    for k in keys:
        if k not in want:
            continue
        out[k] = want[k]
        auto = AUTO_OF.get(k)
        if auto and auto in want:
            out[auto] = want[auto]
        for value, a in AUTO_OF.items():
            if a == k and value in want:
                out[value] = want[value]
    return out
