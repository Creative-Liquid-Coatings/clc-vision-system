"""Keep the station process out of Windows power throttling (EcoQoS, "efficiency mode").

Windows 11 on hybrid CPUs (P- and E-cores) may throttle a hidden background process, so its threads run on E-cores at a
low clock. On CLC03-IT017 (Intel i9-12950HX, Balanced power plan) the watchdog-started server ran 3-5x slower than the
same code in a foreground process (measured 2026-11-21, program 2 on the 1080p USB camera):

- pattern locator: 100-160 ms throttled vs 30 ms opted out;
- image-quality gate: 9 ms vs 2.5 ms;
- lossless PNG evidence: 360 ms vs 95 ms;
- trigger-to-result cycle: 560 ms vs 156 ms.

This was also the unexplained "locator 110 ms standalone vs 260-300 ms inside the server" of 2026-11-19.
A vision station is latency-critical, so the server opts out of execution-speed throttling at start-up.
No effect on other platforms.
"""
from __future__ import annotations

import logging
import sys

log = logging.getLogger(__name__)

_PROCESS_POWER_THROTTLING = 4          # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
_EXECUTION_SPEED = 0x1                 # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
_VERSION = 1                           # PROCESS_POWER_THROTTLING_CURRENT_VERSION


def _kernel32():  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    class State(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    for fn in (k32.SetProcessInformation, k32.GetProcessInformation):
        fn.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        fn.restype = wintypes.BOOL
    return ctypes, k32, State


def disable_power_throttling() -> bool:
    """Opt this process out of execution-speed throttling. True when Windows accepted it; False elsewhere."""
    if sys.platform != "win32":
        return False
    try:
        ctypes, k32, State = _kernel32()
        state = State(_VERSION, _EXECUTION_SPEED, 0)      # control execution speed; state 0 = never throttle
        ok = bool(k32.SetProcessInformation(k32.GetCurrentProcess(), _PROCESS_POWER_THROTTLING,
                                            ctypes.byref(state), ctypes.sizeof(state)))
        if not ok:
            log.warning("could not opt out of Windows power throttling (error %s)", ctypes.get_last_error())
        return ok
    except Exception:  # noqa: BLE001 - an old Windows without the API must still run the station
        log.warning("Windows power throttling opt-out failed", exc_info=True)
        return False


def power_throttling_state() -> dict[str, int] | None:
    """ControlMask / StateMask of this process (diagnostics and tests); None off Windows or on error."""
    if sys.platform != "win32":
        return None
    try:
        ctypes, k32, State = _kernel32()
        state = State(_VERSION, 0, 0)
        if not k32.GetProcessInformation(k32.GetCurrentProcess(), _PROCESS_POWER_THROTTLING,
                                         ctypes.byref(state), ctypes.sizeof(state)):
            return None
        return {"control_mask": int(state.ControlMask), "state_mask": int(state.StateMask)}
    except Exception:  # noqa: BLE001
        return None
