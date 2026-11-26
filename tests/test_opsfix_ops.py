"""OPSFIX: restore without the watchdog brings the station back (QA4-B M1), "Clean up now" is audited as the person
who pressed it (QA4-B m9), and every entry point runs the same ops start-up (TIDYB B60)."""
from __future__ import annotations

import datetime as dt
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from clcvision.ops import serve as serve_mod
from clcvision.ops.janitor import RetentionJanitor
from clcvision.ops.services import OpsServices

ROOT = Path(__file__).resolve().parents[1]


class Audit:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def log(self, event, user, details=None):
        self.rows.append((event, user, dict(details or {})))


def _ops(tmp_path, audit=None) -> OpsServices:
    ctx = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, station_id="s1"), audit=audit or Audit(),
                          station=None, fleet=None)
    return OpsServices(ctx)


# ---------------------------------------------------------------- QA4-B M1: restart with or without the watchdog
def test_restart_without_watchdog_is_done_by_the_server_itself(tmp_path, monkeypatch):
    monkeypatch.delenv("CLCV_SUPERVISED", raising=False)
    ops = _ops(tmp_path)
    ops.server = SimpleNamespace(should_exit=False)
    assert ops.request_restart("restore of x.zip") is True
    assert ops.restart_by == "itself" and ops.restart_requested == "restore of x.zip"
    for _ in range(60):
        if ops.server.should_exit:
            break
        time.sleep(0.05)
    assert ops.server.should_exit is True


