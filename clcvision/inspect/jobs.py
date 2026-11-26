"""Background jobs for slow work started from the UI (2026-11-25): PTZ calibration and scour, panoramas, part maps,
drawing comparisons. A job runs a function fn(jc: JobContext) -> result on a small pool of daemon threads; the UI polls
GET /api/jobs/{id} for state, progress, log and partial results (e.g. tiles of a scour as they arrive) and may cancel.

    jobs = get_jobs(ctx)                        # clcvision.inspect
    job = jobs.submit("scour", fn, user="Casey", params={...})
    def fn(jc):
        for i, tile in enumerate(plan):
            jc.check()                          # raises JobCancelled when the user pressed Cancel
            ...
            jc.partial({"tile": i, "capture": cid})
            jc.progress((i + 1) / len(plan), f"Tile {i + 1} of {len(plan)}")
        return {"capture": mosaic_id}

States: queued -> running -> done | failed | cancelled. A failure keeps {code, message, action}: a ServiceError keeps
its own, any other exception becomes code "job-failed" with its text. Finished jobs are kept in memory (newest KEEP).
"""
from __future__ import annotations

import logging
import queue
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

log = logging.getLogger("clcvision.inspect.jobs")

KEEP = 100
LOG_KEEP = 200
PARTIAL_KEEP = 2000


class JobCancelled(Exception):
    """Raised inside a job when the user asked to cancel it."""


def _iso(t: float | None) -> str | None:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds") if t else None


@dataclass
class Job:
    id: str
    kind: str
    user: str
    params: dict[str, Any]
    fn: Callable[["JobContext"], Any]
    state: str = "queued"
    progress: float = 0.0
    text: str = ""
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    result: Any = None
    error: dict[str, Any] | None = None
    log: list[str] = field(default_factory=list)
    partial: list[Any] = field(default_factory=list)
    partial_base: int = 0                 # index of partial[0] (older items are dropped beyond PARTIAL_KEEP)
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)

    @property
    def finished_state(self) -> bool:
        return self.state in ("done", "failed", "cancelled")

    def view(self, *, partial_since: int = 0, with_result: bool = True) -> dict[str, Any]:
        end = self.finished or time.time()
        since = max(int(partial_since), self.partial_base)
        return {"id": self.id, "kind": self.kind, "state": self.state, "progress": round(self.progress, 4),
                "text": self.text, "user": self.user, "params": self.params, "created": _iso(self.created),
                "started": _iso(self.started), "finished": _iso(self.finished),
                "elapsed_s": round(end - (self.started or self.created), 3),
                "cancel_requested": self.cancel.is_set(),
                "result": self.result if (with_result and self.state == "done") else None, "error": self.error,
                "log": self.log[-30:], "partial": self.partial[since - self.partial_base:],
                "partial_next": self.partial_base + len(self.partial)}


KIND_WORDS = {"drawing-compare": "a drawing compare", "auto-identify": "Identify (one-click program)",
              "auto-build": "a one-click program build", "partmap": "an Analyse", "identify": "an Identify",
              "zoom-read": "a zoom read", "ptz-calibrate": "a camera calibration", "ptz-panorama": "a panorama",
              "scour": "a deep inspection", "ptz-link-test": "a camera link test"}   # "scour" is an internal word (QA3-A #20)


def job_words(job: "Job") -> str:
    """A job's kind in plain words for the waiting text."""
    return KIND_WORDS.get(job.kind, f"a {job.kind.replace('-', ' ')} job")


