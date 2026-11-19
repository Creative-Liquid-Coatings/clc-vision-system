"""Program Studio (lane N4b): routes, rules and the browser geometry vectors.

Self-contained: a minimal fake AppContext lives here (the shared fakes are written in parallel by lane N4a) and
"shell.html" is replaced by a minimal stand-in so these tests do not depend on the shell's own variables.
"""
from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import jinja2
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from clcvision.engine.contract import Execution, TeachOutcome
from clcvision.model.geometry import CircleROI, PolygonROI, Pose2D, RectROI
from clcvision.model.program import CameraRole, Limits, Program, Reason, ROISpec, ToolSpec, format_signature
from clcvision.model.results import Overlay, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.runtime.services import AppContext, ServiceError
from clcvision.web import deps
from clcvision.web.routes import studio

WEB = Path(deps.__file__).resolve().parent
STATIC = WEB / "static"
MIN_SHELL = """<!doctype html><html><head><title>{% block title %}{% endblock %}</title>{% block head %}{% endblock %}
</head><body data-page="{{ page }}">{% block content %}{% endblock %}{% block scripts %}{% endblock %}</body></html>"""


# ----------------------------------------------------------------------------------------------------- fakes
class FakeLibrary:
    def __init__(self) -> None:
        self.images: dict[str, tuple[dict, np.ndarray]] = {}
        self.loads = 0

    def put(self, image_id: str, img: np.ndarray, label: str = "", collection: str = "set-a") -> None:
        meta = {"id": image_id, "collection": collection, "filename": image_id + ".png", "label": label,
                "path": "C:/secret/" + image_id + ".png", "width": img.shape[1], "height": img.shape[0],
                "mtime": 1.0, "bytes": int(img.nbytes)}
        self.images[image_id] = (meta, img)

    def collections(self):
        names = sorted({m["collection"] for m, _ in self.images.values()})
        return [{"id": n, "label": n, "kind": "upload", "count": sum(m["collection"] == n for m, _ in self.images.values())}
                for n in names]

    def list(self, collection=None, limit=500):
        return [dict(m) for m, _ in self.images.values() if collection in (None, m["collection"])][:limit]

    def get(self, image_id):
        if image_id not in self.images:
            raise ServiceError("unknown-image", f"Image {image_id} is not in the library.")
        return dict(self.images[image_id][0])

    def load(self, image_id):
        self.get(image_id)
        self.loads += 1
        return self.images[image_id][1].copy()


class FakePrograms:
    """In-memory ProgramService with the documented semantics; approve deliberately does NOT check the author so
    the route's own separation-of-duties check is what the tests exercise."""

    def __init__(self) -> None:
        self.store: dict[tuple[int, int], Program] = {}
        self.calls: list[tuple] = []

    def add(self, program: Program) -> Program:
        self.store[(program.number, program.revision)] = program
        return program

    def list(self):
        latest: dict[int, Program] = {}
        for (n, _), p in sorted(self.store.items()):
            latest[n] = p
        return list(latest.values())

    def revisions(self, number):
        return [p for (n, _), p in sorted(self.store.items()) if n == number]

    def get(self, number, revision=None):
        revs = self.revisions(number)
        if not revs:
            raise ServiceError("not-found", f"Program {number} does not exist.")
        if revision is None:
            active = [p for p in revs if p.state == "active"]
            return (active or revs)[-1]
        if (number, revision) not in self.store:
            raise ServiceError("not-found", f"Program {number} revision {revision} does not exist.")
        return self.store[(number, revision)]

    def save_draft(self, program, user):
        self.calls.append(("save", program.number, program.revision, program.state, user))
        stored = self.store.get((program.number, program.revision))
        if stored is not None and stored.state != "draft":
            rev = max(p.revision for p in self.revisions(program.number)) + 1
            program = program.model_copy(update={"revision": rev, "state": "draft", "author": user,
                                                 "approved_by": None, "approved_at": None})
        elif stored is None:
            program = program.model_copy(update={"state": "draft", "author": program.author or user})
        self.store[(program.number, program.revision)] = program
        return program

    def verify(self, number, revision, user):
        p = self.get(number, revision)
        self.store[(number, revision)] = p.model_copy(update={"state": "verified"})
        return {"passed": True, "rows": [{"image": "img-ok", "expected": "OK", "total": "OK"}]}

    def approve(self, number, revision, user):
        p = self.get(number, revision)
        self.calls.append(("approve", number, revision, user))
        p = p.model_copy(update={"state": "approved", "approved_by": user, "approved_at": "2026-11-18T23:00:00"})
        self.store[(number, revision)] = p
        return p

    def activate(self, number, revision, user):
        p = self.get(number, revision).model_copy(update={"state": "active"})
        self.store[(number, revision)] = p
        return p

    def diff(self, number, rev_a, rev_b):
        return {"summary": f"{rev_a} -> {rev_b}"}


