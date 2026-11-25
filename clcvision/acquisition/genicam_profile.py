"""GenICam (SFNC) profile application shared by the pylon and GenTL drivers.

Why one implementation: the safe write order, selector handling, implicit auto-off steps and the read-back
comparison are what make a camera's state provable (lane 06 section 4.2: write -> read back -> compare,
respecting increments -> hash). They must behave identically for every vendor, and they can be unit-tested
without hardware through the NodeAccess adapter.

Profile feature syntax (CameraProfile.features, SFNC names):
* plain values: {"ExposureTime": 900.0, "PixelFormat": "Mono8", "TriggerMode": "On"}
* selector-qualified keys: {"BalanceRatio[Red]": 1.42} writes BalanceRatioSelector = Red, then BalanceRatio
* selector maps: {"BalanceRatio": {"Red": 1.42, "Blue": 1.81}} (same, read back as a map)

Write order: TriggerMode Off (FrameStart) while configuring; PixelFormat; binning/decimation; offsets to 0, then
Width/Height, then OffsetX/OffsetY; ExposureAuto Off -> ExposureTime; GainAuto Off -> Gain; BlackLevel;
BalanceWhiteAuto Off -> BalanceRatio per selector; Gamma; any other feature (alphabetical); then TriggerSelector,
TriggerSource, TriggerActivation, TriggerDelay and TriggerMode last (restored to its previous value when the
profile does not set it). Features the camera lacks are skipped and reported as mismatches with read-back None.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from .base import AppliedSettings
from .common import REL_TOLERANCE, settings_digest, values_match

SELECTOR_OF: dict[str, str] = {
    "BalanceRatio": "BalanceRatioSelector", "Gain": "GainSelector", "BlackLevel": "BlackLevelSelector",
    "TriggerMode": "TriggerSelector", "TriggerSource": "TriggerSelector", "TriggerActivation": "TriggerSelector",
    "TriggerDelay": "TriggerSelector", "LineMode": "LineSelector", "LineSource": "LineSelector",
    "LineInverter": "LineSelector", "LineDebouncerTime": "LineSelector",
}
_ORDER = ("PixelFormat", "BinningHorizontal", "BinningVertical", "DecimationHorizontal", "DecimationVertical",
          "Width", "Height", "OffsetX", "OffsetY", "ReverseX", "ReverseY", "ExposureMode", "ExposureAuto",
          "ExposureTime", "GainSelector", "GainAuto", "Gain", "BlackLevelSelector", "BlackLevel", "BalanceWhiteAuto",
          "BalanceRatioSelector", "BalanceRatio", "Gamma")
_TRIGGER = ("TriggerSelector", "TriggerSource", "TriggerActivation", "TriggerDelay", "TriggerMode")
_AUTO_OFF = {"ExposureTime": ("ExposureAuto", "Off"), "Gain": ("GainAuto", "Off"),
             "BalanceRatio": ("BalanceWhiteAuto", "Off")}
_GEOMETRY = ("Width", "Height", "OffsetX", "OffsetY")
_QUALIFIED = re.compile(r"^(\w+)\[(\w+)\]$")


class NodeAccess(Protocol):
    """Minimal GenApi node-map adapter (pypylon parameters, genicam.genapi nodes, or a test fake)."""

    def available(self, name: str) -> bool: ...
    def writable(self, name: str) -> bool: ...
    def kind(self, name: str) -> str: ...            # "float" | "int" | "enum" | "bool" | "str" | "command" | "other"
    def read(self, name: str) -> Any: ...
    def write(self, name: str, value: Any) -> None: ...
    def increment(self, name: str) -> float | None: ...


@dataclass(frozen=True)
class Setting:
    key: str                              # reporting key, e.g. "ExposureTime" or "BalanceRatio[Red]"
    name: str                             # node name
    selector: tuple[str, str] | None      # (selector node, selector value)
    value: Any
    path: tuple[str, ...]                 # where the read-back goes in the result map


def flatten(features: Mapping[str, Any]) -> list[Setting]:
    """Expand selector maps and qualified keys into individual node writes."""
    out: list[Setting] = []
    for key, value in features.items():
        match = _QUALIFIED.match(key)
        if match:
            name, sel = match.groups()
            out.append(Setting(key, name, (SELECTOR_OF.get(name, name + "Selector"), sel), value, (key,)))
        elif isinstance(value, Mapping):
            for sel, sub in value.items():
                out.append(Setting(f"{key}[{sel}]", key, (SELECTOR_OF.get(key, key + "Selector"), str(sel)), sub,
                                   (key, str(sel))))
        else:
            out.append(Setting(key, key, None, value, (key,)))
    return out


def plan(settings: list[Setting]) -> list[Setting]:
    """Settings in the safe write order (see module docstring)."""
    def rank(s: Setting) -> tuple[int, str, str]:
        if s.name in _TRIGGER:
            return (len(_ORDER) + 1 + _TRIGGER.index(s.name), s.name, s.key)
        if s.name in _ORDER:
            return (_ORDER.index(s.name), s.name, s.key)
        return (len(_ORDER), s.name, s.key)
    return sorted(settings, key=rank)


def apply_features(nodes: NodeAccess, features: Mapping[str, Any]) -> AppliedSettings:
    """Write the features in the safe order, read every one back, compare and hash the read-back."""
    settings = flatten(features)
    names = {s.name for s in settings}
    previous_trigger = _trigger_off(nodes)
    offsets_cleared = False
    for s in plan(settings):
        if s.name in _GEOMETRY and not offsets_cleared:
            # Offsets to 0 first: the maximum Width/Height shrinks while an offset is set.
            for offset in ("OffsetX", "OffsetY"):
                _try_write(nodes, offset, 0)
            offsets_cleared = True
        auto = _AUTO_OFF.get(s.name)
        if auto and auto[0] not in names:
            _try_write(nodes, auto[0], auto[1])
        if not nodes.available(s.name):
            continue
        if s.selector and not _try_write(nodes, *s.selector):
            continue
        _try_write(nodes, s.name, s.value)
    if previous_trigger is not None and "TriggerMode" not in names:
        _select(nodes, ("TriggerSelector", "FrameStart"))
        _try_write(nodes, "TriggerMode", previous_trigger)

    read_back: dict[str, Any] = {}
    mismatches: dict[str, tuple[Any, Any]] = {}
    for s in settings:
        actual = _read(nodes, s)
        target: dict[str, Any] = read_back
        for part in s.path[:-1]:
            target = target.setdefault(part, {})
        target[s.path[-1]] = actual
        kind = nodes.kind(s.name) if actual is not None else "other"
        inc = nodes.increment(s.name) if actual is not None else None
        rel = 0.0 if kind == "int" else REL_TOLERANCE
        if not values_match(s.value, actual, rel_tol=rel, abs_tol=inc or 0.0):
            mismatches[s.key] = (s.value, actual)
    return AppliedSettings(requested=copy.deepcopy(dict(features)), read_back=read_back, mismatches=mismatches,
                           settings_sha256=settings_digest(read_back))


def _trigger_off(nodes: NodeAccess) -> Any:
    """Switch FrameStart triggering off while configuring; returns the previous mode (None if unknown)."""
    if not nodes.available("TriggerMode"):
        return None
    _select(nodes, ("TriggerSelector", "FrameStart"))
    try:
        previous = nodes.read("TriggerMode")
    except Exception:  # noqa: BLE001 - an unreadable mode is simply not restored
        previous = None
    _try_write(nodes, "TriggerMode", "Off")
    return previous


def _select(nodes: NodeAccess, selector: tuple[str, str]) -> None:
    if nodes.available(selector[0]):
        _try_write(nodes, *selector)


def _try_write(nodes: NodeAccess, name: str, value: Any) -> bool:
    """Write if possible; failures surface later as read-back mismatches, never as half-handled exceptions."""
    try:
        if not nodes.available(name) or not nodes.writable(name):
            return False
        nodes.write(name, value)
        return True
    except Exception:  # noqa: BLE001
        return False


def _read(nodes: NodeAccess, s: Setting) -> Any:
    try:
        if not nodes.available(s.name):
            return None
        if s.selector:
            if not nodes.available(s.selector[0]):
                return None
            nodes.write(s.selector[0], s.selector[1])
        return nodes.read(s.name)
    except Exception:  # noqa: BLE001 - unreadable counts as a mismatch
        return None


# ---------------------------------------------------------------------- settings panel (what the camera supports)
CONTROL_FEATURES: tuple[tuple[str, str, str], ...] = (
    ("ExposureTime", "camera", "us"), ("Gain", "camera", "dB"), ("BlackLevel", "image", ""), ("Gamma", "image", ""),
    ("BalanceWhiteAuto", "colour", ""), ("PixelFormat", "format", ""), ("Width", "format", "px"),
    ("Height", "format", "px"), ("BinningHorizontal", "format", ""), ("AcquisitionFrameRate", "format", "fps"),
    ("TriggerMode", "trigger", ""), ("TriggerSource", "trigger", ""), ("TriggerActivation", "trigger", ""),
    ("TriggerDelay", "trigger", "us"), ("GevSCPSPacketSize", "network", "bytes"),
    ("GevSCPD", "network", "ticks"), ("DeviceLinkThroughputLimit", "network", "B/s"),
)
"""Features shown in the live view's settings panel, in this order, when the camera has them."""
_AUTO_OF = {"ExposureTime": "ExposureAuto", "Gain": "GainAuto"}


