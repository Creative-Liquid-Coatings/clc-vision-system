"""JSON API of lane N4a against the fake context: happy paths, refusals (403 / 404 / 422 / 409), role gating and error handlers."""
from __future__ import annotations

import csv
import dataclasses
import io
from urllib.parse import quote

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.routes._common import refusal_status
from clcvision.web.fakes import build_fake_context

LAST_ID = 10042          # newest seeded result (NG, clip 1 missing)


@pytest.fixture()
def ctx():
    return build_fake_context()


@pytest.fixture()
def client(ctx) -> TestClient:
    return TestClient(create_app(ctx, version="test"))


def as_user(client: TestClient, name: str, role: str) -> TestClient:
    client.cookies.set("clcv_user", quote(f"{name}|{role}", safe=""))
    return client


def refused(r, code: str) -> dict:
    # TIDYA: 403 role / 422 input / 404 missing / 409 state (routes/_common.refusal_status)
    assert r.status_code == refusal_status(ServiceError(code, "")), r.text
    body = r.json()
    assert body["error"] == code and body["message"] and "action" in body
    return body


# ---------------------------------------------------------------- shell
def test_health_and_me(client: TestClient) -> None:
    h = client.get("/api/health").json()
    assert h["ok"] is True and h["route_errors"] == [] and h["station_id"] == "station-1"
    me = client.get("/api/me").json()
    assert me["role"] == "operator" and me["can"]["approve"] is False


def test_set_user_sets_cookie_and_audits(client: TestClient, ctx) -> None:
    r = client.post("/api/me", json={"name": "t.nguyen", "role": "technician"})
    assert r.status_code == 200 and r.json()["can"]["trigger"] is True
    assert "clcv_user" in r.headers["set-cookie"]
    assert client.get("/api/me").json()["name"] == "t.nguyen"
    assert ctx.audit.recent(1)[0]["event"] == "user.switch"
    refused(client.post("/api/me", json={"name": "x", "role": "boss"}), "bad_role")
    refused(client.post("/api/me", json={"name": "a|b", "role": "operator"}), "bad_name")


def test_validation_error_is_json_422(client: TestClient) -> None:
    as_user(client, "t", "technician")
    r = client.post("/api/station/mode", json={"mode": "turbo"})
    assert r.status_code == 422 and r.json()["error"] == "invalid_request" and r.json()["action"]


def test_unhandled_error_is_500_with_reference(ctx) -> None:
    class Broken:
        def status(self):
            raise RuntimeError("boom")

    app = create_app(dataclasses.replace(ctx, station=Broken()))
    r = TestClient(app, raise_server_exceptions=False).get("/api/station/status")
    assert r.status_code == 500
    body = r.json()
    assert body["error"] == "internal" and len(body["id"]) == 8 and "boom" not in r.text


# ---------------------------------------------------------------- station / run
def test_run_view(client: TestClient) -> None:
    d = client.get("/api/run").json()
    assert d["status"]["state"] == "READY" and d["status"]["ready"] is True
    assert d["status"]["active_program"]["signature_hex"].startswith("16#")
    r = d["result"]
    assert r["id"] == LAST_ID and r["total_name"] == "NG" and r["first_fail"] == "clip1"
    assert r["first_fail_detail"]["action"].startswith("Install clip 1")
    clip1 = next(t for t in r["tools"] if t["tool_id"] == "clip1")
    assert clip1["checks"][0] == {"name": "area_px", "value": 140.0, "lo": 1800.0, "hi": 4200.0, "unit": "px", "valid": True, "ok": False}
    assert {i["role"] for i in r["images"]} == {"main", "side"}
    assert d["cycle"]["p50"] and d["cycle"]["p95"] >= d["cycle"]["p50"]
    assert d["challenge"]["state"] in ("PASSED", "DUE_SOON") and len(d["recent"]) == 16


def test_mode_trigger_and_counters(client: TestClient) -> None:
    refused(client.post("/api/station/mode", json={"mode": "setup"}), "forbidden")            # operator
    as_user(client, "t.nguyen", "technician")
    refused(client.post("/api/station/trigger", json={}), "trigger_mode")                       # run mode
    st = client.post("/api/station/mode", json={"mode": "setup"}).json()
    assert st["mode"] == "test" and not any(r["code"] == "mode" for r in st["not_ready"])
    res = client.post("/api/station/trigger", json={}).json()
    assert res["is_test"] is True and res["source"] == "software" and res["tools"]
    st = client.post("/api/station/reset-counters").json()
    assert st["counters"]["total"] == 0 and st["counters"]["yield_pct"] is None


