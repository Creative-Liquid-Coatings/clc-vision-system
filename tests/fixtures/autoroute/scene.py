"""A PTZ simulator scene with the quarter fascia (the station's CAD fixture, RH + its generated LH twin) lying in a
known pose on a table, rendered from the drawing (lane AUTO, 2026-11-25).

The part is rendered from the CAD mesh with simple lighting (black paint), silver clip retainers sit on the clip
towers, the mounting holes are see-through (the lighter table shows through), and a white label with the hand, the
part number and a Data Matrix code lies on the part. Variants remove a clip or block a hole, for NG tests.

    scene, truth = fascia_scene(variant="good" | "no-clip:clip_1" | "blocked:mount_hole_3", hand="RH" | "LH")
    driver = PtzSimDriver(scene=scene, width=1280, height=720, time_scale=8)

truth: {"part_number", "hand", "side", "home": {pan, tilt, zoom}, "sites": {id: {"kind", "az", "el", "visible",
"px_per_mm"}}, "label": {"az", "el", "text", "code"}, "pose_world": {...}}. World = the simulator's az/el frame.
"""
from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import zxingcpp

from clcvision.cad.model import CadLibrary
from clcvision.cad.render import CameraPose, camera_points
from clcvision.inspect import auto_cad
from clcvision.ptz.geometry import RAD, Grid, View, rot, view_maps_into_grid
from clcvision.ptz.sim import PtzScene
from clcvision.testing.cad import LH, RH, make_library

# the original app's clip tower sites (drawing mm) for the RH part; the generated LH twin mirrors model y
SITES_RH = {"clip_1": [161.34, -96.51, -6.53], "clip_2": [166.15, -97.3, 128.19]}
HOME = {"pan": 0.0, "tilt": -30.0, "zoom": 0.0}
DISTANCE_MM = 1250.0
LABEL_TEXT = {"RH": ("RH MIDNIGHT", RH), "LH": ("LH MIDNIGHT", LH)}

_LIB: dict[str, Path] = {}


def cad_library(folder: Path | None = None) -> Path:
    """The CAD folder (RH fixture + generated LH twin + clip sites); cached per process when no folder is given."""
    if folder is None and "default" in _LIB:
        return _LIB["default"]
    target = Path(folder) if folder is not None else Path(tempfile.mkdtemp(prefix="clcv-autoroute-cad-")) / "cad_models"
    make_library(target)
    lh_sites = {k: [v[0], -v[1], v[2]] for k, v in SITES_RH.items()}
    (target / "cad_feature_sites.json").write_text(json.dumps(
        {"version": 1, "parts": {RH: {"clips": SITES_RH}, LH: {"clips": lh_sites}}}), encoding="utf-8")
    if folder is None:
        _LIB["default"] = target
    return target


def part_pose(model: Any, spin_deg: float = 8.0, side: str = "B", distance_mm: float = DISTANCE_MM) -> CameraPose:
    """Pose of the part in the home camera frame: the chosen side facing the camera, long axis level (+ a spin)."""
    c, n = auto_cad.thin_axis(model)
    bn = auto_cad.b_normal(model)
    if bn is None:
        bn = n
    toward = bn if side == "B" else -bn                 # this model direction must point at the camera (-z)
    v = model.vertices[:: max(1, len(model.vertices) // 20000)] - c
    _, _, vt = np.linalg.svd(v, full_matrices=False)
    long_axis = vt[0] - (vt[0] @ toward) * toward
    long_axis /= np.linalg.norm(long_axis)
    third = np.cross(-toward, long_axis)                 # right-handed: x = long, z = -toward, y = z cross x
    r_model_to_cam = np.stack([long_axis, np.cross(-toward, long_axis) * 0 + np.cross(-toward, long_axis), -toward])
    r_model_to_cam[1] = np.cross(r_model_to_cam[2], r_model_to_cam[0])
    del third
    a = math.radians(spin_deg)
    spin = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1.0]])
    r = spin @ r_model_to_cam
    if np.linalg.det(r) < 0:
        r[1] *= -1.0
    t = -r @ c + np.array([0.0, 0.0, distance_mm])
    rv = cv2.Rodrigues(r)[0].ravel()
    return CameraPose(tuple(float(x) for x in rv), tuple(float(x) for x in t), 1000.0)


