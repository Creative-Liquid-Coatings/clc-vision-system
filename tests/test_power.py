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


def test_serve_opts_out_before_the_runtime_starts(monkeypatch, tmp_path):
    import clcvision.__main__ as main

    calls = []
    monkeypatch.setattr(main, "disable_power_throttling", lambda: calls.append("power") or True)
    # cmd_serve now runs the shared start-up (clcvision.ops.serve.run): keep its process-wide log setup out of
    # the test process and point it at a temporary data folder, never the station's
    monkeypatch.setattr("clcvision.ops.logs.setup", lambda data_dir, **kw: tmp_path / "logs")
    monkeypatch.setenv("CLCV_DATA", str(tmp_path))      # restored after the test (cmd_serve sets it from --data)

    def stop_here(settings):
        calls.append("runtime")
        raise RuntimeError("stop")
    monkeypatch.setattr("clcvision.app_context.build_runtime", stop_here)
    args = type("A", (), {"data": str(tmp_path), "port": None, "host": None, "no_seed": True})()
    try:
        main.cmd_serve(args)
    except RuntimeError:
        pass
    assert calls == ["power", "runtime"]
