"""Program Studio static assets: selftest vectors, JS module wiring and the offline rule (lane N4b)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from clcvision.model.geometry import CircleROI, PolygonROI, Pose2D, RectROI
from clcvision.model.program import format_signature

WEB = Path(__file__).resolve().parents[1] / "clcvision" / "web"
STATIC = WEB / "static"
STUDIO = STATIC / "studio"
IMPORT_RE = re.compile(r'import\s*\{([^}]*)\}\s*from\s*"([^"]+)"')
EXPORT_RE = re.compile(r"export\s+(?:async\s+)?(?:function\*?|class|const|let)\s+([A-Za-z_$][\w$]*)")


def _vectors() -> dict:
    html = (STATIC / "selftest.html").read_text(encoding="utf-8")
    m = re.search(r'<script type="application/json" id="vectors">(.*?)</script>', html, re.S)
    assert m, "selftest.html lost its inline vectors"
    return json.loads(m.group(1))


def test_selftest_and_studio_assets_served():
    app = FastAPI()
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
    c = TestClient(app)
    r = c.get("/static/selftest.html")
    assert r.status_code == 200 and 'id="vectors"' in r.text and "/static/studio/geometry.js" in r.text
    for f in sorted(STUDIO.iterdir()):
        assert c.get(f"/static/studio/{f.name}").status_code == 200


def test_selftest_vectors_match_python_geometry():
    """The JS checks are only as good as their vectors: recompute every vector with model/geometry.py."""
    v = _vectors()
    pts = np.asarray(v["points"], dtype=np.float64)
    for i, pd in enumerate(v["poses"]):
        pose = Pose2D(pd["x"], pd["y"], pd["theta"], pd["scale"])
        assert np.allclose(pose.apply(pts), v["apply"][i], rtol=0, atol=1e-9)
        assert np.allclose(pose.inverse_apply(pts), v["inverse"][i], rtol=0, atol=1e-9)
        c = pose.compose(*v["compose_local"])
        assert [c.x, c.y, c.theta, c.scale] == pytest.approx([v["compose"][i][k] for k in ("x", "y", "theta", "scale")])
        assert pose.to_dict() == pytest.approx(v["to_dict"][i])
        for j, r in enumerate(v["rects"]):
            assert np.allclose(RectROI(**r).polygon_px(pose), v["rect_px"][i][j], rtol=0, atol=1e-9)
        circ = v["circle"]
        assert np.allclose(CircleROI(circ["cx"], circ["cy"], circ["r"]).polygon_px(pose, n=circ["n"]),
                           v["circle_px"][i], rtol=0, atol=1e-9)
        poly = PolygonROI(tuple((float(x), float(y)) for x, y in v["polygon"]))
        assert np.allclose(poly.polygon_px(pose), v["polygon_px"][i], rtol=0, atol=1e-9)
    for j, r in enumerate(v["rects"]):
        assert np.allclose(RectROI(**r).corners_mm(), v["rect_corners_mm"][j], rtol=0, atol=1e-12)
    assert all(format_signature(sig) == text for sig, text in v["signatures"])
    assert len(v["poses"]) >= 4 and any(abs(p["theta"]) > 3 for p in v["poses"])     # covers near-180 degrees


def _exports(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    names = set(EXPORT_RE.findall(text))
    for group in re.findall(r"export\s*\{([^}]*)\}", text):
        names.update(part.split(" as ")[-1].strip() for part in group.split(",") if part.strip())
    return names


def test_js_modules_import_names_their_targets_export():
    """No node in the venv: catch the most common ES-module breakage (missing file / missing export) statically."""
    files = sorted(STUDIO.glob("*.js"))
    assert {"studio.js", "geometry.js"} <= {f.name for f in files}
    for f in files:
        for names, src in IMPORT_RE.findall(f.read_text(encoding="utf-8")):
            target = STATIC / src[len("/static/"):] if src.startswith("/static/") else (f.parent / src).resolve()
            assert target.exists(), f"{f.name} imports missing module {src}"
            exported = _exports(target)
            for name in (n.strip().split(" as ")[0].strip() for n in names.split(",")):
                assert not name or name in exported, f"{f.name} imports '{name}' which {src} does not export"


def test_studio_assets_are_offline_and_template_uses_shell_blocks():
    """Plant PCs may be offline: no CDN, font or remote script references anywhere in the studio."""
    assets = list(STUDIO.glob("*")) + [STATIC / "selftest.html", WEB / "templates" / "studio.html"]
    for f in assets:
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"https?://(?!www\.w3\.org/2000/svg)", text), f"remote reference in {f.name}"
    tpl = (WEB / "templates" / "studio.html").read_text(encoding="utf-8")
    assert tpl.lstrip().startswith('{% extends "shell.html" %}')
    for block in ("title", "head", "content", "scripts"):
        assert "{% block " + block + " %}" in tpl