def _code(text: str, scale: int) -> np.ndarray:
    b = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.DataMatrix)
    img = np.asarray(b.to_image(scale=scale, add_quiet_zones=False))
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def _label(hand: str, ppm: float) -> np.ndarray:
    """White label 70 x 34 mm at ppm px per mm: hand + MIDNIGHT, part number, Data Matrix."""
    w, h = int(70 * ppm), int(34 * ppm)
    img = np.full((h, w), 236, np.uint8)
    word, pn = LABEL_TEXT[hand]
    fs = 0.055 * ppm
    th = max(1, int(round(0.25 * ppm)))
    cv2.putText(img, word, (int(3 * ppm), int(11 * ppm)), cv2.FONT_HERSHEY_SIMPLEX, fs, 20, th, cv2.LINE_AA)
    cv2.putText(img, "Item # " + pn, (int(3 * ppm), int(21 * ppm)), cv2.FONT_HERSHEY_SIMPLEX, fs * 0.8, 20, th,
                cv2.LINE_AA)
    code = _code(f"26241A{pn}1AW000039", 4)
    side = int(14 * ppm)
    code = cv2.resize(code, (side, side), interpolation=cv2.INTER_NEAREST)
    y0, x0 = int(17 * ppm) + 0, w - side - int(3 * ppm)
    img[y0 - int(16 * ppm) + int(14 * ppm):y0 - int(16 * ppm) + int(14 * ppm) + side, x0:x0 + side] = code
    return img


