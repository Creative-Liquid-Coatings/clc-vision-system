"""Orientation proof from mounting-hole geometry, independent of the CAD outline score."""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError

from ..inspect.auto_holes import HOLE_MIN_SCORE, hole_score_map
from ..model.geometry import Pose2D

ORIENTATION_REASON = 23
QUALIFICATION_CHALLENGES = {"opposite_hand": "Opposite hand", "wrong_orientation": "Wrong orientation"}
MIN_HOLES = 3
MAX_HOLES = 8
MIN_RADIUS_PX = 3.0
RIVAL_MARGIN = 0.15
# Rotation/reflection challenges in the taught camera plane, not additional allowed fixture transforms.
RIVALS = ((-1, 1), (1, -1), (-1, -1))



class _Landmark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    xy: tuple[FiniteFloat, FiniteFloat]
    radius: FiniteFloat = Field(gt=0)


class _Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    landmarks: list[_Landmark] = Field(min_length=MIN_HOLES, max_length=MAX_HOLES)
    span: FiniteFloat = Field(gt=0)


def valid(reference: Any) -> bool:
    try:
        data = _Reference.model_validate(reference)
    except ValidationError:
        return False
    points = np.asarray([site.xy for site in data.landmarks])
    radii_ok = all(0.001 * data.span <= site.radius <= 0.12 * data.span for site in data.landmarks)
    ids = {site.id for site in data.landmarks}
    separated = all(math.dist(a, b) >= 0.049 * data.span for i, a in enumerate(points) for b in points[:i])
    return radii_ok and len(ids) == len(points) and separated and _spread(points, data.span)

def _score_window(gray: np.ndarray, x: float, y: float, radius: float, search: int) -> np.ndarray:
    """Opening score at each permitted centre offset; never score clipped or flat windows."""
    side = 2 * search + 1
    scores = np.zeros((side, side), np.float32)
    if not 2.5 <= radius <= 42.0:
        return scores
    x, y = round(x), round(y)
    pad = math.ceil(2 * radius) + 1
    h, w = gray.shape
    x0, x1 = max(pad, x - search), min(w - pad, x + search + 1)
    y0, y1 = max(pad, y - search), min(h - pad, y + search + 1)
    if x1 <= x0 or y1 <= y0:
        return scores
    crop = gray[y0 - pad:y1 + pad, x0 - pad:x1 + pad]
    score = hole_score_map(cv2.GaussianBlur(crop, (3, 3), 0.65), radius)
    scores[y0 - y + search:y1 - y + search, x0 - x + search:x1 - x + search] = score[pad:-pad, pad:-pad]
    return scores


def _spread(points: np.ndarray, span: float) -> bool:
    if len(points) < MIN_HOLES:
        return False
    axes = np.linalg.svd(points - points.mean(axis=0), compute_uv=False) / math.sqrt(len(points))
    return axes[0] >= 0.10 * span and axes[1] >= 0.025 * span


def teach(gray: np.ndarray, pose: Pose2D, sites: list[dict[str, Any]], span: float) -> dict[str, Any]:
    """Find resolved, separated CAD hole sites on the reference frame and store them in fixture units."""
    landmarks: list[dict[str, Any]] = []
    centres: list[tuple[float, float]] = []
    for site in sites:
        if site["kind"] != "hole" or not site.get("visible", True):
            continue
        radius = site["radius_mm"] * site["px_per_mm"]
        if not MIN_RADIUS_PX <= radius <= 35.0:
            continue
        x, y = site["x"], site["y"]
        search = min(32, max(6, round(2 * radius)))
        scores = _score_window(gray, x, y, radius, search)
        # Prefer the CAD prediction when several spots are similarly hole-like.
        grid = np.arange(-search, search + 1)
        distance = np.hypot(grid[:, None], grid[None, :])
        j, i = np.unravel_index(np.argmax(scores / (1.0 + distance / search)), scores.shape)
        centre = (round(x) + int(i) - search, round(y) + int(j) - search)
        if scores[j, i] < HOLE_MIN_SCORE or any(math.dist(centre, p) < 0.05 * span for p in centres):
            continue
        centres.append(centre)
        position = pose.inverse_apply(np.asarray([centre], np.float64))[0]
        landmarks.append({"id": site["id"], "xy": position.tolist(), "radius": radius / pose.scale})
        if len(landmarks) >= MAX_HOLES:
            break
    if not _spread(np.asarray(centres), span):
        landmarks = []
    return {"landmarks": landmarks, "span": span / pose.scale}


def fit(gray: np.ndarray, pose: Pose2D, reference: dict[str, Any],
        axes: tuple[int, int] = (1, 1)) -> tuple[float, tuple[int, int], np.ndarray, np.ndarray]:
    """Fit one shared translation; a good match cannot slide each window onto an unrelated hole."""
    sites = reference["landmarks"]
    span = reference["span"] * pose.scale
    window = min(22, max(5, round(0.02 * span)))
    points = pose.apply(np.asarray([site["xy"] for site in sites], np.float64) * axes)
    scores = np.stack([_score_window(gray, x, y, site["radius"] * pose.scale, window)
                       for site, (x, y) in zip(sites, points, strict=True)])
    needed = max(MIN_HOLES, len(sites) - 1)
    consensus = np.sort(scores, axis=0)[-needed]
    # Examine every tied-strength neighbourhood in descending consensus order until it has usable geometry.
    for index in np.argsort(-consensus.ravel(), kind="stable"):
        j, i = np.unravel_index(index, consensus.shape)
        if consensus[j, i] < HOLE_MIN_SCORE:
            break
        hits = scores[:, j, i]
        if _spread(points[hits >= HOLE_MIN_SCORE], span):
            offset = (int(i) - window, int(j) - window)
            return float(consensus[j, i]), offset, points + offset, hits
    return 0.0, (0, 0), points, scores[:, window, window]


def select(gray: np.ndarray, poses: list[Pose2D], reference: dict[str, Any]
           ) -> tuple[int, float, float, tuple[int, int], np.ndarray, np.ndarray] | None:
    """Best positive pose and score of its strongest incompatible rival."""
    if not poses:
        return None
    fits = [fit(gray, p, reference) for p in poses]
    index = max(range(len(poses)), key=lambda i: fits[i][0])
    score, offset, points, hits = fits[index]
    rival = 0.0
    if score:
        for i, (other_score, _, other_points, _) in enumerate(fits):
            if i != index and np.max(np.linalg.norm(points - other_points, axis=1)) > 5:
                rival = max(rival, other_score)
        rival = max(rival, *(fit(gray, poses[index], reference, axes)[0] for axes in RIVALS))
    return index, score, rival, offset, points, hits