class FakeEngine:
    """Deterministic engine: "locate.blob" finds the bright blob centroid; "measure.mean" judges ROI mean grey."""

    def __init__(self) -> None:
        self.calls = 0
        self.fail_with: Exception | None = None

    def tool_types(self):
        return [
            {"type": "locate.blob", "label": "Blob locator", "category": "Locate",
             "params": [{"name": "threshold", "type": "int", "default": 128, "description": "grey threshold"}],
             "values": [{"name": "score", "unit": ""}]},
            {"type": "measure.mean", "label": "Mean grey", "category": "Measure",
             "params": [{"name": "channel", "type": "choice", "default": "grey", "choices": ["grey", "red"],
                         "description": "plane"}],
             "values": [{"name": "mean", "unit": "grey"}], "extra": "kept"},
            {"label": "no type - dropped"},
        ]

    @staticmethod
    def _mean(img: np.ndarray, spec: ToolSpec, pose: Pose2D) -> float:
        grey = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        poly = spec.roi.to_geometry().polygon_px(pose)
        mask = np.zeros(grey.shape, np.uint8)
        cv2.fillPoly(mask, [np.round(poly).astype(np.int32)], 255)
        return float(cv2.mean(grey, mask=mask)[0])

    def execute(self, program, images, *, px_per_mm=None, time_budget_ms=None):
        self.calls += 1
        if self.fail_with is not None:
            raise self.fail_with
        ppm = px_per_mm or {}
        results: dict[str, ToolResult] = {}
        poses: dict[str, Pose2D] = {}
        for spec in program.tools:
            scale = ppm.get(spec.camera_role, 1.0)
            if not spec.enabled:
                results[spec.id] = ToolResult(spec.id, ToolStatus.DISABLED, gating=False)
                continue
            if spec.fixture is not None and spec.fixture not in poses:
                results[spec.id] = ToolResult(spec.id, ToolStatus.NOT_EXECUTED, gating=spec.gating)
                continue
            pose = poses[spec.fixture] if spec.fixture else Pose2D.identity(scale)
            img = images[spec.camera_role]
            if spec.type == "locate.blob":
                grey = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                ys, xs = np.nonzero(grey > int(spec.params.get("threshold", 128)))
                if xs.size == 0:
                    results[spec.id] = ToolResult(spec.id, ToolStatus.NG, reason=1, message="no part")
                    continue
                found = Pose2D(float(xs.mean()), float(ys.mean()), 0.0, scale)
                poses[spec.id] = found
                results[spec.id] = ToolResult(spec.id, ToolStatus.OK, values={"score": np.float64(0.97)},
                                              pose=found, time_ms=0.5)
            else:
                mean = self._mean(img, spec, pose)
                lim = spec.limits.get("mean", Limits())
                ok = lim.check(mean)
                status = ToolStatus.OK if ok else ToolStatus.NG
                if not spec.gating:
                    status = ToolStatus.REPORT_ONLY
                poly = spec.roi.to_geometry().polygon_px(pose)
                results[spec.id] = ToolResult(
                    spec.id, status, values={"mean": np.float32(mean), "nan_value": float("nan")},
                    reason=None if ok else 2, message="" if ok else "too dark", action="" if ok else "check paint",
                    gating=spec.gating, time_ms=1.25,
                    overlays=[Overlay("polygon", poly.tolist(), spec.id, "ok" if ok else "ng")])
        tools = [results[t.id] for t in program.tools]
        gating = [r for r in tools if r.gating and r.status not in (ToolStatus.DISABLED, ToolStatus.REPORT_ONLY)]
        bad = [r for r in gating if r.status != ToolStatus.OK]
        total = TotalStatus.NG if bad else TotalStatus.OK
        first = bad[0].tool_id if bad else None
        reason_code = None
        if first:
            idx = [t.id for t in program.tools].index(first) + 1
            reason_code = idx * 100 + (results[first].reason or 0)
        return Execution(total, tools, first, reason_code, {"total": 3.5}, {}, poses)

    def teach_tool(self, program, tool_id, ok_images, ng_images=None):
        spec = program.tool(tool_id)
        pose_tool = program.tool(spec.fixture) if spec.fixture else None

        def measure(sample):
            img = sample[spec.camera_role]
            pose = Pose2D.identity(1.0)
            if pose_tool is not None:
                grey = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                ys, xs = np.nonzero(grey > int(pose_tool.params.get("threshold", 128)))
                pose = Pose2D(float(xs.mean()), float(ys.mean()), 0.0, 1.0)
            return self._mean(img, spec, pose)

        oks = [measure(s) for s in ok_images]
        ngs = [measure(s) for s in (ng_images or [])]
        new = spec.model_copy(deep=True)
        new.limits["mean"] = Limits(lo=round(min(oks) - 10, 3), hi=round(max(oks) + 10, 3), unit="grey")
        return TeachOutcome(new, {"templates": {tool_id: f"tpl-{len(oks)}"}},
                            {"ok_values": oks, "ng_values": ngs, "margins": {"mean": 10.0}, "warnings": []})


