"""Virtual cameras: image-folder replay and the SIM-CAM-01 simulation camera.

Why: programs must be taught, verified and demonstrated without production hardware, and regression runs must
be exactly repeatable. Both drivers have WEAK identity and production_allowed False, and every frame they
deliver is FrameStatus.NON_PRODUCTION, so the station can never pass a real part on a replayed or simulated
image (lane 06 section 4.1: replay drivers "may never produce PASS").

* ReplayDriver ("replay"): one virtual camera per sub-folder of <data_dir>/replay/<name>/ holding png/jpg/bmp
  files. Serial "RPL-<name>". Frames cycle through the files in case-insensitive name order; the folder is
  re-scanned at every wrap so images dropped in while running are picked up.
* SyntheticDriver ("synthetic"): one camera "SIM-CAM-01" rendering clcvision.acquisition.synthetic.render_part.
  Frame n (1-based) shows seed base_seed + n; every 5th frame carries a defect, cycling through DEFECTS in order
  (frame 5 missing_clip, 10 wrong_colour, ... 35 scratch, 40 missing_clip again). The schedule depends only on
  the frame counter of the handle, so a fresh handle always replays the same sequence.

Both handles accept queue(...) to force the next frame(s): an image path, an ndarray or (synthetic only)
render_part keyword arguments. apply_profile() records the requested features; the read-back equals the
request and the hash is CameraProfile.settings_sha256(). The simulation camera also models the exposure chain
(ExposureTime relative to 10000 us, Gain in dB) and PixelFormat Mono8 so profile changes visibly affect images.
"""
from __future__ import annotations

import copy
import math
import threading
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .. import __version__
from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import (CameraNotFoundError, failed_frame, list_image_files, normalise_image, read_image_file)
from .synthetic import DEFAULT_SIZE, DEFECTS, PX_PER_MM, render_part_with_truth

REPLAY_PREFIX = "RPL-"
SIM_SERIAL = "SIM-CAM-01"
NOMINAL_EXPOSURE_US = 10000.0
_RENDER_KEYS = frozenset({"seed", "defect", "colour", "shift_mm", "angle_deg", "blur"})