def test_not_evaluated_values_are_not_numbers(client: TestClient, ctx) -> None:
    rid = next(r.inspection_id for r in ctx.station.results(limit=100) if r.total.name == "NOT_EVALUATED")
    view = client.get(f"/api/results/{rid}").json()
    loc = next(t for t in view["tools"] if t["tool_id"] == "locator")
    assert loc["status_name"] == "ERROR" and all(c["value"] is None and c["valid"] is False for c in loc["checks"])
    clip = next(t for t in view["tools"] if t["tool_id"] == "clip1")
    assert clip["status_name"] == "NOT_EXECUTED" and clip["action"]


# ---------------------------------------------------------------- programs
def test_programs_list_and_revisions(client: TestClient) -> None:
    items = {p["number"]: p for p in client.get("/api/programs").json()["items"]}
    assert items[117]["revision"] == 13 and items[117]["active_revision"] == 12 and items[117]["state"] == "draft"
    revs = client.get("/api/programs/117/revisions").json()["items"]
    assert [p["revision"] for p in revs] == [13, 12, 11] and revs[1]["active"] is True
    assert client.get("/api/programs/999/revisions").status_code == 404


def test_approve_role_and_author_rules(client: TestClient) -> None:
    refused(client.post("/api/programs/118/3/approve"), "forbidden")                            # operator
    as_user(client, "e.jones", "quality")
    refused(client.post("/api/programs/118/3/approve"), "own_program")                         # author
    as_user(client, "q.patel", "quality")
    p = client.post("/api/programs/118/3/approve").json()
    assert p["state"] == "approved" and p["approved_by"] == "q.patel"


def test_activate_requires_engineer_and_holds_for_challenge(client: TestClient) -> None:
    as_user(client, "t", "technician")
    refused(client.post("/api/programs/205/2/activate"), "forbidden")
    as_user(client, "e.jones", "engineer")
    assert client.post("/api/programs/205/2/activate").json()["active"] is True
    st = client.get("/api/station/status").json()
    assert st["active_program"]["number"] == 205 and any(r["code"] == "challenge" for r in st["not_ready"])
    refused(client.post("/api/programs/117/13/activate"), "not_approved")


# ---------------------------------------------------------------- cameras
def test_cameras_overview(client: TestClient) -> None:
    d = client.get("/api/cameras").json()
    states = {b["state"] for b in d["bindings"]}
    assert states == {"PENDING", "CALIBRATED", "CHALLENGED", "VERIFIED", "FAULT"}
    assert d["required_roles"] == ["main", "side"]
    pending = next(b for b in d["bindings"] if b["state"] == "PENDING")
    assert pending["transitions"] == ["CALIBRATED", "FAULT"]
    assert any(c["identity"]["strength"] == "weak" for c in d["cameras"])
    assert len(client.get("/api/cameras/drivers").json()["items"]) >= 4
    assert client.get("/api/cameras/health").json()["items"]


def test_camera_mutations_and_gating(client: TestClient) -> None:
    refused(client.post("/api/cameras/bind", json={"role": "spare", "serial": "40129999"}), "forbidden")
    refused(client.post("/api/cameras/accept-replacement", json={"role": "rear", "serial": "40129999"}), "forbidden")
    refused(client.post("/api/cameras/discover"), "forbidden")
    as_user(client, "t.nguyen", "technician")
    assert len(client.post("/api/cameras/discover").json()["items"]) == 9
    b = client.post("/api/cameras/accept-replacement", json={"role": "rear", "serial": "40129999"}).json()
    assert b["serial"] == "40129999" and b["state"] == "PENDING"
    refused(client.post("/api/cameras/binding-state", json={"role": "front", "state": "VERIFIED", "reason": "x"}), "bad_transition")
    refused(client.post("/api/cameras/binding-state", json={"role": "top", "state": "CHALLENGED", "reason": " "}), "missing_reason")
    assert client.post("/api/cameras/binding-state", json={"role": "top", "state": "CHALLENGED", "reason": "parts ok"}).json()["state"] == "CHALLENGED"
    refused(client.post("/api/cameras/bind", json={"role": "main", "serial": "40120001"}), "role_bound")