def fascia_scene(variant: str = "good", *, hand: str = "RH", side: str = "B", ppd: float = 100.0,
                 home: dict[str, float] | None = None, spin_deg: float = 8.0, seed: int = 3,
                 library: Path | None = None) -> tuple[PtzScene, dict[str, Any]]:
    home = dict(home or HOME)
    lib = CadLibrary(library or cad_library())
    model = lib.get(RH if hand == "RH" else LH)
    pose_c = part_pose(model, spin_deg, side)
    rng = np.random.default_rng(seed)
    # virtual pinhole camera looking along the home direction, focal length = the scene's ppd at the centre
    f_v = ppd / RAD
    ext = 0.5 * model.extent_mm / DISTANCE_MM * f_v * 1.9
    vw, vh = int(2 * ext) // 2 * 2, int(1.5 * ext) // 2 * 2
    pose_v = CameraPose(pose_c.rvec, pose_c.tvec, f_v)
    r = auto_cad.shade(model, pose_v, (vw, vh), 1.0)
    # table: warm light grey with a soft grain, the part: black paint with the drawing's shading
    table = 150 + 10 * cv2.resize(rng.standard_normal((vh // 40 + 2, vw // 40 + 2)).astype(np.float32), (vw, vh),
                                   interpolation=cv2.INTER_CUBIC)
    table += 3 * rng.standard_normal((vh, vw)).astype(np.float32)
    img = np.dstack([table * 0.92, table * 0.97, table * 1.02])
    part = 16.0 + 74.0 * r.intensity
    on = r.mask > 0
    for k, tint in enumerate((1.0, 1.0, 1.05)):
        ch = img[..., k]
        ch[on] = part[on] * tint
    truth_sites: dict[str, Any] = {}
    sites = auto_cad.site_points(model)
    pts = np.array([s["point"] for s in sites.values()]).reshape(-1, 3)
    cam = camera_points(pts, pose_v)
    uv = np.c_[f_v * cam[:, 0] / cam[:, 2] + vw / 2.0, f_v * cam[:, 1] / cam[:, 2] + vh / 2.0]
    vis = auto_cad.visible(r, uv, cam[:, 2])
    wr = rot(home["pan"], home["tilt"])
    removed = variant.split(":", 1)[1] if ":" in variant else ""
    for (sid, s), (u, v), z, seen, xyz in zip(sites.items(), uv, cam[:, 2], vis, cam, strict=True):
        ppm = f_v / z
        world = wr @ xyz
        az = math.degrees(math.atan2(world[0], world[2]))
        el = math.degrees(math.atan2(-world[1], math.hypot(world[0], world[2])))
        truth_sites[sid] = {"kind": s["kind"], "az": az, "el": el, "visible": bool(seen),
                            "px_per_mm_scene": ppm, "depth_mm": float(z)}
        if not seen:
            continue
        c = (int(round(u * 4)), int(round(v * 4)))
        if s["kind"] == "clip":
            if variant.startswith("no-clip") and sid == removed:
                cv2.circle(img, c, int(5 * ppm * 4), (24, 24, 26), -1, cv2.LINE_AA, 2)   # empty tower: dark
                continue
            ax = (int(11 * ppm * 4), int(6 * ppm * 4))
            cv2.ellipse(img, c, ax, 20, 0, 360, (205, 208, 212), -1, cv2.LINE_AA, 2)        # silver retainer
            cv2.ellipse(img, c, (int(7 * ppm * 4), int(1.6 * ppm * 4)), 20, 0, 360, (60, 60, 64), -1, cv2.LINE_AA, 2)
            cv2.ellipse(img, c, ax, 20, 0, 360, (120, 122, 126), max(1, int(0.8 * ppm)), cv2.LINE_AA, 2)
        else:
            rad = int(s["radius_mm"] * ppm * 4)
            if variant.startswith("blocked") and sid == removed:
                cv2.circle(img, c, rad, (40, 40, 44), -1, cv2.LINE_AA, 2)                  # flash / plug: part colour
                continue
            cv2.circle(img, c, rad, (128, 134, 140), -1, cv2.LINE_AA, 2)                    # see-through: the table
            cv2.circle(img, c, rad, (14, 14, 16), max(1, int(0.9 * ppm)), cv2.LINE_AA, 2)    # dark rim
    # the label: on the flattest open area of the part, away from the sites
    dist = cv2.distanceTransform((r.mask > 0).astype(np.uint8), cv2.DIST_L2, 5)
    for (u, v), seen in zip(uv, vis, strict=True):
        if seen:
            cv2.circle(dist, (int(u), int(v)), int(60 * f_v / DISTANCE_MM), 0, -1)
    _, _, _, (lx, ly) = cv2.minMaxLoc(dist)
    lppm = f_v / DISTANCE_MM
    lab = _label(hand, lppm)
    lh_, lw_ = lab.shape
    ang = math.degrees(math.atan2(*(np.subtract(uv[1], uv[0])[::-1]))) if len(uv) > 1 else 0.0
    ang = ((ang + 90) % 180) - 90
    mat = cv2.getRotationMatrix2D((lw_ / 2, lh_ / 2), -ang * 0 + spin_deg * -1.0, 1.0)
    mat[:, 2] += [lx - lw_ / 2, ly - lh_ / 2]
    warped = cv2.warpAffine(lab, mat, (vw, vh), flags=cv2.INTER_LINEAR, borderValue=0)
    lmask = cv2.warpAffine(np.full_like(lab, 255), mat, (vw, vh), flags=cv2.INTER_NEAREST, borderValue=0) > 0
    for k in range(3):
        img[..., k][lmask] = warped[lmask]
    img = np.clip(img, 0, 255).astype(np.uint8)
    # place the virtual picture into an equirectangular work grid round the home direction
    view = View(vw, vh, f_v, home["pan"], home["tilt"])
    az, el = view.outline(16)
    grid = Grid.around(float(np.min(az)) - 0.5, float(np.max(az)) + 0.5, float(np.min(el)) - 0.5,
                       float(np.max(el)) + 0.5, ppd)
    mx, my = view_maps_into_grid(view, grid, 0, 0, grid.width, grid.height, 8)
    tmean = tuple(float(x) for x in np.median(img[:40].reshape(-1, 3), axis=0))
    work = cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=tmean)
    # the rest of the world is the same table (coarse), so the overview sees table round the part, no edges
    rgrid = Grid.around(-180.0, 180.0, -90.0, 90.0, 8.0)
    room = np.empty((rgrid.height, rgrid.width, 3), np.float32)
    room[:] = tmean
    room += 2.5 * rng.standard_normal((rgrid.height, rgrid.width, 1)).astype(np.float32)
    room = np.clip(room, 0, 255).astype(np.uint8)
    lx_w, ly_w = view.to_angles(lx, ly)
    pose_world_r = wr @ pose_c.rotation()
    truth = {"part_number": model.part_number, "hand": model.hand, "side": side, "home": home,
             "variant": variant, "sites": truth_sites,
             "label": {"az": float(lx_w), "el": float(ly_w), "text": LABEL_TEXT[hand][0], "part_number": model.part_number},
             "pose_world": {"R": pose_world_r.tolist(), "t": (wr @ np.asarray(pose_c.tvec)).tolist()},
             "pose_home": pose_c.to_dict(), "virtual": {"width": vw, "height": vh, "f": f_v}}
    return PtzScene(work=work, grid=grid, room=room, room_grid=rgrid, features={"truth": truth}), truth


def overview_truth_px(truth: dict[str, Any], view: View) -> dict[str, tuple[float, float]]:
    """Where each site (and the label) appears in a picture of 'view' (the simulator's physical view)."""
    out = {}
    for sid, s in truth["sites"].items():
        x, y, _ = view.to_pixels(s["az"], s["el"])
        out[sid] = (float(x), float(y))
    x, y, _ = view.to_pixels(truth["label"]["az"], truth["label"]["el"])
    out["label"] = (float(x), float(y))
    return out