# ----------------------------------------------------------------------------------------------------- builders
def part_image(dx: int = 0, grey: int = 200) -> np.ndarray:
    """Black frame with a bright 'part' (80 x 60 px) whose centre moves with dx; a grey patch inside it."""
    img = np.zeros((240, 320, 3), np.uint8)
    cx, cy = 160 + dx, 120
    cv2.rectangle(img, (cx - 40, cy - 30), (cx + 40, cy + 30), (255, 255, 255), -1)
    cv2.rectangle(img, (cx - 10, cy - 10), (cx + 10, cy + 10), (grey, grey, grey), -1)
    return img


def demo_program(**update) -> Program:
    p = Program(
        number=7, revision=1, name="Bezel 7", author="erin", part_numbers=["PN-7"],
        cameras=[CameraRole(role="main", nominal_mm_per_px=0.5)],
        tools=[
            ToolSpec(id="locator", type="locate.blob", fixture=None, params={"threshold": 250},
                     roi=ROISpec(shape="rect", cx=80, cy=60, w=160, h=120)),
            ToolSpec(id="paint", type="measure.mean", name="Paint grey", fixture="locator",
                     roi=ROISpec(shape="rect", cx=0, cy=0, w=8, h=8),
                     limits={"mean": Limits(lo=150, hi=250, unit="grey")},
                     reasons=[Reason(code=2, text="Too dark", action="Check paint booth")]),
        ],
        resources={"regression": {"ok": ["img-ok", "img-ok2"], "ng": ["img-ng"]},
                   "templates": {"other-tool": "keep-me"}},
    )
    return p.model_copy(update=update) if update else p


@pytest.fixture()
def ctx() -> AppContext:
    lib = FakeLibrary()
    lib.put("img-ok", part_image(0, 200), "ok")
    lib.put("img-ok2", part_image(12, 205), "ok")
    lib.put("img-ng", part_image(-8, 60), "ng")
    programs = FakePrograms()
    programs.add(demo_program())
    return AppContext(fleet=None, programs=programs, station=None, challenges=None, plc=None, audit=None,
                      library=lib, settings=SimpleNamespace(station_id="test-station"), engine=FakeEngine())


@pytest.fixture()
def shell_stub():
    original = deps.templates.env.loader
    deps.templates.env.loader = jinja2.ChoiceLoader([jinja2.DictLoader({"shell.html": MIN_SHELL}), original])
    yield
    deps.templates.env.loader = original


def make_client(ctx: AppContext) -> TestClient:
    app = FastAPI()
    app.state.ctx = ctx

    @app.exception_handler(ServiceError)
    async def _service_error(request, exc: ServiceError):
        return JSONResponse(exc.to_dict(), status_code=409)

    app.include_router(studio.router)
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
    return TestClient(app)