def describe_controls(nodes: NodeAccess) -> dict[str, dict[str, Any]]:
    """Settings panel entries for the features this camera supports (missing ones are simply not listed).

    Numbers: {kind, value, min, max, step, unit, writable}; enumerations: {kind "enum", value, entries}; auto pairs
    (ExposureAuto / GainAuto) become auto_capable / auto flags on their value feature. limits() and entries() are
    optional NodeAccess extensions; without them a number is shown read-only."""
    out: dict[str, dict[str, Any]] = {}
    _select(nodes, ("TriggerSelector", "FrameStart"))
    for name, group, unit in CONTROL_FEATURES:
        try:
            if not nodes.available(name):
                continue
            kind = nodes.kind(name)
            value = nodes.read(name)
        except Exception:  # noqa: BLE001 - an unreadable feature is left out
            continue
        entry: dict[str, Any] = {"kind": kind, "value": value, "group": group, "unit": unit,
                                 "writable": bool(nodes.writable(name)), "default": value}
        if kind in ("int", "float"):
            limits = getattr(nodes, "limits", None)
            lo_hi = limits(name) if callable(limits) else None
            if lo_hi is None:
                entry["writable"] = False
                lo_hi = (value, value)
            entry["min"], entry["max"] = lo_hi
            entry["step"] = nodes.increment(name) or (1 if kind == "int" else None)
        elif kind == "enum":
            entries = getattr(nodes, "entries", None)
            entry["entries"] = list(entries(name)) if callable(entries) else [value]
        else:
            continue
        auto = _AUTO_OF.get(name)
        if auto and nodes.available(auto):
            try:
                entry["auto_capable"] = True
                entry["auto"] = str(nodes.read(auto)) != "Off"
            except Exception:  # noqa: BLE001
                entry["auto_capable"] = False
        out[name] = entry
    return out


def controls_view(nodes: NodeAccess, *, device: str = "", path: str = "") -> dict[str, Any]:
    """The controls() answer of a GenICam handle (same shape as the USB and network handles)."""
    ctl = describe_controls(nodes)
    fmt = {k: ctl[n]["value"] for k, n in (("width", "Width"), ("height", "Height"), ("pixel_format", "PixelFormat"))
           if n in ctl}
    return {"device": device, "path": path, "modes": [], "format": fmt, "controls": ctl, "genicam": True,
            "note": "Only the settings this camera reports are shown. Changes are written now and read back; "
                    "use Save settings to program to keep them."}