def test_snapshot_and_profile(client: TestClient) -> None:
    assert client.get("/api/cameras/snapshot/40123456.jpg").status_code == 403                # operator
    as_user(client, "t", "technician")
    r = client.get("/api/cameras/snapshot/40123456.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.headers["x-frame-status"] == "OK"
    refused(client.get("/api/cameras/snapshot/21009876.jpg"), "camera_unreachable")
    p = client.post("/api/cameras/apply-profile", json={"role": "main"}).json()
    assert p["ok"] is True and p["mismatches"] == [] and len(p["settings_sha256"]) == 64
    refused(client.post("/api/cameras/apply-profile", json={"role": "top"}), "role_not_in_program")


# ---------------------------------------------------------------- results
def test_results_filters_and_paging(client: TestClient) -> None:
    page = client.get("/api/results?limit=10").json()
    assert len(page["items"]) == 10 and page["has_more"] is True and page["items"][0]["id"] == LAST_ID
    ng = client.get("/api/results?total=NG&limit=200").json()["items"]
    assert ng and all(i["total_name"] == "NG" for i in ng)
    ch = client.get("/api/results?flag=challenge").json()["items"]
    assert ch and all(i["challenge_part"] for i in ch)
    totals = {i["total_name"] for i in client.get("/api/results?limit=500").json()["items"]}
    assert {"OK", "NG", "NOT_EVALUATED", "TIMEOUT", "ABORTED", "TEST", "CHALLENGE_PASS", "CHALLENGE_FAIL", "NONE"} <= totals
    refused(client.get("/api/results?total=MAYBE"), "bad_filter")
    refused(client.get("/api/results?since=yesterday"), "bad_filter")


def test_results_csv(client: TestClient) -> None:
    r = client.get("/api/results.csv?total=NG")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][0] == "inspection_id" and len(rows) > 1 and all(row[8] == "NG" for row in rows[1:])


def test_evidence_images(client: TestClient) -> None:
    png = client.get(f"/api/results/{LAST_ID}/image/main.png")
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    img = cv2.imdecode(np.frombuffer(png.content, np.uint8), cv2.IMREAD_UNCHANGED)
    assert img.shape[:2] == (480, 640)
    jpg = client.get(f"/api/results/{LAST_ID}/overlay/main.jpg")
    assert jpg.status_code == 200 and jpg.content[:2] == b"\xff\xd8"
    assert client.get(f"/api/results/{LAST_ID}/image/top.png").status_code == 404
    assert client.get("/api/results/1/image/main.png").status_code == 404
    assert client.get("/api/results/1").status_code == 404


# ---------------------------------------------------------------- challenge
def test_challenge_flow(client: TestClient) -> None:
    d = client.get("/api/challenge").json()
    assert d["status"]["clause"] == "IATF 16949 10.2.4" and [c["id"] for c in d["catalogue"]] == ["CH-100", "CH-101", "CH-102", "CH-103"]
    assert any(not r["passed"] for r in d["records"])                                            # seeded failure
    refused(client.post("/api/challenge/run", json={"part_id": "CH-100"}), "forbidden")
    as_user(client, "t", "technician")
    assert client.post("/api/challenge/run", json={"part_id": "CH-100"}).json()["passed"] is True
    r = client.post("/api/challenge/run", json={"part_id": "CH-101", "image_id": "ch-ch-101"}).json()
    assert r["passed"] is True and r["record"]["inspection_id"]
    refused(client.post("/api/challenge/run", json={"part_id": "CH-999"}), "unknown_part")
    assert client.get("/api/challenge/records?limit=2").json()["items"][0]["part_id"] == "CH-101"


# ---------------------------------------------------------------- PLC
def test_plc_snapshot_and_exports(client: TestClient) -> None:
    s = client.get("/api/plc").json()
    names = {b["name"] for b in s["inputs"]["bits"]}
    assert {"SystemReady", "ResultValid", "PLCHeartbeatOK"} <= names and s["heartbeat"]["plc_ok"] is True
    assert any(w["name"] == "ActiveProgramSignature" for w in s["inputs"]["words"])
    assert len(client.get("/api/plc/faults").json()["items"]) >= 20
    files = client.get("/api/plc/export").json()["files"]
    name = files[0]["filename"]
    r = client.get(f"/api/plc/export/{name}")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"] and len(r.content) == files[0]["bytes"]
    assert client.get("/api/plc/export/..%5Cfakes.py").status_code == 404