def as_user(client: TestClient, name: str, role: str) -> TestClient:
    client.cookies.set(deps.USER_COOKIE, f"{name}|{role}")
    return client


@pytest.fixture()
def client(ctx, shell_stub) -> TestClient:
    return as_user(make_client(ctx), "erin", "engineer")


def boot_of(html: str) -> dict:
    m = re.search(r'<script type="application/json" id="studio-boot">(.*?)</script>', html, re.S)
    assert m, "boot data missing"
    return json.loads(m.group(1))


def body(program: Program, **extra) -> dict:
    return {"program": program.model_dump(mode="json"), **extra}


# ----------------------------------------------------------------------------------------------------- pages
def test_page_existing_program(client):
    r = client.get("/programs/7/studio")
    assert r.status_code == 200
    boot = boot_of(r.text)
    assert boot["mode"] == "edit" and boot["number"] == 7 and boot["revision"] == 1
    assert boot["engine"] == {"run": True, "teach": True, "types": True}
    assert boot["user"] == {"name": "erin", "role": "engineer"}
    assert "/static/studio/studio.js" in r.text and "/static/studio/studio.css" in r.text


def test_page_new_program(client):
    r = client.get("/programs/new/studio")
    assert r.status_code == 200
    boot = boot_of(r.text)
    assert boot["mode"] == "new" and boot["number"] is None and boot["next_number"] == 8


def test_page_latest_revision_rev_param_and_missing_program(client, ctx):
    ctx.programs.add(demo_program(revision=2))
    assert boot_of(client.get("/programs/7/studio").text)["revision"] == 2
    assert boot_of(client.get("/programs/7/studio?rev=1").text)["revision"] == 1
    r = client.get("/programs/99/studio")
    assert r.status_code == 404 and boot_of(r.text)["error"]["error"] == "not-found"


def test_page_and_api_without_engine(ctx, shell_stub):
    ctx.engine = None
    c = make_client(ctx)
    r = c.get("/programs/7/studio")
    assert r.status_code == 200 and boot_of(r.text)["engine"] == {"run": False, "teach": False, "types": False}
    tt = c.get("/api/studio/tool-types").json()
    assert tt["types"] == [] and "engine" in tt["message"].lower()
    r = c.post("/api/studio/run", json=body(demo_program(), images={"main": "img-ok"}))
    assert r.status_code == 409 and r.json()["error"] == "engine-unavailable"


# ----------------------------------------------------------------------------------------------------- API
def test_tool_types_passthrough(client):
    data = client.get("/api/studio/tool-types").json()
    assert data["engine"]["types"] is True
    types = {t["type"]: t for t in data["types"]}
    assert set(types) == {"locate.blob", "measure.mean"}
    mean = types["measure.mean"]
    assert mean["params"][0]["choices"] == ["grey", "red"] and mean["values"] == [{"name": "mean", "unit": "grey"}]
    assert mean["extra"] == "kept" and mean["category"] == "Measure" and mean["label"] == "Mean grey"


def test_get_program_payload(client):
    data = client.get("/api/studio/programs/7").json()
    p = demo_program()
    assert data["program"]["name"] == "Bezel 7"
    assert data["signature_text"] == format_signature(p.plc_signature()) and data["sha256"] == p.content_sha256()
    assert [r["revision"] for r in data["revisions"]] == [1]
    perms = data["permissions"]
    assert perms["save"]["ok"] and perms["verify"]["ok"]
    assert not perms["approve"]["ok"] and "quality" in perms["approve"]["why"]
    assert data["problems"] == {"errors": [], "warnings": []}


def test_permissions_explain_author_state_and_role(ctx, shell_stub):
    perms = as_user(make_client(ctx), "erin", "quality").get("/api/studio/programs/7").json()["permissions"]
    assert not perms["approve"]["ok"] and "author" in perms["approve"]["why"]
    perms = as_user(make_client(ctx), "quinn", "quality").get("/api/studio/programs/7").json()["permissions"]
    assert not perms["approve"]["ok"] and "Verify" in perms["approve"]["why"]
    perms = as_user(make_client(ctx), "olly", "operator").get("/api/studio/programs/7").json()["permissions"]
    assert not perms["edit"]["ok"] and not perms["activate"]["ok"] and perms["edit"]["why"]