class JobContext:
    """What a job function gets: progress, cancel checks, a log and partial results."""

    def __init__(self, job: Job) -> None:
        self._job = job

    @property
    def job_id(self) -> str:
        return self._job.id

    @property
    def params(self) -> dict[str, Any]:
        return self._job.params

    @property
    def cancelled(self) -> bool:
        return self._job.cancel.is_set()

    def check(self) -> None:
        if self._job.cancel.is_set():
            raise JobCancelled()

    def progress(self, fraction: float, text: str | None = None) -> None:
        self._job.progress = float(min(1.0, max(0.0, fraction)))
        if text is not None:
            self._job.text = str(text)[:300]
        self.check()

    def log(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self._job.log.append(f"{stamp} {str(text)[:500]}")
        if len(self._job.log) > LOG_KEEP:
            del self._job.log[:-LOG_KEEP]

    def partial(self, item: Any) -> None:
        job = self._job
        job.partial.append(item)
        if len(job.partial) > PARTIAL_KEEP:
            drop = len(job.partial) - PARTIAL_KEEP
            del job.partial[:drop]
            job.partial_base += drop


class JobManager:
    """A few worker threads (daemon: a long scour never blocks shutdown) running submitted jobs in order."""

    def __init__(self, workers: int = 2, keep: int = KEEP) -> None:
        self.workers = max(1, int(workers))
        self.keep = int(keep)
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._queue: queue.Queue[Job] = queue.Queue()
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------------ public
    def submit(self, kind: str, fn: Callable[[JobContext], Any], *, user: str = "",
               params: dict[str, Any] | None = None) -> Job:
        job = Job(id="j" + time.strftime("%H%M%S") + secrets.token_hex(3), kind=str(kind)[:40], user=str(user or ""),
                  params=dict(params or {}), fn=fn)
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
            self._trim()
            self._start_workers()
        self._queue.put(job)
        self._refresh_waiting()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, limit: int = 30, kind: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [self._jobs[i] for i in reversed(self._order) if i in self._jobs]
        out = []
        for j in jobs:
            if kind and j.kind != kind:
                continue
            v = j.view(with_result=False)
            v.pop("partial", None)
            v.pop("log", None)
            out.append(v)
            if len(out) >= limit:
                break
        return out

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or job.finished_state:
            return False
        job.cancel.set()
        if job.state == "queued":        # never started: finish it here (the worker skips it)
            self._finish(job, "cancelled", None, None)
            self._refresh_waiting()
        return True

    def wait(self, job_id: str, timeout: float | None = None) -> Job | None:
        job = self.get(job_id)
        if job is not None:
            job.done.wait(timeout)
        return job

    def busy(self, kind: str | None = None) -> bool:
        with self._lock:
            return any(not j.finished_state and (kind is None or j.kind == kind) for j in self._jobs.values())

    # ------------------------------------------------------------------ internals
    def _start_workers(self) -> None:
        self._threads = [t for t in self._threads if t.is_alive()]
        while len(self._threads) < self.workers:
            t = threading.Thread(target=self._worker, daemon=True, name=f"clcv-job-{len(self._threads)}")
            self._threads.append(t)
            t.start()

    def _trim(self) -> None:
        finished = [i for i in self._order if self._jobs[i].finished_state]
        while len(self._order) > self.keep and finished:
            old = finished.pop(0)
            self._order.remove(old)
            self._jobs.pop(old, None)

    def _worker(self) -> None:
        while True:
            job = self._queue.get()
            try:
                if job.finished_state:
                    continue
                if job.cancel.is_set():
                    self._finish(job, "cancelled", None, None)
                    continue
                job.state = "running"
                job.started = time.time()
                job.text = ""
                self._refresh_waiting()
                try:
                    result = job.fn(JobContext(job))
                except JobCancelled:
                    self._finish(job, "cancelled", None, None)
                except Exception as exc:  # noqa: BLE001 - every failure is reported on the job
                    log.warning("job %s (%s) failed: %s", job.id, job.kind, exc, exc_info=True)
                    self._finish(job, "failed", None, _error_of(exc))
                else:
                    job.progress = 1.0
                    self._finish(job, "done", result, None)
            finally:
                self._queue.task_done()
                self._refresh_waiting()

    def _refresh_waiting(self) -> None:
        """Lane CADFIX: a queued job says what it waits for ("Waiting for the 3D compare (running) and 1 job before
        it"), not just 'queued'. Workers take jobs in order; a job starts when a worker is free."""
        with self._lock:
            jobs = [self._jobs[i] for i in self._order if i in self._jobs]
        running = [j for j in jobs if j.state == "running"]
        queued = [j for j in jobs if j.state == "queued" and not j.cancel.is_set()]
        for n, j in enumerate(queued):
            if len(running) < self.workers and n < self.workers - len(running):
                j.text = "Starting..."
                continue
            busy = " and ".join(f"{job_words(r)} ({r.user or 'someone'}, running)" for r in running[:2])
            ahead = f"{n} job{'s' if n != 1 else ''} queued before it" if n else ""
            j.text = "Waiting for " + (" and ".join(x for x in (busy, ahead) if x) or "a free worker") + " to finish"

    @staticmethod
    def _finish(job: Job, state: str, result: Any, error: dict[str, Any] | None) -> None:
        job.state = state
        job.result = result
        job.error = error
        if state == "cancelled":
            job.text = "Cancelled"
        job.finished = time.time()
        job.done.set()


def _error_of(exc: BaseException) -> dict[str, Any]:
    to_dict = getattr(exc, "to_dict", None)
    if callable(to_dict):
        try:
            d = dict(to_dict())
            if d.get("message"):
                return {"code": d.get("error") or d.get("code") or "job-failed", "message": d.get("message"),
                        "action": d.get("action") or ""}
        except Exception:  # noqa: BLE001
            pass
    return {"code": "job-failed", "message": f"{type(exc).__name__}: {exc}"[:500],
            "action": "Retry; if it fails again, send the job log to the engineer."}
