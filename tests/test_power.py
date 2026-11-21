"""The station opts out of Windows power throttling (EcoQoS): on a hybrid CPU a throttled server ran 3-5x slower."""
import sys

from clcvision.runtime import power


def test_station_process_is_not_power_throttled():
    if sys.platform != "win32":
        assert power.disable_power_throttling() is False
        assert power.power_throttling_state() is None
        return
    assert power.disable_power_throttling() is True
    assert power.power_throttling_state() == {"control_mask": 1, "state_mask": 0}


def test_serve_opts_out_before_the_runtime_starts(monkeypatch):
    import clcvision.__main__ as main

    calls = []
    monkeypatch.setattr(main, "disable_power_throttling", lambda: calls.append("power") or True)

    def stop_here(settings):
        calls.append("runtime")
        raise RuntimeError("stop")
    monkeypatch.setattr("clcvision.app_context.build_runtime", stop_here)
    args = type("A", (), {"data": None, "port": None, "host": None, "no_seed": True})()
    try:
        main.cmd_serve(args)
    except RuntimeError:
        pass
    assert calls == ["power", "runtime"]
