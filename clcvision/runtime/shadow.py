"""One asynchronous, non-voting cosmetic pilot per station."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints
from typing import Annotated, Literal

from ..model.status import ToolStatus

log = logging.getLogger(__name__)
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]


class Pilot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    locator: Identifier
    model: Identifier
    model_version: Identifier
    box: tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]  # fixture x, y, width, height


class Prediction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    model: Identifier
    model_version: Identifier
    anomaly_score: float = Field(ge=0, le=1, allow_inf_nan=False)
    # Normalized xywh on the aligned crop.
    regions: list[tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]] = Field(default_factory=list, max_length=20)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def aligned_crop(image, pose, box):
    x, y, w, h = box
    width, height = round(w * pose.scale), round(h * pose.scale)
    if min(width, height) < 16 or width * height > 512 * 512 or max(width, height) > 1024:
        raise ValueError("crop size outside pilot limits")
    points = pose.apply([[x, y], [x + w, y], [x, y + h], [x + w, y + h]])
    ih, iw = image.shape[:2]
    if not np.isfinite(points).all() or np.any(points < 0) or np.any(points > [iw - 1, ih - 1]):
        raise ValueError("crop outside recorded frame")
    matrix = cv2.getAffineTransform(points[:3].astype(np.float32),
                                    np.float32([[0, 0], [width - 1, 0], [0, height - 1]]))
    return cv2.warpAffine(image, matrix, (width, height))


class ShadowPilot:
    def __init__(self, store):
        self._store = store
        self._url = os.environ.get("CLCV_SHADOW_URL", "").strip()
        self._token = os.environ.get("CLCV_SHADOW_TOKEN")
        self._enabled = False
        try:
            parsed = urlsplit(self._url)
            self._enabled = bool(parsed.hostname and not (parsed.username or parsed.password or parsed.query or
                                 parsed.fragment) and (parsed.scheme == "https" or
                                 (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1"})))
        except ValueError:
            pass
        self._worker_id = uuid.uuid4().hex
        self._slot = threading.BoundedSemaphore()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cosmetic-shadow") if self._enabled else None

    @property
    def enabled(self):
        return self._pool is not None

    def read(self, inspection_id):
        result = self._store.kv_get(f"quality.shadow.{inspection_id}")
        if result and result["status"] == "pending" and result.get("worker") != self._worker_id:
            return {"status": "interrupted"}
        return result

    def submit(self, program, result):
        if self._pool is None or not result.is_test or result.challenge_part or program is None:
            return
        raw = program.resources.get("cosmetic_shadow")
        if not raw or (result.program_number, result.program_revision, result.program_signature) != (
                program.number, program.revision, program.plc_signature()):
            return
        key = f"quality.shadow.{result.inspection_id}"
        try:
            pilot = Pilot.model_validate(raw)
        except ValueError:
            self._store.kv_set(key, {"status": "invalid_recipe"})
            return
        check = next((t for t in result.tools if t.tool_id == pilot.locator and t.gating
                      and t.status == ToolStatus.OK and t.pose is not None), None)
        tool = program.tool(pilot.locator)
        evidence = result.evidence.get(tool.camera_role) if tool else None
        if not check or not evidence:
            self._store.kv_set(key, {"status": "no_aligned_evidence"})
            return
        if not self._slot.acquire(blocking=False):
            self._store.kv_set(key, {"status": "skipped_busy"})
            return
        try:
            self._store.kv_set(key, {"status": "pending", "worker": self._worker_id})
            self._pool.submit(self._run, key, pilot, evidence, check.pose, result.program_signature)
        except Exception:
            self._slot.release()
            raise

    def _run(self, key, pilot, evidence, pose, signature):
        started = time.monotonic()
        outcome = {"status": "unavailable"}
        try:
            image = cv2.imread(evidence, cv2.IMREAD_UNCHANGED)
            if image is None:
                outcome = {"status": "no_aligned_evidence"}
                return
            crop = aligned_crop(image, pose, pilot.box)
            ok, encoded = cv2.imencode(".png", crop)
            if not ok:
                raise ValueError("cannot encode pilot crop")
            body = encoded.tobytes()
            digest = hashlib.sha256(body).hexdigest()
            headers = {"Content-Type": "image/png", "Accept": "application/json",
                       "X-CLC-Schema": "1", "X-CLC-Model": pilot.model, "X-CLC-Model-Version": pilot.model_version,
                       "X-CLC-Crop-SHA256": digest}
            if self._token:
                headers["Authorization"] = "Bearer " + self._token
            opener = build_opener(ProxyHandler({}), NoRedirect())
            with opener.open(Request(self._url, data=body, headers=headers, method="POST"), timeout=2) as response:
                payload = response.read(8193)
            if len(payload) > 8192:
                raise ValueError("oversized inference response")
            prediction = Prediction.model_validate_json(payload)
            if (prediction.model, prediction.model_version) != (pilot.model, pilot.model_version):
                raise ValueError("wrong inference model")
            for x, y, w, h in prediction.regions:
                if not (0 <= x < x + w <= 1 and 0 <= y < y + h <= 1):
                    raise ValueError("invalid inference region")
            outcome = {"status": "complete", **prediction.model_dump(mode="json"), "crop_sha256": digest,
                       "program_signature": signature}
        except Exception as exc:
            log.info("Shadow pilot unavailable (%s)", type(exc).__name__)
        finally:
            try:
                self._store.kv_set(key, {**outcome, "elapsed_ms": round((time.monotonic() - started) * 1000, 1)})
            finally:
                self._slot.release()

    def close(self):
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
