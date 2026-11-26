"""Each watchdog logs to its own data folder (lane FLAKY, 2026-11-25).

The watchdog's logger was named after id(self). CPython reuses the address of a collected object, so a new
Supervisor could get the logger of an earlier, dead one - with that one's RotatingFileHandler on the EARLIER data
folder - and, because the logger already had a handler, never opened its own logs/supervisor.log. Seen in a full
suite at 100 % CPU: tests/test_ops_supervisor.py::test_stop_asks_the_server_for_an_orderly_stop found no
supervisor.log although the line had been logged (to another test's folder).
"""
from __future__ import annotations

import gc
import sys
from pathlib import Path

from clcvision.ops.supervisor import Supervisor


def _make(folder: Path) -> Supervisor:
    logs = folder / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return Supervisor([sys.executable, "-c", "pass"], port=1, logs_dir=logs)


def test_every_supervisor_logs_to_its_own_folder_even_after_others_were_collected(tmp_path):
    for i in range(40):                       # collected objects free their address for the next one
        sup = _make(tmp_path / f"f{i}")
        sup.log.info("marker %d", i)
        for h in sup.log.handlers:
            h.flush()
        del sup
        gc.collect()
    for i in range(40):
        text = (tmp_path / f"f{i}" / "logs" / "supervisor.log").read_text(encoding="utf-8")
        assert f"marker {i}" in text and text.count("marker") == 1, (i, text)


def test_two_supervisors_of_one_folder_share_one_log_file(tmp_path):
    a, b = _make(tmp_path / "same"), _make(tmp_path / "same")
    a.log.info("from a")
    b.log.info("from b")
    for h in a.log.handlers + b.log.handlers:
        h.flush()
    text = (tmp_path / "same" / "logs" / "supervisor.log").read_text(encoding="utf-8")
    assert text.count("from a") == 1 and text.count("from b") == 1
