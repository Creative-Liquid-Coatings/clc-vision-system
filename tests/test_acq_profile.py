"""Shared SFNC profile application: write order, selectors, tolerance, missing features, hash."""
import pytest

from clcvision.acquisition.genicam_profile import apply_features, flatten, plan


class FakeNodes:
    """Dict-backed node map with kinds, increments, selectors and an optional write-ignoring node."""

    def __init__(self):
        self.log = []
        self.spec = {
            "PixelFormat": ("enum", None), "Width": ("int", 16), "Height": ("int", 2), "OffsetX": ("int", 4),
            "OffsetY": ("int", 2), "ExposureAuto": ("enum", None), "ExposureTime": ("float", 35.0),
            "GainAuto": ("enum", None), "Gain": ("float", None), "BalanceWhiteAuto": ("enum", None),
            "BalanceRatioSelector": ("enum", None), "BalanceRatio": ("float", None), "Gamma": ("float", None),
            "TriggerSelector": ("enum", None), "TriggerMode": ("enum", None), "TriggerSource": ("enum", None),
            "TriggerActivation": ("enum", None), "LineDebouncerTime": ("float", None), "LineSelector": ("enum", None),
            "DeviceUserID": ("str", None),
        }
        self.values = {"TriggerSelector": "FrameStart", "TriggerMode": "On", "TriggerSource": "Line1",
                       "BalanceRatioSelector": "Red", "LineSelector": "Line1"}
        self.selected = {}
        self.ignore = set()

    def _slot(self, name):
        if name == "BalanceRatio":
            return (name, self.values.get("BalanceRatioSelector"))
        return (name, None)

    def available(self, name):
        return name in self.spec

    def writable(self, name):
        return name in self.spec

    def kind(self, name):
        return self.spec[name][0]

    def increment(self, name):
        return self.spec[name][1]

    def read(self, name):
        return self.selected.get(self._slot(name), self.values.get(name))

    def write(self, name, value):
        self.log.append((name, value))
        if name in self.ignore:
            return
        kind, inc = self.spec[name]
        if kind == "float" and inc:
            value = round(value / inc) * inc
        if kind == "int" and inc:
            value = int(round(value / inc) * inc)
        if name == "BalanceRatio":
            self.selected[self._slot(name)] = value
        else:
            self.values[name] = value


def _index(log, item):
    return log.index(item)


def test_safe_write_order_and_implicit_steps():
    nodes = FakeNodes()
    features = {"TriggerMode": "On", "Gain": 6.0, "ExposureTime": 910.0, "PixelFormat": "Mono8", "Width": 1280,
                "OffsetX": 8, "Gamma": 1.0, "TriggerSource": "Software", "BalanceRatio": {"Red": 1.4, "Blue": 1.8}}
    applied = apply_features(nodes, features)
    assert applied.ok, applied.mismatches
    log = nodes.log
    assert log[:2] == [("TriggerSelector", "FrameStart"), ("TriggerMode", "Off")]
    assert _index(log, ("PixelFormat", "Mono8")) < _index(log, ("OffsetX", 0)) < _index(log, ("Width", 1280)) \
        < _index(log, ("OffsetX", 8))
    assert _index(log, ("ExposureAuto", "Off")) < _index(log, ("ExposureTime", 910.0))
    assert _index(log, ("GainAuto", "Off")) < _index(log, ("Gain", 6.0))
    assert _index(log, ("BalanceWhiteAuto", "Off")) < _index(log, ("BalanceRatioSelector", "Blue")) \
        < _index(log, ("Gamma", 1.0))
    on = _index(log, ("TriggerMode", "On"))              # last real write; read-back only re-selects selectors
    assert all(i < on for i, entry in enumerate(log) if entry != ("TriggerMode", "On")
               and not entry[0].endswith("Selector"))
    assert _index(log, ("TriggerSource", "Software")) < on
    assert applied.read_back["BalanceRatio"] == {"Red": 1.4, "Blue": 1.8}


def test_tolerance_uses_increments_and_half_percent():
    nodes = FakeNodes()
    applied = apply_features(nodes, {"ExposureTime": 900.0, "Width": 1281, "Gamma": 1.004})
    assert applied.ok, applied.mismatches                   # 910 us (inc 35), 1280 px (inc 16), 0.4 %
    assert applied.read_back["Width"] == 1280 and applied.read_back["ExposureTime"] == pytest.approx(910.0)


def test_missing_and_ignored_features_are_mismatches():
    nodes = FakeNodes()
    nodes.ignore.add("Gain")
    applied = apply_features(nodes, {"Gain": 6.0, "ChunkModeActive": True, "BalanceRatio[Red]": 1.5})
    assert set(applied.mismatches) == {"Gain", "ChunkModeActive"}
    assert applied.mismatches["ChunkModeActive"] == (True, None) and applied.read_back["ChunkModeActive"] is None
    assert not applied.ok


def test_trigger_mode_restored_when_not_requested():
    nodes = FakeNodes()
    apply_features(nodes, {"ExposureTime": 1000.0})
    assert nodes.values["TriggerMode"] == "On"
    assert ("TriggerMode", "Off") in nodes.log


def test_hash_depends_only_on_read_back_values():
    a = apply_features(FakeNodes(), {"Gamma": 1.0, "Gain": 2.0})
    b = apply_features(FakeNodes(), {"Gain": 2.0, "Gamma": 1.0})
    c = apply_features(FakeNodes(), {"Gain": 3.0, "Gamma": 1.0})
    assert a.settings_sha256 == b.settings_sha256 != c.settings_sha256


def test_flatten_and_plan():
    flat = flatten({"LineDebouncerTime[Line1]": 10.0, "Zeta": 1, "PixelFormat": "Mono8", "TriggerMode": "On"})
    assert flat[0].selector == ("LineSelector", "Line1")
    assert [s.name for s in plan(flat)] == ["PixelFormat", "LineDebouncerTime", "Zeta", "TriggerMode"]
