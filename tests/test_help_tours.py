"""Guided tours (lane HELP, 2026-11-25): every tour step's selector exists on the page the tour runs on.

Static checks always run. The page check starts the fake station UI (with the PTZ simulator) on a free local port and
loads each tour's page in headless Edge with ?clcv_tourcheck=<tour>: help.js resolves every step exactly like the tour
engine (CSS selector + optional text match, 'before' clicks included) and writes the result into the DOM, which Edge
dumps (--dump-dom). Skipped when Edge is not installed. Tours of pages that are not merged yet (requires: route /
static) are skipped until their page exists - then they must pass.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from urllib.request import urlopen

import pytest

from clcvision.help import load_help

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "clcvision" / "web" / "static"
EDGE_CANDIDATES = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                   r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
EDGE = next((p for p in EDGE_CANDIDATES if os.path.exists(p)), None) or shutil.which("msedge")
TOURS = load_help().tours
ROLE_FOR = {"operator": "operator", "technician": "technician", "engineer": "engineer", "quality": "quality", "admin": "admin"}
REQUIRED = {"run": "operator", "add-camera": "technician", "new-part": "engineer", "studio-first": "engineer",
            "inspect-ptz": "technician"}


def test_the_five_requested_tours_exist_for_their_roles():
    have = {t["id"]: t for t in TOURS}
    for tid, role in REQUIRED.items():
        assert tid in have, tid
        assert have[tid]["role"] == role, tid
        assert len(have[tid]["steps"]) >= 4, tid


def test_every_role_is_offered_a_tour_on_its_first_visit():
    offered = {r for t in TOURS for r in t.get("offer_for", [])}
    assert {"operator", "technician", "engineer", "quality", "admin"} <= offered


def test_tours_of_pages_from_other_lanes_wait_for_their_page():
    have = {t["id"]: t for t in TOURS}
    assert have["reports"]["requires"] == {"route": "/reports"}
    assert have["auto-program"]["requires"] == {"static": "js/auto-program.js"}


@pytest.mark.parametrize("tour", TOURS, ids=[t["id"] for t in TOURS])
def test_tour_steps_are_well_formed(tour):
    for step in tour["steps"]:
        assert step["selector"].strip() and step["title"].strip() and step["text"].strip()
        assert len(step["text"]) <= 320
        for act in step.get("before", []):
            assert act.get("click")
    assert tour["path"].startswith("/")


# ------------------------------------------------------------------------------------------------ in the browser
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def station(tmp_path_factory):
    if not EDGE:
        pytest.skip("Microsoft Edge is not installed")
    import uvicorn

    from clcvision.web.app import create_app
    from clcvision.web.fakes import STATION, build_fake_context
    tmp = tmp_path_factory.mktemp("help-tours")
    ctx = build_fake_context(data_dir=tmp / "app")
    try:                                   # a PTZ camera so the Inspect tour sees the camera chip and PTZ buttons
        from clcvision.acquisition.registry import DriverRegistry
        from clcvision.fleet import FleetServiceImpl
        from clcvision.ptz.sim import PtzSimDriver
        settings = SimpleNamespace(data_dir=tmp / "fleet", station_id=STATION, allow_weak_production=False)
        fleet = FleetServiceImpl(settings, DriverRegistry(settings, drivers=[PtzSimDriver(time_scale=4.0)]), audit=ctx.audit)
        ctx.fleet = fleet
        fleet.discover()
    except Exception:  # noqa: BLE001 - the fake fleet is enough for the other tours
        pass
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(ctx, version="test"), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}", tmp
    server.should_exit = True
    thread.join(timeout=10)


def _available(base: str, tour: dict) -> bool:
    req = tour.get("requires") or {}
    if "static" in req:
        return (STATIC / req["static"]).is_file()
    if "route" in req:
        try:
            with urlopen(base + req["route"], timeout=10) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001
            return False
    return True


def _dump(base: str, tmp: Path, role: str, target: str, budget_ms: int = 15000) -> str:
    url = f"{base}/static/as.html?name=Tour%20check&role={role}&snapshot=1&next={quote(target, safe='')}"
    profile = tmp / f"edge-{abs(hash(target))}"
    cmd = [EDGE, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
           f"--user-data-dir={profile}", "--window-size=1366,768", f"--virtual-time-budget={budget_ms}", "--dump-dom", url]
    out = subprocess.run(cmd, capture_output=True, timeout=120)
    return out.stdout.decode("utf-8", "replace")


@pytest.mark.parametrize("tour", TOURS, ids=[t["id"] for t in TOURS])
def test_every_tour_step_selector_exists_on_its_page(station, tour):
    base, tmp = station
    if not _available(base, tour):
        pytest.skip(f"tour {tour['id']}: its page is not on this build yet ({tour.get('pending', '')})")
    path = tour["path"].replace("{active}", "117")          # the fake station's active program
    target = path + ("&" if "?" in path else "?") + "clcv_tourcheck=" + tour["id"]
    dom = ""
    for _ in range(2):                                        # one retry when the PC is busy
        dom = _dump(base, tmp, ROLE_FOR.get(tour["role"], "engineer"), target)
        if 'id="clcv-tourcheck"' in dom:
            break
    m = re.search(r'<script type="application/json" id="clcv-tourcheck">(.*?)</script>', dom, re.S)
    assert m, f"tour {tour['id']}: the page did not report (is help.js loaded?): {dom[:400]}"
    result = json.loads(m.group(1).replace("&quot;", '"').replace("&amp;", "&"))
    missing = [s for s in result["steps"] if not s["found"]]
    assert not missing, f"tour {tour['id']} on {result['path']}: steps not on the page: {missing}"
