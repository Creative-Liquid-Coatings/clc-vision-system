"""Lane PIN: what an imaging profile is, and how programs record it (one-click builder, Make program, Save settings
to program)."""
from __future__ import annotations

from clcvision.fleet import imaging as pin
from clcvision.inspect.auto_build import pin_imaging
from clcvision.model.program import AimSpec, CameraRole, Program

UVC_STATE = {"Brightness": 0, "Contrast": 50, "Hue": 0, "Saturation": 64, "Sharpness": 50, "Gamma": 300,
             "WhiteBalanceTemperature": 4600, "BalanceWhiteAuto": "Off", "BacklightCompensation": 1, "Gain": 0,
             "Pan": 12, "Tilt": -3, "Zoom": 4000, "Roll": 0, "Iris": 2, "ExposureTime": 15625.0, "ExposureAuto": "Off",
             "Focus": 8000, "FocusAuto": "Continuous"}


def _ctl(value, lo=0, hi=100, auto=None):
    c = {"value": value, "min": lo, "max": hi, "step": 1, "default": lo}
    if auto is not None:
        c.update(auto_capable=True, auto=auto)
    return c


def test_a_moving_camera_pins_picture_settings_never_the_aim():
    got = pin.imaging_part(UVC_STATE, moving=True)
    assert set(got) == {"Brightness", "Contrast", "Hue", "Saturation", "Sharpness", "Gamma", "WhiteBalanceTemperature",
                        "BalanceWhiteAuto", "BacklightCompensation", "Gain", "ExposureTime", "ExposureAuto"}
    for never in ("Pan", "Tilt", "Zoom", "Roll", "Iris", "Focus", "FocusAuto"):
        assert never not in got


def test_a_fixed_camera_pins_its_focus_too_but_not_a_value_under_an_automatic_mode():
    got = pin.imaging_part(UVC_STATE, moving=False)
    assert got["FocusAuto"] == "Continuous" and "Focus" not in got      # autofocus: the camera's own value
    state = {**UVC_STATE, "ExposureAuto": "Continuous", "FocusAuto": "Off"}
    got = pin.imaging_part(state, moving=False)
    assert "ExposureTime" not in got and got["ExposureAuto"] == "Continuous"
    assert got["Focus"] == 8000 and got["FocusAuto"] == "Off"


def test_from_the_cameras_controls_usb_and_genicam():
    usb = {"controls": {"Pan": _ctl(0, -170, 170), "Zoom": _ctl(0, 0, 16384), "Gain": _ctl(3),
                        "ExposureTime": {**_ctl(-6, -13, -1, auto=False), "value_us": 15625.0},
                        "Focus": _ctl(8000, 0, 16384, auto=True)}}
    assert pin.imaging_from_info(usb) == {"Gain": 3, "ExposureTime": 15625.0, "ExposureAuto": "Off"}
    webcam = {"controls": {"Pan": _ctl(0, 0, 0), "Zoom": _ctl(0, 0, 0), "Focus": _ctl(40, 0, 255, auto=False)},
              "capabilities": {"ptz": False}}
    assert pin.imaging_from_info(webcam) == {"Focus": 40, "FocusAuto": "Off"}       # fixed: focus is imaging
    gige = {"genicam": True, "controls": {
        "ExposureTime": {"writable": True, "value": 800.0}, "ExposureAuto": {"writable": True, "value": "Off"},
        "Gain": {"writable": True, "value": 6.0}, "Width": {"writable": True, "value": 1024},
        "GevSCPSPacketSize": {"writable": True, "value": 9000}, "BlackLevel": {"writable": True, "value": 2.0}}}
    assert pin.imaging_from_info(gige) == {"ExposureTime": 800.0, "ExposureAuto": "Off", "Gain": 6.0,
                                           "BlackLevel": 2.0}


def test_merge_replaces_whole_groups():
    old = {"Pan": 1, "ExposureTime": 800.0, "Gain": 4.0, "Width": 640}
    got = pin.merge(old, {"ExposureAuto": "Continuous", "GainAuto": "Off", "Gain": 0.0})
    assert got == {"Pan": 1, "Width": 640, "ExposureAuto": "Continuous", "GainAuto": "Off", "Gain": 0.0}


def _program():
    aim = AimSpec(camera_role="main", target_tool="locator", pan_px_per_deg=10.0, tilt_px_per_deg=10.0, zoom=8000)
    return Program(number=900, name="t", tools=[], cameras=[
        CameraRole(role="main", features={"Pan": 0, "Tilt": -30, "Zoom": 0, "FocusAuto": "Continuous"}),
        CameraRole(role="shot_01", aim=aim), CameraRole(role="shot_02", aim=aim.model_copy()),
        CameraRole(role="side", features={"ExposureTime": 500.0})])


def test_the_one_click_builder_pins_the_main_role_and_every_close_up_of_its_camera():
    imaging = pin.imaging_part(UVC_STATE, moving=True)
    prog, rec = pin_imaging(_program(), "main", imaging, source="one-click builder", serial="UVC-HD")
    main = prog.camera("main") if hasattr(prog, "camera") else prog.cameras[0]
    assert main.features == {"Pan": 0, "Tilt": -30, "Zoom": 0, "FocusAuto": "Continuous", **imaging}
    for c in prog.cameras[1:3]:
        assert c.features == imaging and c.aim.features == {}              # aim.py keeps writing only the aim
    assert prog.cameras[3].features == {"ExposureTime": 500.0}             # another camera's role: untouched
    entry = prog.resources[pin.PIN_KEY]
    assert entry["roles"] == ["main", "shot_01", "shot_02"] and entry["camera"] == "UVC-HD"
    assert entry["rules"] == pin.RULES and entry["source"] == "one-click builder"
    assert pin.pinned_roles(prog) == {"main", "shot_01", "shot_02"}
    assert rec["keys"] == sorted(imaging) and rec["roles"] == ["main", "shot_01", "shot_02"]


def test_nothing_read_from_the_camera_changes_nothing():
    prog = _program()
    out, rec = pin_imaging(prog, "main", {}, source="one-click builder", serial=None)
    assert out is prog and rec["keys"] == [] and pin.pinned_roles(out) == set()


def test_old_programs_are_not_pinned():
    assert pin.pinned_roles(_program()) == set()


def test_differences_follow_the_drivers_matching_and_skip_what_the_camera_lacks():
    want = {"ExposureAuto": "Off", "ExposureTime": 15625.0, "Gain": 0, "Hue": 0}
    got = {"ExposureAuto": "Off", "ExposureTime": 15625.0, "Gain": 10}
    assert pin.differences(want, got) == {"Gain": (0, 10)}
    assert pin.with_partners(want, {"ExposureTime"}) == {"ExposureTime": 15625.0, "ExposureAuto": "Off"}
    assert pin.with_partners({"BalanceWhiteAuto": "Off", "WhiteBalanceTemperature": 5200},
                             {"BalanceWhiteAuto"}) == {"BalanceWhiteAuto": "Off", "WhiteBalanceTemperature": 5200}
