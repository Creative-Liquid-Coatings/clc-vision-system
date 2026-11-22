"""Taught CAD views as stored in program resources, and their prepared run-time outline models.

resources["cad"] = {"library": "<folder>" (optional), "part_numbers": ["PT01356768", "PT01356769"],
                    "pose_hints": {"<part>": {"rvec": [..], "tvec": [..], "f": ..}} (optional, e.g. from Neo)}
resources["cad_views"][<tool id>] = {
    "image_size": [w, h], "px_per_mm": float,
    "views": [{"part_number", "hand", "pose": {rvec, tvec, f}, "outline": [[x, y], ...] (master px),
               "ref": [x, y] (fixture origin = outline centroid, master px), "holes": [[x, y], ...]}],
    "hint": {"x", "y", "angle_deg", "scale"} | None }      # where the OK parts were found (taught pose hint)

Everything is plain numbers so the program signature covers it; prepared models are cached by content digest.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from ..tools.resources import LruCache, digest
from .match2d import OutlineModel, build_outline_model
from .model import CadLibrary

_PREPARED = LruCache(16)


def library(resources: dict[str, Any]) -> CadLibrary:
    cfg = resources.get("cad") if isinstance(resources.get("cad"), dict) else {}
    return CadLibrary(cfg.get("library") or None)


def configured_parts(resources: dict[str, Any]) -> list[str]:
    cfg = resources.get("cad") if isinstance(resources.get("cad"), dict) else {}
    parts = cfg.get("part_numbers") or []
    return [str(p) for p in parts if isinstance(p, str)]


def _points(value: Any, what: str, minimum: int = 0) -> np.ndarray:
    arr = np.asarray(value, np.float64)
    if arr.ndim != 2 or arr.shape[1] != 2 or len(arr) < minimum or not np.isfinite(arr).all():
        raise ValueError(f"{what} must be a list of [x, y] numbers")
    return arr


def view_entry(resources: dict[str, Any], tool_id: str) -> dict[str, Any]:
    """Validated resources["cad_views"][tool_id]; ValueError when missing or malformed."""
    entry = (resources.get("cad_views") or {}).get(tool_id)
    if not isinstance(entry, dict) or not entry.get("views"):
        raise ValueError("no taught CAD view")
    ppm = float(entry.get("px_per_mm") or 0)
    if not math.isfinite(ppm) or ppm <= 0:
        raise ValueError("taught CAD view has no valid px_per_mm")
    for v in entry["views"]:
        if not isinstance(v, dict) or not isinstance(v.get("part_number"), str):
            raise ValueError("taught CAD view without a part number")  # noqa: TRY004
        _points(v.get("outline"), "outline", 8)
        _points([v.get("ref")], "ref", 1)
    return entry


def outline_models(entry: dict[str, Any], parts: list[str] | None = None) -> list[OutlineModel]:
    views = [v for v in entry["views"] if not parts or v["part_number"] in parts]
    key = digest("cadviews", [(v["part_number"], v["outline"], v["ref"]) for v in views])

    def build() -> list[OutlineModel]:
        return [build_outline_model(f"{v['part_number']}", v["part_number"], str(v.get("hand") or ""),
                                    np.asarray(v["outline"], np.float64), v["ref"]) for v in views]

    return _PREPARED.get_or_create(key, build)


def view_for(entry: dict[str, Any], part_number: str) -> dict[str, Any] | None:
    return next((v for v in entry["views"] if v["part_number"] == part_number), None)


def outline_in_image(view: dict[str, Any], entry: dict[str, Any], pose: Any) -> np.ndarray:
    """The view's outline placed by a fixture pose (Pose2D, part mm -> image px)."""
    rel = (np.asarray(view["outline"], np.float64) - np.asarray(view["ref"], np.float64)) / float(entry["px_per_mm"])
    return pose.apply(rel)


def points_in_image(points: Any, view: dict[str, Any], entry: dict[str, Any], pose: Any) -> np.ndarray:
    if not points:
        return np.zeros((0, 2))
    rel = (np.asarray(points, np.float64).reshape(-1, 2) - np.asarray(view["ref"], np.float64)) / float(entry["px_per_mm"])
    return pose.apply(rel)
