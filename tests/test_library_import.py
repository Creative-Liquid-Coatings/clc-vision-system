import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision.importer.legacy import import_images, import_recipes, legacy_program
from clcvision.library import ImageLibraryImpl
from clcvision.runtime.services import ServiceError


def _png(color=(10, 200, 30)) -> bytes:
    img = np.zeros((40, 60, 3), np.uint8)
    img[:] = color
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def test_add_label_and_stable_ids(tmp_path: Path):
    lib = ImageLibraryImpl(tmp_path / "library")
    m = lib.add(_png(), "part one.png", "uploads", label="ok", user="casey")
    assert m["label"] == "ok" and m["collection"] == "uploads"
    assert lib.get(m["id"])["width"] == 60
    assert lib.load(m["id"]).shape == (40, 60, 3)
    lib2 = ImageLibraryImpl(tmp_path / "library")           # ids survive a restart
    assert lib2.get(m["id"])["label"] == "ok"
    lib2.set_label(m["id"], "ng", "casey")
    assert lib.get(m["id"])["label"] == "ng"
    assert lib.collections()[0]["ng"] == 1


def test_rejects_non_images_and_bad_labels(tmp_path: Path):
    lib = ImageLibraryImpl(tmp_path / "library")
    with pytest.raises(ServiceError):
        lib.add(b"not an image", "x.png", "uploads")
    m = lib.add(_png(), "a.png", "uploads")
    with pytest.raises(ServiceError):
        lib.set_label(m["id"], "maybe", "casey")
    with pytest.raises(ServiceError):
        lib.get("does-not-exist")


def test_legacy_import_keeps_labels_empty_and_metadata(tmp_path: Path):
    export = tmp_path / "export"
    (export / "images" / "good").mkdir(parents=True)
    (export / "images" / "_clip_evidence" / "abc").mkdir(parents=True)
    (export / "api").mkdir()
    cid = "0123456789abcdef0123456789abcdef"
    (export / "images" / "good" / f"20261108_x_{cid}.jpg").write_bytes(_png())
    (export / "images" / "_clip_evidence" / "abc" / "clip.png").write_bytes(_png())
    (export / "api" / "captures.json").write_text(json.dumps([
        {"capture_id": cid, "classification": "good", "part_number": "PT1", "review": {"note": "looks fine"}}]))
    lib = ImageLibraryImpl(tmp_path / "library")
    rep = import_images(export, lib)
    assert rep["collections"]["legacy-good"]["copied"] == 1
    assert rep["collections"]["legacy-clip-evidence"]["copied"] == 1
    item = lib.list("legacy-good")[0]
    assert item["label"] == ""                       # legacy verdicts are not ground truth
    assert item["legacy"]["verdict"] == "good" and item["legacy"]["note"] == "looks fine"
    rep2 = import_images(export, lib)                # idempotent
    assert rep2["collections"]["legacy-good"]["already_present"] == 1


def test_legacy_program_is_a_draft_without_auto_approval():
    p = legacy_program({"name": "Fender LH", "linked_part_number": "PT01356768", "approved_by": "new-part-form",
                        "required_visual_checks": ["clip_1", "clip_2", "approved_color"], "program_number": 32,
                        "lifecycle_status": "approved", "live_resolution_width": 1920, "live_resolution_height": 1080})
    assert p.state == "draft" and p.approved_by is None
    assert [t.id for t in p.tools] == ["image_quality", "locator", "clip_1", "clip_2", "approved_color"]
    assert all(t.fixture == "locator" for t in p.tools if t.id.startswith("clip"))
    assert "NOT carried over" in p.notes