def scheduled_defect(frame_id: int, every: int = 5) -> str | None:
    """Defect shown by the simulation camera on 1-based frame frame_id (None = good part)."""
    if every <= 0 or frame_id <= 0 or frame_id % every:
        return None
    return DEFECTS[(frame_id // every - 1) % len(DEFECTS)]


class _VirtualHandle:
    """Shared behaviour of the virtual cameras: frame counter, queue, profile record, close."""

    def __init__(self, identity: CameraIdentity) -> None:
        self.identity = identity
        self._lock = threading.Lock()
        self._closed = False
        self._frame_id = 0
        self._queue: deque[tuple[str, Any]] = deque()
        self._applied: AppliedSettings | None = None

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def applied(self) -> AppliedSettings | None:
        """Result of the last apply_profile() call (None before the first one)."""
        return self._applied

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        """Record the profile. Nothing physical can disagree, so read-back = requested."""
        self._validate_profile(profile.features)
        applied = AppliedSettings(requested=copy.deepcopy(profile.features), read_back=copy.deepcopy(profile.features),
                                  mismatches={}, settings_sha256=profile.settings_sha256())
        with self._lock:
            self._check_open()
            self._applied = applied
        return applied

    def queue(self, item: str | Path | np.ndarray | Mapping[str, Any] | None = None, /, **kwargs: Any) -> None:
        """Force the next frame: a file path, an image array, or render arguments (synthetic camera only).

        Items are served first-in first-out before the regular sequence continues. Bad items are rejected
        here, not at grab time, so a test or challenge run fails at the line that queued them.
        """
        if item is not None and kwargs:
            raise TypeError("pass either one item or keyword arguments, not both")
        if item is None and not kwargs:
            raise TypeError("nothing to queue")
        entry = self._prepare(item if item is not None else kwargs)
        with self._lock:
            self._check_open()
            self._queue.append(entry)

    def grab(self, timeout_ms: int = 1000) -> Frame:
        """Next frame (queued item first). Per-frame problems come back as INCOMPLETE frames, never raise."""
        with self._lock:
            self._check_open()
            self._frame_id += 1
            frame_id = self._frame_id
            entry = self._queue.popleft() if self._queue else None
            settings_hash = self._applied.settings_sha256 if self._applied else None
            if entry is None:
                return self._next_frame(frame_id, settings_hash)
            return self._queued_frame(frame_id, entry, settings_hash)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._queue.clear()

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")

    def _validate_profile(self, features: Mapping[str, Any]) -> None:
        """Hook for subclasses that interpret features."""

    def _prepare(self, item: Any) -> tuple[str, Any]:
        if isinstance(item, (str, Path)):
            path = Path(item)
            if not path.is_file():
                raise FileNotFoundError(f"cannot queue {path}: no such file")
            return "path", path
        if isinstance(item, np.ndarray):
            return "array", normalise_image(item.copy())
        if isinstance(item, Mapping):
            return self._prepare_mapping(item)
        raise TypeError(f"cannot queue {type(item).__name__}")

    def _prepare_mapping(self, item: Mapping[str, Any]) -> tuple[str, Any]:
        raise TypeError(f"{self.identity.driver_id} cameras accept a path or an image array")

    def _queued_frame(self, frame_id: int, entry: tuple[str, Any], settings_hash: str | None) -> Frame:
        kind, value = entry
        if kind == "path":
            try:
                image = read_image_file(value)
            except (OSError, ValueError) as exc:
                return failed_frame(self.identity.serial, FrameStatus.INCOMPLETE, f"cannot read {value}: {exc}",
                                    frame_id=frame_id, code="replay-read", settings_hash=settings_hash,
                                    source=str(value), queued=True)
            return self._frame(frame_id, image, settings_hash, {"source": str(value), "defect": None, "queued": True})
        if kind == "array":
            return self._frame(frame_id, value.copy(), settings_hash,
                               {"source": "queued-array", "defect": None, "queued": True})
        return self._render_frame(frame_id, value, settings_hash, queued=True)

    def _next_frame(self, frame_id: int, settings_hash: str | None) -> Frame:
        raise NotImplementedError

    def _render_frame(self, frame_id: int, kwargs: dict[str, Any], settings_hash: str | None, *,
                      queued: bool) -> Frame:
        raise TypeError("this camera does not render images")

    def _frame(self, frame_id: int, image: np.ndarray, settings_hash: str | None, meta: dict[str, Any]) -> Frame:
        return Frame(image=image, frame_id=frame_id, timestamp_ns=time.time_ns(), camera_serial=self.identity.serial,
                     status=FrameStatus.NON_PRODUCTION, settings_hash=settings_hash, meta=meta)


class ReplayHandle(_VirtualHandle):
    """Cycles through the image files of one replay folder."""

    def __init__(self, identity: CameraIdentity, folder: Path) -> None:
        super().__init__(identity)
        self._folder = folder
        self._files = list_image_files(folder)
        self._pos = 0

    @property
    def folder(self) -> Path:
        return self._folder

    def _next_frame(self, frame_id: int, settings_hash: str | None) -> Frame:
        if not self._files:
            self._files = list_image_files(self._folder)
        if not self._files:
            return failed_frame(self.identity.serial, FrameStatus.INCOMPLETE, f"replay folder {self._folder} is empty",
                                frame_id=frame_id, code="replay-empty", settings_hash=settings_hash,
                                source=str(self._folder))
        index = self._pos % len(self._files)
        path = self._files[index]
        count = len(self._files)
        self._pos = index + 1
        if self._pos >= count:
            self._pos = 0
            self._files = list_image_files(self._folder)
        try:
            image = read_image_file(path)
        except (OSError, ValueError) as exc:
            return failed_frame(self.identity.serial, FrameStatus.INCOMPLETE, f"cannot read {path.name}: {exc}",
                                frame_id=frame_id, code="replay-read", settings_hash=settings_hash,
                                source=str(path), index=index)
        return self._frame(frame_id, image, settings_hash,
                           {"source": str(path), "defect": None, "index": index, "count": count})


class ReplayDriver:
    """Virtual cameras backed by <data_dir>/replay/<name>/ image folders."""

    driver_id = "replay"

    def __init__(self, data_dir: Path | str) -> None:
        self._root = Path(data_dir) / "replay"

    @property
    def root(self) -> Path:
        return self._root

    def info(self) -> DriverInfo:
        note = f"Virtual cameras from image folders in {self._root}; frames are NON_PRODUCTION."
        if not self._root.is_dir():
            note += " The folder does not exist yet: create <name> sub-folders with png/jpg/bmp images."
        return DriverInfo(driver_id=self.driver_id, label="Replay folders", installed=True, ready=True,
                          version=__version__, notes=note, production=False)

    def discover(self) -> list[CameraInfo]:
        if not self._root.is_dir():
            return []
        cameras: list[CameraInfo] = []
        for folder in sorted((p for p in self._root.iterdir() if p.is_dir()), key=lambda p: p.name.lower()):
            files = list_image_files(folder)
            if files:
                cameras.append(CameraInfo(identity=self._identity(folder), reachable=True, status="weak-identity",
                                          details={"folder": str(folder), "images": len(files)}))
        return cameras

    def open(self, serial: str) -> ReplayHandle:
        folder = self._folder_for(serial)
        if not list_image_files(folder):
            raise CameraNotFoundError(f"replay camera {serial}: no images in {folder}")
        return ReplayHandle(self._identity(folder), folder)

    def _folder_for(self, serial: str) -> Path:
        if not serial.startswith(REPLAY_PREFIX):
            raise CameraNotFoundError(f"{serial!r} is not a replay camera serial ({REPLAY_PREFIX}<folder>)")
        name = serial[len(REPLAY_PREFIX):]
        # The serial arrives from the UI: refuse anything that could escape the replay root.
        if not name or name in (".", "..") or Path(name).name != name or any(c in name for c in "\\/:"):
            raise CameraNotFoundError(f"invalid replay camera name {name!r}")
        return self._root / name

    def _identity(self, folder: Path) -> CameraIdentity:
        return CameraIdentity(serial=REPLAY_PREFIX + folder.name, vendor="CLC", model="Replay folder",
                              driver_id=self.driver_id, interface=str(folder), strength=IdentityStrength.WEAK,
                              production_allowed=False)


class SyntheticHandle(_VirtualHandle):
    """Renders the synthetic bracket with the deterministic defect schedule."""

    def __init__(self, identity: CameraIdentity, *, colour: str, defect_every: int, base_seed: int,
                 size: tuple[int, int]) -> None:
        super().__init__(identity)
        self._colour = colour
        self._defect_every = defect_every
        self._base_seed = base_seed
        self._size = size

    def _validate_profile(self, features: Mapping[str, Any]) -> None:
        exposure = features.get("ExposureTime", NOMINAL_EXPOSURE_US)
        gain = features.get("Gain", 0.0)
        if isinstance(exposure, bool) or not isinstance(exposure, (int, float)) or not 0 < exposure < 1e8:
            raise ValueError(f"ExposureTime must be a positive number of microseconds, got {exposure!r}")
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not -20.0 <= gain <= 48.0:
            raise ValueError(f"Gain must be a number of dB in [-20, 48], got {gain!r}")
        fmt = features.get("PixelFormat", "BGR8")
        if fmt not in ("Mono8", "BGR8", "RGB8", "BGR8Packed", "RGB8Packed"):
            raise ValueError(f"simulation camera supports PixelFormat Mono8/BGR8/RGB8, got {fmt!r}")

    def _prepare_mapping(self, item: Mapping[str, Any]) -> tuple[str, Any]:
        unknown = set(item) - _RENDER_KEYS
        if unknown:
            raise TypeError(f"unknown render arguments {sorted(unknown)}; allowed {sorted(_RENDER_KEYS)}")
        kwargs = dict(item)
        if kwargs.get("defect") is not None and kwargs["defect"] not in DEFECTS:
            raise ValueError(f"unknown defect {kwargs['defect']!r}")
        return "render", kwargs

    def _next_frame(self, frame_id: int, settings_hash: str | None) -> Frame:
        kwargs = {"defect": scheduled_defect(frame_id, self._defect_every)}
        return self._render_frame(frame_id, kwargs, settings_hash, queued=False)

    def _render_frame(self, frame_id: int, kwargs: dict[str, Any], settings_hash: str | None, *,
                      queued: bool) -> Frame:
        args = dict(kwargs)
        seed = int(args.pop("seed", self._base_seed + frame_id))
        args.setdefault("colour", self._colour)
        try:
            image, truth = render_part_with_truth(seed, size=self._size, **args)
        except ValueError as exc:
            return failed_frame(self.identity.serial, FrameStatus.INCOMPLETE, f"render failed: {exc}",
                                frame_id=frame_id, code="render", settings_hash=settings_hash)
        meta = {"source": "synthetic", "defect": truth.defect, "seed": seed, "colour": truth.colour,
                "px_per_mm": PX_PER_MM, "truth": truth.to_dict(), "queued": queued}
        return self._frame(frame_id, self._sensor(image), settings_hash, meta)

    def _sensor(self, image: np.ndarray) -> np.ndarray:
        """Exposure chain of the simulated sensor: brightness ~ ExposureTime x 10^(Gain/20); Mono8 output."""
        features = self._applied.requested if self._applied else {}
        factor = float(features.get("ExposureTime", NOMINAL_EXPOSURE_US)) / NOMINAL_EXPOSURE_US
        factor *= math.pow(10.0, float(features.get("Gain", 0.0)) / 20.0)
        if abs(factor - 1.0) > 1e-9:
            image = np.clip(image.astype(np.float32) * np.float32(factor) + 0.5, 0, 255).astype(np.uint8)
        if features.get("PixelFormat") == "Mono8":
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        return image


class SyntheticDriver:
    """The SIM-CAM-01 simulation camera (demo and tests; never production)."""

    driver_id = "synthetic"

    def __init__(self, *, serial: str = SIM_SERIAL, colour: str = "forest_green", defect_every: int = 5,
                 base_seed: int = 0, size: tuple[int, int] = DEFAULT_SIZE) -> None:
        self._serial = serial
        self._colour = colour
        self._defect_every = int(defect_every)
        self._base_seed = int(base_seed)
        self._size = (int(size[0]), int(size[1]))

    @property
    def identity(self) -> CameraIdentity:
        return CameraIdentity(serial=self._serial, vendor="CLC", model="Synthetic bracket camera",
                              driver_id=self.driver_id, firmware=__version__, interface="simulation",
                              strength=IdentityStrength.WEAK, production_allowed=False)

    def info(self) -> DriverInfo:
        return DriverInfo(driver_id=self.driver_id, label="Simulation camera", installed=True, ready=True,
                          version=__version__,
                          notes=f"{self._serial} renders the synthetic bracket; every {self._defect_every}th part "
                                "carries a defect. Frames are NON_PRODUCTION.", production=False)

    def discover(self) -> list[CameraInfo]:
        return [CameraInfo(identity=self.identity, reachable=True, status="weak-identity",
                           details={"defect_every": self._defect_every, "colour": self._colour,
                                    "px_per_mm": PX_PER_MM, "size": list(self._size)})]

    def open(self, serial: str) -> SyntheticHandle:
        if serial != self._serial:
            raise CameraNotFoundError(f"simulation camera {serial!r} does not exist (only {self._serial})")
        return SyntheticHandle(self.identity, colour=self._colour, defect_every=self._defect_every,
                               base_seed=self._base_seed, size=self._size)
