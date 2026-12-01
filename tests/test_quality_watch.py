import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import cv2
import numpy as np

from clcvision.model.geometry import Pose2D
from clcvision.model.program import Limits, Program, ToolSpec, ROISpec
from clcvision.model.results import InspectionResult, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.runtime.quality_watch import alerts
from clcvision.runtime.shadow import ShadowPilot
from clcvision.store.db import Store


def program():
    return Program(number=2, name="Panel", tools=[
        ToolSpec(id="loc", type="locate.pattern", roi=ROISpec(shape="rect", w=30, h=30),
                 limits={"score": Limits(lo=0.6, hi=1)})])


def result(i, *, lot="1", ng=False, score=0.61):
    prog = program()
    return InspectionResult(i, i, prog.number, prog.revision, prog.plc_signature(), 0,
                            TotalStatus.NG if ng else TotalStatus.OK,
                            tools=[ToolResult("loc", ToolStatus.NG if ng else ToolStatus.OK,
                                              values={"score": score}, pose=Pose2D(0, 0, 0, 1))],
                            first_fail="loc" if ng else None, context={"lot": lot}, is_test=True)


def test_quality_requires_consecutive_comparable_results():
    rows = [result(i) for i in (3, 2, 1)]
    [near] = alerts(rows, program())
    assert near["kind"] == "near-limit" and near["count"] == 3 and near["inspection_id"] == 3
    assert alerts([result(4, lot="2"), *rows], program()) == []
    assert alerts([result(4, score=0.8), *rows], program()) == []
    rejects = [result(i, ng=True) for i in (3, 2, 1)]
    [repeat] = alerts(rejects, program())
    assert repeat["kind"] == "repeat"
    assert alerts([result(4, ng=True), *rejects], program())[0]["id"] == repeat["id"]


def test_shadow_sends_only_crop_and_stores_non_voting_result(tmp_path, monkeypatch):
    received = []

    class Inference(BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.headers["X-CLC-Model-Version"],
                             cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED).shape))
            payload = json.dumps({"schema_version": 1, "model": "panel", "model_version": "v1",
                                  "anomaly_score": 0.96, "regions": [[0.1, 0.2, 0.3, 0.4]]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload)

    local = HTTPServer(("127.0.0.1", 0), Inference)
    worker = threading.Thread(target=local.serve_forever, daemon=True)
    worker.start()
    monkeypatch.setenv("CLCV_SHADOW_URL", f"http://127.0.0.1:{local.server_port}/predict")
    store = Store(tmp_path / "station.db")
    shadow = ShadowPilot(store)
    try:
        path = str(tmp_path / "evidence.png")
        cv2.imwrite(path, np.zeros((80, 100, 3), np.uint8))
        prog = program()
        prog.resources["cosmetic_shadow"] = {"locator": "loc", "model": "panel", "model_version": "v1",
                                             "box": [20, 10, 30, 25]}
        trigger = result(1)
        trigger.program_signature = prog.plc_signature()
        trigger.evidence = {"main": path}
        store.add_result(trigger)
        shadow.submit(prog, trigger)
        deadline = time.monotonic() + 3
        while shadow.read(1)["status"] == "pending" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert shadow.read(1)["status"] == "complete"
        assert received == [("v1", (25, 30, 3))]
        assert store.get_result(1).total == TotalStatus.OK
        assert store.get_result(1).context == {"lot": "1"}
        trigger.is_test = False
        trigger.inspection_id = 2
        shadow.submit(prog, trigger)
        assert shadow.read(2) is None
    finally:
        shadow.close()
        local.shutdown()
        local.server_close()
        store.close()