def test_run_returns_tool_results(client, ctx):
    r = client.post("/api/studio/run", json=body(demo_program(), images={"main": "img-ok"}))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total_name"] == "OK" and data["total"] == 1 and data["first_fail"] is None
    assert data["px_per_mm"] == {"main": 2.0}
    assert data["images"]["main"] == {"id": "img-ok", "width": 320, "height": 240, "channels": 3}
    tools = {t["tool_id"]: t for t in data["tools"]}
    assert tools["locator"]["pose"]["px_per_mm"] == 2.0
    assert data["poses"]["locator"]["x"] == pytest.approx(160.0, abs=0.6)
    paint = tools["paint"]
    assert paint["status_name"] == "OK" and paint["values"]["nan_value"] is None and paint["name"] == "Paint grey"
    check = paint["checks"][0]
    assert check["name"] == "mean" and check["value"] == pytest.approx(200.0, abs=0.5) and check["state"] == "ok"
    assert check["margin"] == pytest.approx(50.0, abs=0.5) and check["margin_frac"] == pytest.approx(1.0, abs=0.01)
    assert paint["overlays"][0]["kind"] == "polygon" and len(paint["overlays"][0]["points"]) == 4
    assert data["cycle_ms"] == 3.5 and data["max_cycle_ms"] == 1500
    assert ctx.programs.calls == []          # instant feedback stores nothing


def test_run_ng_reports_reason_first_fail_and_margin(client):
    data = client.post("/api/studio/run", json=body(demo_program(), images={"main": "img-ng"})).json()
    assert data["total_name"] == "NG" and data["first_fail"] == "paint" and data["first_fail_name"] == "Paint grey"
    assert data["reason_code"] == 202
    paint = next(t for t in data["tools"] if t["tool_id"] == "paint")
    assert paint["message"] == "too dark" and paint["action"] == "check paint"
    assert paint["checks"][0]["state"] == "ng" and paint["checks"][0]["margin"] < 0


def test_run_errors_are_409(client, ctx):
    r = client.post("/api/studio/run", json=body(demo_program(), images={"main": "nope"}))
    assert r.status_code == 409 and r.json()["error"] == "unknown-image"
    r = client.post("/api/studio/run", json=body(demo_program(), images={}))
    assert r.status_code == 409 and r.json()["error"] == "no-image"
    r = client.post("/api/studio/run", json={"program": {"number": "x"}, "images": {"main": "img-ok"}})
    assert r.status_code == 409 and r.json()["error"] == "invalid-program"
    ctx.engine.fail_with = RuntimeError("boom")
    r = client.post("/api/studio/run", json=body(demo_program(), images={"main": "img-ok"}))
    assert r.status_code == 409 and r.json()["error"] == "run-failed" and "boom" in r.json()["message"]


def test_run_caches_decoded_images(client, ctx):
    for _ in range(3):
        assert client.post("/api/studio/run", json=body(demo_program(), images={"main": "img-ok"})).status_code == 200
    assert ctx.library.loads == 1 and ctx.engine.calls == 3


def test_teach_merges_resources(client):
    r = client.post("/api/studio/teach", json=body(demo_program(), tool_id="paint", ok=["img-ok", "img-ok2"],
                                                    ng=["img-ng"]))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["spec"]["limits"]["mean"]["lo"] == pytest.approx(190.0, abs=0.6)
    assert data["previous"]["limits"]["mean"]["lo"] == 150
    res = data["resources"]
    assert res["templates"] == {"other-tool": "keep-me", "paint": "tpl-2"}      # deep merge keeps other tools
    assert res["regression"] == {"ok": ["img-ok", "img-ok2"], "ng": ["img-ng"]}
    assert res["taught"]["paint"]["by"] == "erin" and res["taught"]["paint"]["ng"] == [{"main": "img-ng"}]
    assert data["report"]["ok_values"][0] == pytest.approx(200.0, abs=0.6) and data["resource_keys"] == ["templates"]
    prog = Program.model_validate(data["program"])
    assert prog.tool("paint").limits["mean"].lo == data["spec"]["limits"]["mean"]["lo"]
    assert prog.resources == res


