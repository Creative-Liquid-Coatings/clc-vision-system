"""Shared paint catalogue of the station (lane PAINT-OCR, 2026-11-21).

The station keeps one editable catalogue file (data dir: paints/catalogue.json; the original station's nine paints as
untaught swatches until it is first saved). Programs do not read it at run time: Studio copies it into a program's
resources["paints"], so an approved program is frozen with the catalogue it was approved with and editing the shared
file can never change a released inspection silently.

GET  /api/paints            the shared catalogue
PUT  /api/paints            replace it (engineer; validated)
POST /api/paints/measure    L*a*b* of a patch of an uploaded image and the nearest catalogue paints (no change)
POST /api/paints/teach      measure a patch and teach it into an entry (engineer)
"""
from __future__ import annotations

import base64
import json
import os
from typing import Any

import cv2
import numpy as np
from fastapi import APIRouter, Request
from pydantic import BaseModel

from ...runtime.services import ServiceError
from ...tools.paint import (
    catalogue_json,
    default_catalogue,
    measure_patch,
    parse_catalogue,
    rank,
    teach_entry,
)
from ..deps import get_ctx
from ._common import clean_text, require_at_least

router = APIRouter(prefix="/api/paints", tags=["paints"])
MAX_IMAGE_BYTES = 32 * 1024 * 1024


class PatchBody(BaseModel):
    image_b64: str
    box: list[float]
    white_box: list[float] | None = None
    white_lab: list[float] | None = None


class TeachBody(PatchBody):
    name: str
    code: str = ""
    kind: str = "paint"
    append: bool = False


def _path(request: Request):
    return get_ctx(request).settings.path("paints", "catalogue.json")


def load_shared(request: Request) -> list:
    path = _path(request)
    if not path.is_file():
        return default_catalogue()
    try:
        return parse_catalogue(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise ServiceError("paint_catalogue_unreadable", f"The station paint catalogue cannot be read: {exc}",
                           "Restore paints/catalogue.json from a backup or save a new catalogue.") from exc


def save_shared(request: Request, entries: list) -> dict[str, Any]:
    path = _path(request)
    data = catalogue_json(entries)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return data


def _image(body: PatchBody) -> np.ndarray:
    try:
        raw = base64.b64decode(body.image_b64, validate=True)
    except ValueError as exc:
        raise ServiceError("bad_image", "image_b64 is not base64.", "Send the PNG or JPEG bytes base64-encoded.") from exc
    if len(raw) > MAX_IMAGE_BYTES:
        raise ServiceError("too_large", "The image is larger than 32 MB.", "Send a smaller image.")
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ServiceError("bad_image", "The image cannot be decoded.", "Send a PNG or JPEG.")
    return img


def _measure(body: PatchBody) -> dict[str, Any]:
    for name, box in (("box", body.box), ("white_box", body.white_box)):
        if box is not None and len(box) != 4:
            raise ServiceError("bad_box", f"{name} must be [x0, y0, x1, y1] in pixels.", "Draw the patch again.")
    try:
        return measure_patch(_image(body), tuple(body.box), tuple(body.white_box) if body.white_box else None,
                             body.white_lab)
    except ValueError as exc:
        raise ServiceError("patch_unmeasurable", str(exc), "Move the patch onto clear paint or reduce glare.") from exc


@router.get("")
def get_catalogue(request: Request) -> dict[str, Any]:
    entries = load_shared(request)
    return {"catalogue": catalogue_json(entries), "saved": _path(request).is_file(),
            "untaught": [e.name for e in entries if e.kind == "paint" and not e.taught]}


@router.put("")
def put_catalogue(body: dict[str, Any], request: Request) -> dict[str, Any]:
    require_at_least(request, "engineer")
    try:
        entries = parse_catalogue(body.get("catalogue", body))
    except ValueError as exc:
        raise ServiceError("bad_paint_catalogue", f"The paint catalogue is invalid: {exc}", "Correct the entry.") from exc
    return {"catalogue": save_shared(request, entries)}


@router.post("/measure")
def measure(body: PatchBody, request: Request) -> dict[str, Any]:
    m = _measure(body)
    entries = load_shared(request)
    ranked = rank(np.asarray(m["lab"]), entries)[:3]
    return {**m, "nearest": [{"name": r.entry.name, "code": r.entry.code, "kind": r.entry.kind,
                              "de": round(r.de, 3), "within_tolerance": r.de <= r.entry.tolerance} for r in ranked]}


@router.post("/teach")
def teach(body: TeachBody, request: Request) -> dict[str, Any]:
    require_at_least(request, "engineer")
    name = clean_text(body.name, "name", max_len=60, required=True)
    m = _measure(body)
    try:
        entries, report = teach_entry(load_shared(request), name, np.asarray([m["lab"]]), body.code, body.kind,
                                      append=body.append, source="taught from a measured patch (web)")
    except ValueError as exc:
        raise ServiceError("paint_teach_refused", str(exc), "Check the name, kind and patch.") from exc
    return {"measured": m, "report": report, "catalogue": save_shared(request, entries)}
