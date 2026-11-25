"""Every supervisor writes its own logs folder (2026-11-25: the logger name came from id(self); in a long test run a new
supervisor that got a freed id reused an earlier logger and wrote into the earlier test's folder, so its own
supervisor.log was never created)."""
from __future__ import annotations

import gc
import sys

from clcvision.ops.supervisor import Supervisor


def test_each_supervisor_writes_its_own_log_even_when_ids_are_reused(tmp_path):
    names = set()
    for i in range(60):
        logs = tmp_path / f"s{i}"
        sup = Supervisor([sys.executable, "-c", "pass"], port=1, logs_dir=logs)
        sup.log.info("hello from %s", i)
        for h in sup.log.handlers:
            h.flush()
        assert f"hello from {i}" in (logs / "supervisor.log").read_text(encoding="utf-8")
        names.add(sup.log.name)
        for h in list(sup.log.handlers):
            h.close()
        del sup
        gc.collect()          # frees the object, so CPython may hand its id to the next one
    assert len(names) == 60
