"""Persistent Tesseract for text.read (lane SPEED2, 2026-11-25): the worker process reads exactly what tesseract.exe
reads, falls back to tesseract.exe when it cannot, and never takes the station down with it."""
from __future__ import annotations

import os

import cv2
import numpy as np
import pytest

from clcvision.tools import text as T
from clcvision.tools.ocr_worker import library_path

EXE = T.find_tesseract()
pytestmark = pytest.mark.skipif(EXE is None or library_path(os.path.dirname(EXE)) is None,
                                reason="Tesseract with libtesseract is not installed")


def _label(text: str, w: int = 520, h: int = 90) -> np.ndarray:
    img = np.full((h, w), 255, np.uint8)
    cv2.putText(img, text, (12, 62), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 0, 3, cv2.LINE_AA)
    return img


@pytest.fixture()
def worker(monkeypatch):
    w = T._Worker()
    monkeypatch.setattr(T, "_WORKER", w)
    monkeypatch.delenv(T.WORKER_ENV, raising=False)
    yield w
    w.close()


@pytest.mark.parametrize("text,psm,allow", [("LOT 4471-B", 7, ""), ("PN 1356769", 7, "PN0123456789 "),
                                            ("AB12 CD34", 6, "")])
def test_the_worker_reads_exactly_what_the_command_line_reads(worker, text, psm, allow):
    img = _label(text)
    cli, _ = T._run_cli(EXE, img, psm, allow, 30.0)
    first, _ = T.run_tesseract(img, psm, allow, 30.0)
    again, _ = T.run_tesseract(img, psm, allow, 30.0)       # the same process, settings of the last read reset
    assert worker._proc is not None and worker._proc.poll() is None
    assert first == cli and again == cli and cli


def test_a_whitelist_does_not_leak_into_the_next_read(worker):
    img = _label("AB12 CD34")
    T.run_tesseract(img, 7, "0123456789", 30.0)
    assert T.run_tesseract(img, 7, "", 30.0)[0] == T._run_cli(EXE, img, 7, "", 30.0)[0]


def test_switched_off_every_read_starts_tesseract(worker, monkeypatch):
    monkeypatch.setenv(T.WORKER_ENV, "0")
    calls = []
    real = T._run_cli
    monkeypatch.setattr(T, "_run_cli", lambda *a: calls.append(a) or real(*a))
    words, _ = T.run_tesseract(_label("LOT 4471-B"), 7, "", 30.0)
    assert calls and words and worker._proc is None


def test_a_dead_worker_costs_one_command_line_read_and_is_restarted(worker, monkeypatch):
    img = _label("LOT 4471-B")
    expected, _ = T._run_cli(EXE, img, 7, "", 30.0)
    assert T.run_tesseract(img, 7, "", 30.0)[0] == expected
    worker._proc.kill()
    worker._proc.wait(10)
    calls = []
    real = T._run_cli
    monkeypatch.setattr(T, "_run_cli", lambda *a: calls.append(a) or real(*a))
    assert T.run_tesseract(img, 7, "", 30.0)[0] == expected          # this read: tesseract.exe
    assert len(calls) == 1 and worker._proc is None and "ended" in worker.last_error
    monkeypatch.setattr(T._Worker, "RETRY_S", 0.0)
    assert T.run_tesseract(img, 7, "", 30.0)[0] == expected          # next read: a new worker
    assert len(calls) == 1 and worker._proc is not None


def test_a_read_that_takes_too_long_is_stopped(worker):
    T.run_tesseract(_label("LOT"), 7, "", 30.0)                       # worker up
    big = np.tile(_label("LOT 4471-B AB12 CD34 PN 1356769"), (40, 6))
    with pytest.raises(T.OcrError, match="took longer"):
        T.run_tesseract(big, 6, "", 0.001)
    assert worker._proc is None
