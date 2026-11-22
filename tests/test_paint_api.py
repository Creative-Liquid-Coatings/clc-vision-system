"""Shared paint catalogue API (/api/paints, lane PAINT-OCR 2026-11-21)."""
from __future__ import annotations

import base64
from urllib.parse import quote

import cv2
import numpy as np
from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context


def client_for(tmp_path, role="engineer"):
    client = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    client.cookies.set("clcv_user", quote(f"e.ng|{role}", safe=""))
    return client


def png_b64(img: np.ndarray) -> str:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return base64.b64encode(buf.tobytes()).decode()


def test_shared_catalogue_starts_with_the_nine_paints_and_teaches_from_a_patch(tmp_path):
    client = client_for(tmp_path)
    first = client.get("/api/paints").json()
    assert len(first["catalogue"]["entries"]) == 9 and not first["saved"] and "Half Dome" in first["untaught"]
    img = np.full((100, 100, 3), (112, 116, 124), np.uint8)
    img[:10, :10] = 255                                                       # glare in the corner is ignored
    body = {"image_b64": png_b64(img), "box": [0, 0, 60, 60], "name": "Half Dome"}
    taught = client.post("/api/paints/teach", json=body)
    assert taught.status_code == 200, taught.text
    hd = next(e for e in taught.json()["catalogue"]["entries"] if e["name"] == "Half Dome")
    assert hd["taught"] and hd["code"] == "A9E" and (tmp_path / "paints" / "catalogue.json").is_file()
    near = client.post("/api/paints/measure", json={"image_b64": png_b64(img), "box": [20, 20, 90, 90]}).json()
    assert near["nearest"][0]["name"] == "Half Dome" and near["nearest"][0]["within_tolerance"]
    assert client.get("/api/paints").json()["saved"]


def test_catalogue_edits_are_validated_and_need_an_engineer(tmp_path):
    client = client_for(tmp_path)
    bad = client.put("/api/paints", json={"entries": [{"name": "A"}]})
    assert bad.status_code == 409 and "invalid" in bad.text
    good = client.put("/api/paints", json={"entries": [{"name": "Bare plastic", "kind": "substrate",
                                                         "refs": [[30, 0, 0]]}]})
    assert good.status_code == 200 and client.get("/api/paints").json()["catalogue"]["entries"][0]["kind"] == \
        "substrate"
    blown = client.post("/api/paints/measure", json={"image_b64": png_b64(np.full((50, 50, 3), 255, np.uint8)),
                                                     "box": [0, 0, 50, 50]})
    assert blown.status_code == 409 and "usable pixels" in blown.text
    operator = client_for(tmp_path, role="operator")
    refused = operator.put("/api/paints", json={"entries": []})
    assert refused.status_code == 409 and "cannot do this" in refused.text                 # ServiceError forbidden
    assert client.get("/api/paints").json()["catalogue"]["entries"][0]["name"] == "Bare plastic"