def test_teach_rules(client, ctx, shell_stub):
    r = client.post("/api/studio/teach", json=body(demo_program(), tool_id="paint", ok=[]))
    assert r.status_code == 409 and r.json()["error"] == "no-ok-images"
    r = client.post("/api/studio/teach", json=body(demo_program(), tool_id="ghost", ok=["img-ok"]))
    assert r.status_code == 409 and r.json()["error"] == "unknown-tool"
    op = as_user(make_client(ctx), "olly", "operator")
    r = op.post("/api/studio/teach", json=body(demo_program(), tool_id="paint", ok=["img-ok"]))
    assert r.status_code == 409 and r.json()["error"] == "forbidden"


def test_save_requires_engineer(ctx, shell_stub):
    p = demo_program(name="Renamed")
    r = as_user(make_client(ctx), "olly", "operator").post("/api/studio/programs", json=body(p))
    assert r.status_code == 409 and r.json()["error"] == "forbidden" and ctx.programs.calls == []
    eng = as_user(make_client(ctx), "erin", "engineer")
    r = eng.post("/api/studio/programs", json=body(p, base_sha256=demo_program().content_sha256()))
    assert r.status_code == 200, r.text
    assert r.json()["program"]["name"] == "Renamed" and ctx.programs.get(7, 1).name == "Renamed"


def test_save_ignores_client_approval_fields(client, ctx):
    forged = demo_program(state="approved", approved_by="mallory", author="mallory")
    assert client.post("/api/studio/programs", json=body(forged)).status_code == 200
    saved = ctx.programs.get(7, 1)
    assert saved.state == "draft" and saved.approved_by is None and saved.author == "erin"


def test_save_of_approved_revision_creates_next_revision(client, ctx):
    ctx.programs.add(demo_program(state="approved", approved_by="quinn"))
    r = client.post("/api/studio/programs", json=body(demo_program(name="Bezel 7b", state="approved")))
    assert r.status_code == 200
    assert r.json()["program"]["revision"] == 2 and r.json()["program"]["state"] == "draft"
    assert ctx.programs.get(7, 1).name == "Bezel 7"                 # approved content untouched
    r = client.post("/api/studio/programs", json=body(demo_program(name="Bezel 7c", state="approved")))
    assert r.status_code == 409 and r.json()["error"] == "draft-exists"


def test_save_refuses_stale_draft_and_ambiguous_programs(client):
    r = client.post("/api/studio/programs", json=body(demo_program(name="x"), base_sha256="0" * 64))
    assert r.status_code == 409 and r.json()["error"] == "stale"
    dup = demo_program()
    dup.tools.append(dup.tools[1].model_copy())
    r = client.post("/api/studio/programs", json=body(dup))
    assert r.status_code == 409 and "more than once" in r.json()["message"]
    cyc = demo_program()
    cyc.tools[0].fixture = "paint"
    r = client.post("/api/studio/programs", json=body(cyc))
    assert r.status_code == 409 and "circular" in r.json()["message"]
    bad = demo_program()
    bad.tools[1].limits["mean"] = Limits(lo=10, hi=5)
    assert client.post("/api/studio/programs", json=body(bad)).json()["error"] == "invalid-program"


def test_create_new_program(client, ctx):
    r = client.post("/api/studio/programs", json=body(Program(number=7, name="Clash"), create=True))
    assert r.status_code == 409 and r.json()["error"] == "number-in-use"
    new = Program(number=12, name="Grille", state="approved", approved_by="x")
    assert client.post("/api/studio/programs", json=body(new, create=True)).status_code == 200
    saved = ctx.programs.get(12, 1)
    assert saved.state == "draft" and saved.author == "erin" and saved.approved_by is None


def test_approve_by_author_is_refused(ctx, shell_stub):
    ctx.programs.add(demo_program(state="verified"))
    r = as_user(make_client(ctx), "Erin", "quality").post("/api/studio/programs/7/1/approve")
    assert r.status_code == 409 and r.json()["error"] == "self-approval"       # case-insensitive author match
    assert not [c for c in ctx.programs.calls if c[0] == "approve"]
    r = as_user(make_client(ctx), "sam", "engineer").post("/api/studio/programs/7/1/approve")
    assert r.status_code == 409 and r.json()["error"] == "forbidden"