def test_restart_under_the_watchdog_exits_for_it(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_SUPERVISED", "1")
    ops = _ops(tmp_path)
    ops.server = SimpleNamespace(should_exit=False)
    assert ops.request_restart("restore") is True and ops.restart_by == "watchdog"


def test_no_server_means_the_user_is_told_how(tmp_path, monkeypatch):
    monkeypatch.delenv("CLCV_SUPERVISED", raising=False)
    ops = _ops(tmp_path)
    assert ops.request_restart("restore") is False and ops.restart_by is None
    route = (ROOT / "clcvision" / "web" / "routes" / "health.py").read_text(encoding="utf-8")
    assert "Restart the station to finish it" in route and "scripts\\\\start.ps1" in route


def _settings(tmp_path, port=8916):
    return SimpleNamespace(data_dir=tmp_path, port=port, host="127.0.0.1")


def test_relaunch_command_is_the_same_server(tmp_path):
    cmd = serve_mod.relaunch_command(_settings(tmp_path), no_seed=True)
    assert cmd[0] == sys.executable and cmd[1:6] == ["-u", "-X", "utf8", "-m", "clcvision.ops.serve"]
    assert cmd[cmd.index("--port") + 1] == "8916" and cmd[cmd.index("--data") + 1] == str(tmp_path)
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1" and cmd[-1] == "--no-seed"


def test_relaunch_starts_a_detached_server_and_writes_its_pid(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_SUPERVISED", "1")          # never handed on: the new server has no watchdog
    calls = []

    def popen(cmd, **kw):
        calls.append((cmd, kw))
        if len(calls) == 1 and kw["creationflags"] & getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0):
            raise PermissionError(5, "Access is denied")   # the job refuses breakaway: tried again without it
        return SimpleNamespace(pid=4242)

    pid = serve_mod.relaunch(_settings(tmp_path), popen=popen)
    assert pid == 4242
    cmd, kw = calls[-1]
    assert "clcvision.ops.serve" in cmd and "CLCV_SUPERVISED" not in kw["env"]
    assert kw["cwd"] == str(ROOT) and kw["stdin"] == subprocess.DEVNULL
    if sys.platform == "win32":
        assert kw["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
    assert (tmp_path / "logs" / "server.pid").read_text(encoding="ascii") == "4242"


def test_relaunch_failure_returns_none(tmp_path):
    def popen(cmd, **kw):
        raise OSError("no python")
    assert serve_mod.relaunch(_settings(tmp_path), popen=popen) is None


class _FakeRuntime:
    def __init__(self, ctx):
        self.ctx = ctx
        self.housekeeper = object()
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def _run_with_fakes(tmp_path, monkeypatch, *, supervised: bool, relaunch_pid=777):
    """serve.run() with the runtime, app and web server replaced: the server asks for a restart and stops."""
    order: list[str] = []
    if supervised:
        monkeypatch.setenv("CLCV_SUPERVISED", "1")
    else:
        monkeypatch.delenv("CLCV_SUPERVISED", raising=False)
    monkeypatch.setattr("clcvision.ops.logs.setup", lambda d, **k: Path(d) / "logs")
    monkeypatch.setattr("clcvision.ops.logs.attach", lambda name: None)
    monkeypatch.setattr("clcvision.ops.backup.apply_pending", lambda d: order.append("restore-applied"))
    holder = {}

    def build_runtime(settings):
        order.append("runtime")
        ctx = SimpleNamespace(settings=SimpleNamespace(data_dir=settings.data_dir, station_id="s1"), audit=Audit(),
                              station=None, fleet=None)
        holder["rt"] = _FakeRuntime(ctx)
        return holder["rt"]

    monkeypatch.setattr("clcvision.app_context.build_runtime", build_runtime)
    monkeypatch.setattr("clcvision.web.app.create_app", lambda ctx, version: SimpleNamespace(state=SimpleNamespace()))
    monkeypatch.setattr("clcvision.fleet.keeper.start_camera_keeper", lambda ctx: None)

    class Server:
        def __init__(self, config, app):
            self.should_exit = False

        def run(self):
            order.append("serving")
            from clcvision.ops import get_ops
            ops = get_ops(holder["rt"].ctx)
            holder["ops"] = ops
            assert ops.started                                 # janitor + daily backup run on this entry too
            ops.request_restart("restore of b.zip")
            ops.restart_requested = "restore of b.zip"

    monkeypatch.setattr("clcvision.web.app.Server", Server)
    monkeypatch.setattr(serve_mod, "relaunch", lambda settings, no_seed=False: order.append("relaunch") or relaunch_pid)
    code = serve_mod.run(_settings(tmp_path), no_seed=True, power=lambda: order.append("power") or False)
    return code, order, holder


def test_run_without_watchdog_starts_itself_again(tmp_path, monkeypatch):
    code, order, holder = _run_with_fakes(tmp_path, monkeypatch, supervised=False)
    assert order == ["restore-applied", "power", "runtime", "serving", "relaunch"]     # restore before anything opens
    assert code == 0 and holder["rt"].stopped and holder["rt"].housekeeper is None


def test_run_under_watchdog_exits_3(tmp_path, monkeypatch):
    code, order, _holder = _run_with_fakes(tmp_path, monkeypatch, supervised=True)
    assert code == serve_mod.RESTART_EXIT and "relaunch" not in order


def test_run_says_what_to_do_when_it_cannot_start_itself(tmp_path, monkeypatch, caplog):
    code, order, _holder = _run_with_fakes(tmp_path, monkeypatch, supervised=False, relaunch_pid=None)
    assert code == serve_mod.RESTART_EXIT and order[-1] == "relaunch"
    assert any("Start it by hand" in r.getMessage() and "start.ps1" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- TIDYB B60: one start-up for every entry
def test_python_m_clcvision_serve_uses_the_ops_start_up(monkeypatch, tmp_path):
    import clcvision.__main__ as main
    got = {}
    monkeypatch.setattr(serve_mod, "run", lambda settings, no_seed=False, power=None:
                        got.update(settings=settings, no_seed=no_seed, power=power) or 0)
    monkeypatch.setenv("CLCV_DATA", str(tmp_path))
    monkeypatch.setenv("CLCV_PORT", "8917")
    assert main.main(["serve", "--no-seed"]) == 0
    assert got["no_seed"] is True and got["power"] is main.disable_power_throttling
    assert Path(got["settings"].data_dir) == tmp_path and int(got["settings"].port) == 8917


def test_every_script_entry_goes_through_ops_serve():
    start = (ROOT / "scripts" / "start.ps1").read_text(encoding="utf-8")
    sup = (ROOT / "clcvision" / "ops" / "supervisor.py").read_text(encoding="utf-8")
    assert "clcvision.ops.serve" in start and "clcvision.ops.supervisor" in start
    assert '"-m", "clcvision.ops.serve"' in sup
    main_src = (ROOT / "clcvision" / "__main__.py").read_text(encoding="utf-8")
    assert "from .ops.serve import run" in main_src and "uvicorn" not in main_src


# ---------------------------------------------------------------- QA4-B m9: Clean up now audited as the user
def _old_picture(data: Path, iid: int, days: int) -> None:
    day = dt.date.today() - dt.timedelta(days=days)
    folder = data / "evidence" / day.strftime("%Y") / day.strftime("%m") / day.strftime("%d")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{iid}_main.png").write_bytes(b"x" * 100)


def test_clean_up_now_is_audited_as_the_person_who_pressed_it(tmp_path):
    audit = Audit()
    j = RetentionJanitor(tmp_path, lambda ids: {i: (0, False) for i in ids}, audit=audit, busy=lambda: False)
    try:
        orig = j._run
        seen = {}

        def spy(trigger, user=None):
            seen["user"] = user
            return orig(trigger, user)
        j._run = spy
        j.run_once("manual", user="CaseyB")
        assert seen["user"] == "CaseyB"
    finally:
        j.close()


def test_ops_run_janitor_passes_the_user_down(tmp_path):
    audit = Audit()
    ops = _ops(tmp_path, audit)
    got = {}

    def run_once(trigger, user=None):
        got.update(trigger=trigger, user=user)
        return {"removed_results": 2}
    ops.janitor.run_once = run_once
    ops.run_janitor("CaseyB")
    assert got == {"trigger": "manual", "user": "CaseyB"}


def test_janitor_audit_row_names_the_user(tmp_path):
    """A pass that removed pictures: evidence.retention by the user (manual) and by system (hourly)."""
    import clcvision.ops.janitor as jm
    src = Path(jm.__file__).read_text(encoding="utf-8")
    assert 'self._audit.log("evidence.retention", user or "system", summary)' in src
    sig = jm.RetentionJanitor.run_once.__code__.co_varnames[:3]
    assert sig == ("self", "trigger", "user")
