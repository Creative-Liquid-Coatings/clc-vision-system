"""Station setting "Save pictures after the result" (lane SPEED2, 2026-11-25).

Off (default, today's rule): the pictures are written before the result is published and a picture that cannot be
written makes the result NOT_EVALUATED. On: the result is published first, the pictures are written by a bounded
background writer, and a failed write raises the station fault 5004 "Picture not saved" (audited, a Not Ready reason
shown on the Run screen) without changing the published verdict."""
from __future__ import annotations

import queue
import threading
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from clcvision.model.status import TotalStatus
from clcvision.runtime.evidence import BackgroundEvidence, EvidenceWriter
from clcvision.runtime.station import FAULT_PICTURE_NOT_SAVED, KV_EVIDENCE_AFTER
from tests.test_runtime_fakes import Rig


@pytest.fixture()
def rig(tmp_path):
    r = Rig(tmp_path, mode="run")
    yield r
    r.close()


def _disk_full(*args, **kw):
    raise OSError("disk full")


def test_the_setting_is_off_by_default_and_a_failed_picture_still_fails_the_part(rig, monkeypatch):
    assert rig.station.evidence_after() is False
    assert rig.station.status()["evidence_after"] is False
    monkeypatch.setattr(rig.station._evidence, "save_image", _disk_full)
    r = rig.station.trigger(part_seq=1)
    assert r.total == TotalStatus.NOT_EVALUATED
    assert rig.station.result(r.inspection_id).total == TotalStatus.NOT_EVALUATED
    assert not [f for f in rig.station.faults() if f["code"] == FAULT_PICTURE_NOT_SAVED]


def test_switching_it_on_is_audited_and_stored(rig):
    out = rig.station.set_evidence_after(True, "erin")
    assert out == {"evidence_after": True}
    assert rig.store.kv_get(KV_EVIDENCE_AFTER) is True and rig.station.evidence_after() is True
    ev = [e for e in rig.audit.recent(20) if e["event"] == "station.evidence_after"]
    assert ev and ev[0]["user"] == "erin" and ev[0]["details"] == {"before": False, "after": True}
    rig.station.set_evidence_after(False, "erin")
    assert rig.station.evidence_after() is False


def test_on_the_result_goes_out_first_and_the_pictures_follow(rig, monkeypatch):
    rig.station.set_evidence_after(True, "erin")
    real = rig.station._evidence.save_image
    gate = threading.Event()

    def slow_disk(*args, **kw):
        assert gate.wait(10), "the test never released the disk"
        return real(*args, **kw)

    monkeypatch.setattr(rig.station._evidence, "save_image", slow_disk)
    r = rig.station.trigger(part_seq=5)          # returns while the picture write is held
    assert r.total == TotalStatus.OK
    stored = rig.station.result(r.inspection_id)
    assert stored.total == TotalStatus.OK and stored.evidence == r.evidence
    png = Path(r.evidence["main"])
    assert not png.exists() and rig.station.status()["pictures_pending"] == 1
    gate.set()
    assert rig.station._evidence_bg.flush(10)
    assert png.exists() and png.with_name(png.stem + "_ovl.jpg").exists()
    assert rig.station.evidence_files(r.inspection_id)["main"]["overlay"]
    assert rig.station.status()["pictures_pending"] == 0
    assert not rig.station.faults()


def test_on_a_failed_picture_raises_the_fault_and_keeps_the_verdict(rig, monkeypatch):
    rig.station.set_evidence_after(True, "erin")
    monkeypatch.setattr(rig.station._evidence, "save_image", _disk_full)
    r = rig.station.trigger(part_seq=6)
    assert r.total == TotalStatus.OK
    assert rig.station._evidence_bg.flush(10)
    assert rig.station.result(r.inspection_id).total == TotalStatus.OK        # the published verdict stands
    faults = [f for f in rig.station.faults() if f["code"] == FAULT_PICTURE_NOT_SAVED]
    assert len(faults) == 1 and faults[0]["text"] == "Picture not saved"
    assert faults[0]["details"]["inspection_id"] == r.inspection_id and "disk full" in faults[0]["details"]["error"]
    audited = [e for e in rig.audit.recent(50) if e["event"] == "station.fault"]
    assert any(e["details"].get("code") == FAULT_PICTURE_NOT_SAVED for e in audited)
    st = rig.station.status()
    assert not st["ready"] and st["not_ready_reasons"]        # shown on the Run screen as a Not Ready reason
    rig.station.clear_faults("erin")
    assert not [f for f in rig.station.faults() if f["code"] == FAULT_PICTURE_NOT_SAVED]


def test_the_background_writer_is_bounded(tmp_path):
    writer = EvidenceWriter(tmp_path)
    gate = threading.Event()
    real = writer.save_image

    def held(*args, **kw):
        assert gate.wait(10)
        return real(*args, **kw)

    writer.save_image = held          # type: ignore[method-assign]
    failures: list[tuple[int, str, str]] = []
    bg = BackgroundEvidence(writer, lambda i, r, e: failures.append((i, r, e)), max_pending=1)
    img = np.zeros((40, 60), np.uint8)
    bg.submit(1, date(2026, 11, 25), {"main": img})       # taken by the worker, held on the disk
    deadline = threading.Event()
    for _ in range(200):
        if bg._queue.empty():
            break
        deadline.wait(0.01)
    bg.submit(2, date(2026, 11, 25), {"main": img})       # waits in the queue (1 place)
    with pytest.raises(queue.Full):
        bg.submit(3, date(2026, 11, 25), {"main": img}, timeout_s=0.2)
    assert bg.pending() == 2
    gate.set()
    assert bg.close(10)
    assert writer.png_path(1, "main", date(2026, 11, 25)).exists()
    assert writer.png_path(2, "main", date(2026, 11, 25)).exists()
    assert not writer.png_path(3, "main", date(2026, 11, 25)).exists() and not failures