def test_verify_approve_activate_flow(ctx, shell_stub):
    eng = as_user(make_client(ctx), "erin", "engineer")
    r = eng.post("/api/studio/programs/7/1/activate")
    assert r.status_code == 409 and r.json()["error"] == "not-approved"
    r = eng.post("/api/studio/programs/7/1/verify")
    assert r.status_code == 200 and r.json()["report"]["passed"] is True and r.json()["program"]["state"] == "verified"
    r = as_user(make_client(ctx), "quinn", "quality").post("/api/studio/programs/7/1/approve")
    assert r.status_code == 200 and r.json()["program"]["approved_by"] == "quinn"
    assert r.json()["permissions"]["approve"]["ok"] is False
    r = eng.post("/api/studio/programs/7/1/activate")
    assert r.status_code == 200 and r.json()["program"]["state"] == "active"


def test_diff_structural_and_service(client, ctx):
    b = demo_program(revision=2, max_cycle_ms=900)
    b.tools.reverse()
    b.tools[0].limits["mean"] = Limits(lo=160, hi=250, unit="grey")
    ctx.programs.add(b)
    data = client.get("/api/studio/programs/7/diff").json()
    assert (data["a"], data["b"]) == (1, 2) and data["service"] == {"summary": "1 -> 2"}
    changes = {c["path"]: c for c in data["changes"]}
    assert (changes["max_cycle_ms"]["a"], changes["max_cycle_ms"]["b"]) == (1500, 900)
    assert changes["tools[paint].limits.mean.lo"]["b"] == 160
    assert changes["tools"]["change"] == "reordered" and data["signature_a"] != data["signature_b"]
    r = client.get("/api/studio/programs/7/diff?b=1")
    assert r.status_code == 409 and r.json()["error"] == "no-previous-revision"


def test_regression_rows_and_escapes(client):
    data = client.post("/api/studio/regression", json=body(demo_program())).json()
    s = data["summary"]
    assert (s["ok_total"], s["ok_pass"], s["ng_total"], s["ng_caught"]) == (2, 2, 1, 1) and s["verdict"] == "PASS"
    assert {r["image_id"] for r in data["rows"]} == {"img-ok", "img-ok2", "img-ng"}
    loose = demo_program()
    loose.tools[1].limits["mean"] = Limits(lo=10, hi=250)
    s = client.post("/api/studio/regression", json=body(loose)).json()["summary"]
    assert s["escapes"] == ["img-ng"] and s["verdict"] == "FAIL"
    r = client.post("/api/studio/regression", json=body(demo_program(resources={})))
    assert r.status_code == 409 and r.json()["error"] == "no-regression-images"


def test_library_hides_server_paths(client):
    data = client.get("/api/studio/library").json()
    assert {i["id"] for i in data["images"]} == {"img-ok", "img-ok2", "img-ng"}
    assert all("path" not in i for i in data["images"]) and data["collections"][0]["count"] == 3


def test_helpers_margin_jsonable_merge():
    assert studio.margin(5.0, 0.0, 10.0) == (5.0, 1.0)
    assert studio.margin(9.5, 0.0, 10.0)[1] == pytest.approx(0.1)
    assert studio.margin(12.0, None, 10.0) == (-2.0, -0.2)
    assert studio.margin(50.0, 100.0, None) == (-50.0, -0.5)
    assert studio.margin(1.0, None, None) == (None, None)
    out = studio.to_jsonable({"a": np.float32(1.5), "b": np.array([1, 2]), "c": float("inf"), "d": ToolStatus.NG,
                              "e": Pose2D(1, 2, 0, 3)})
    assert out == {"a": 1.5, "b": [1, 2], "c": None, "d": 2, "e": {"x": 1, "y": 2, "theta_deg": 0.0, "px_per_mm": 3}}
    assert studio.merge_resources({"t": {"a": 1}, "x": 1}, {"t": {"b": 2}, "x": {"y": 1}}) == \
        {"t": {"a": 1, "b": 2}, "x": {"y": 1}}
