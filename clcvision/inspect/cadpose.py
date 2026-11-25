"""The part's 3D pose on a capture, kept as a capture artifact (lane SPEED3, 2026-11-25).

Identify (Inspect page and the automatic program wizard) and the 3D drawing compare all line the CAD model up with
the same picture. The first one to do it stores the poses it found ({part number: pose}) as the capture artifact
'cad-pose'; the next one starts from that pose and only refines it (cad.register with a hint) instead of searching
every view again. The artifact is a cache: a pose that does not fit (another drawing, another picture size) is
ignored and the full search runs.

    {"version": 1, "image_size": [w, h], "poses": {part number: {"pose": {rvec, tvec, f}, "source": str,
     "iou": float | None}}}
"""
from __future__ import annotations

from typing import Any

ARTIFACT = "cad-pose"


def _pose_dict(v: Any) -> dict[str, Any] | None:
    if isinstance(v, dict) and all(k in v for k in ("rvec", "tvec", "f")):
        try:
            return {"rvec": [float(x) for x in v["rvec"]][:3], "tvec": [float(x) for x in v["tvec"]][:3],
                    "f": float(v["f"])}
        except (TypeError, ValueError):
            return None
    return None


def from_auto_identify(res: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Poses of the automatic program's identify (inspect.autoroute.identify): the chosen part and its twin."""
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(res, dict):
        return out
    for a in res.get("alternatives") or []:
        p = _pose_dict(a.get("pose")) if isinstance(a, dict) else None
        if p and a.get("part_number"):
            out[str(a["part_number"])] = {"pose": p, "source": "the pose Identify found", "iou": a.get("iou")}
    p = _pose_dict(res.get("pose"))
    if p and res.get("part_number") and str(res["part_number"]) not in out:
        out[str(res["part_number"])] = {"pose": p, "source": "the pose Identify found", "iou": res.get("iou")}
    return out


def from_inspect_identify(res: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Poses of the Inspect page's identify (inspect.identify: cad_registration.candidates)."""
    out: dict[str, dict[str, Any]] = {}
    reg = res.get("cad_registration") if isinstance(res, dict) else None
    cands = reg.get("candidates") if isinstance(reg, dict) else None
    for pn, c in (cands or {}).items():
        p = _pose_dict(c.get("pose")) if isinstance(c, dict) else None
        if p:
            out[str(pn)] = {"pose": p, "source": "the pose Identify found", "iou": c.get("iou")}
    return out


def from_compare(rep: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Poses of a 3D drawing compare (inspect.drawing.cad3d.compare_cad: transform.candidates)."""
    out: dict[str, dict[str, Any]] = {}
    tr = rep.get("transform") if isinstance(rep, dict) else None
    for c in (tr or {}).get("candidates") or []:
        p = _pose_dict(c.get("pose")) if isinstance(c, dict) else None
        if p and c.get("part_number"):
            out[str(c["part_number"])] = {"pose": p, "source": "the pose an earlier compare found",
                                          "iou": c.get("iou")}
    return out


def load(store: Any, cid: str, size: tuple[int, int] | list[int] | None = None) -> dict[str, dict[str, Any]]:
    """{part number: {"pose", "source", "iou"}} stored on capture 'cid' ({} when none / another picture size)."""
    try:
        doc = store.load_json(cid, ARTIFACT)
    except Exception:  # noqa: BLE001 - a missing or broken cache is no pose
        return {}
    if not isinstance(doc, dict) or not isinstance(doc.get("poses"), dict):
        return {}
    if size is not None and doc.get("image_size") and [int(v) for v in doc["image_size"]] != [int(v) for v in size]:
        return {}
    return {str(k): v for k, v in doc["poses"].items() if isinstance(v, dict) and _pose_dict(v.get("pose"))}


def save(store: Any, cid: str, poses: dict[str, dict[str, Any]], size: tuple[int, int] | list[int]) -> None:
    """Merge 'poses' into the capture's artifact (newer poses replace older ones of the same part number)."""
    if not poses:
        return
    try:
        old = load(store, cid, size)
        old.update(poses)
        store.save_json(cid, ARTIFACT, {"version": 1, "image_size": [int(v) for v in size], "poses": old})
    except Exception:  # noqa: BLE001,S110 - the pose cache must never fail the job that found the pose
        pass