def test_virtual_plc_handshake_and_gating(client: TestClient) -> None:
    refused(client.post("/api/plc/virtual", json={"action": "trigger"}), "forbidden")
    refused(client.post("/api/plc/virtual", json={"action": "ack"}), "nothing_to_ack")             # operator may ack
    as_user(client, "t", "technician")
    r = client.post("/api/plc/virtual", json={"action": "trigger", "params": {"part_seq": 9001}}).json()
    assert "9001" in r["message"] and r["snapshot"]["virtual"]["result_valid"] is True
    assert {e["signal"] for e in r["snapshot"]["timeline"]} >= {"Trigger", "TriggerAck", "Busy", "ResultValid"}
    refused(client.post("/api/plc/virtual", json={"action": "trigger"}), "result_not_acked")
    assert client.post("/api/plc/virtual", json={"action": "ack"}).json()["ok"] is True
    client.post("/api/plc/virtual", json={"action": "heartbeat_off"})
    st = client.get("/api/station/status").json()
    assert st["state"] == "FAULT" and st["ready"] is False
    refused(client.post("/api/plc/virtual", json={"action": "trigger"}), "not_ready")
    client.post("/api/plc/virtual", json={"action": "heartbeat_on"})
    client.post("/api/plc/virtual", json={"action": "fault_reset"})
    assert client.get("/api/station/status").json()["state"] == "READY"
    refused(client.post("/api/plc/virtual", json={"action": "Drop Table"}), "bad_action")
    refused(client.post("/api/plc/virtual", json={"action": "trigger", "params": {"user": "x"}}), "bad_param")


# ---------------------------------------------------------------- diagnostics / library / audit
def test_diagnostics(client: TestClient) -> None:
    d = client.get("/api/diagnostics").json()
    assert d["errors"] == {} and d["disk"]["free_gb"] > 0 and d["audit"]["ok"] is True
    assert {c["id"] for c in d["conditions"]} >= {"program", "cameras", "plc", "challenge"}
    assert d["versions"]["opencv"] and d["plc"]["heartbeat"]["plc_ok"] is True


def test_library(client: TestClient) -> None:
    cols = {c["id"]: c for c in client.get("/api/library/collections").json()["items"]}
    assert cols["legacy-117"]["count"] == 24
    ng = client.get("/api/library/images?collection=legacy-117&label=ng").json()["items"]
    assert ng and all(i["label"] == "ng" for i in ng)
    assert client.get("/api/library/images/lg117-0001/meta").json()["id"] == "lg117-0001"
    thumb = client.get("/api/library/images/lg117-0001/thumb.jpg")
    t = cv2.imdecode(np.frombuffer(thumb.content, np.uint8), cv2.IMREAD_COLOR)
    assert max(t.shape[:2]) == 320
    assert client.get("/api/library/images/lg117-0001.png").content[:4] == b"\x89PNG"
    assert client.get("/api/library/images/nope/thumb.jpg").status_code == 404
    refused(client.post("/api/library/images/lg117-0001/label", json={"label": "ok"}), "forbidden")


def test_library_upload_and_label(client: TestClient) -> None:
    ok, buf = cv2.imencode(".png", np.full((60, 80), 128, np.uint8))
    as_user(client, "t", "technician")
    r = client.post("/api/library/upload", files=[("files", ("a.png", buf.tobytes(), "image/png"))],
                    data={"collection": "uploads", "label": "ok"})
    item = r.json()["items"][0]
    assert item["width"] == 80 and item["label"] == "ok"
    refused(client.post("/api/library/upload", files=[("files", ("b.png", b"not an image", "image/png"))],
                        data={"collection": "uploads"}), "bad_image")
    assert client.post(f"/api/library/images/{item['id']}/label", json={"label": "ng"}).json()["label"] == "ng"


def test_audit_gating_and_broken_chain(client: TestClient, ctx) -> None:
    refused(client.get("/api/audit"), "forbidden")
    as_user(client, "q.patel", "quality")
    d = client.get("/api/audit").json()
    assert d["chain"]["ok"] is True and d["events"]
    ctx.audit._entries[2]["details"] = {"tampered": True}
    chain = client.get("/api/audit/verify").json()
    assert chain["ok"] is False and chain["first_bad"] == 3
    assert any(c["id"] == "audit" and not c["ok"] for c in client.get("/api/station/status").json()["conditions"])
