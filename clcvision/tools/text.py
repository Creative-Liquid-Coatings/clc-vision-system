"""text.read - printed text (OCR) with the Tesseract command-line program (added 2026-11-21, lane PAINT-OCR).

Why the CLI and not a Python binding: the station may not install packages, and Tesseract 5 is already on the
station PC. Each call starts a process (about 200 ms on CLC03-IT017, mostly loading the language model), so
the tool keeps Tesseract's work small and does everything else itself:

1. Crop first. Only the ROI is processed; in "labels" mode only the paper labels inside it.
2. Find the labels (search = labels): bright paper on a darker part. A label that stands alone is one
   rectangular blob (fast path: minAreaRect). Labels stuck across each other merge into one X-shaped blob;
   that blob is split by turning it in 5-degree steps and keeping the widest straight bands (a rectangle is
   the largest band at its own angle) - see find_labels.
3. Turn each region upright. A label's text runs along its long side; in "roi" mode the angle of the text
   lines is found from the row-profile contrast of the dark print (deskew). That leaves 0 or 180 degrees
   (and, when the line angle is weak, 90 and 270 as well).
4. Upscale so capitals are about char_height_px tall (Tesseract reads 25-40 px capitals best), CLAHE for
   uneven light, then an adaptive threshold to clean black-on-white print.
5. All candidate views (every region, every orientation) are stacked into ONE picture and read in ONE
   Tesseract call (TSV output: words with boxes and confidence), so three labels in two orientations cost
   one process start, not six. Each region keeps the orientation whose reading matches the expected pattern
   (else the more confident one).

Lessons kept from the original station (label_text.py / ocr.py): stickers are read in both orientations;
dates are m/d/yyyy and times h:mm:ss AM/PM; the newest label is reported, and the report says when another
label could not be read (the newest may then be hidden). Nothing is cached: a failed read is never replaced by
an earlier good one.
"""
from __future__ import annotations

import csv
import io
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import cv2
import numpy as np

from ..model.status import ToolStatus
from .base import ToolContext
from .common import (
    BaseTool,
    FrameImage,
    ParamError,
    ParamSpec,
    ResultBuilder,
    ToolFailure,
    ValueSpec,
    register_tool,
)

TESSERACT_ENV = "CLCV_TESSERACT"
TESSERACT_PATHS = (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
                   "/usr/bin/tesseract", "/usr/local/bin/tesseract")
CHARSETS = {
    "any": "",
    "dates": "0123456789/:APM",
    "digits": "0123456789",
    "alnum": "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "label": "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/:.-#",
}
PATTERNS = ("any", "date", "time", "date_time", "regex")
SEARCH_MODES = ("roi", "labels")
ORIENTATIONS = ("auto", "upright", "all")
PRESENCE_MODES = ("required", "if_present")

R_NO_TEXT = 20
R_NO_MATCH = 21
R_OCR = 22
R_NO_LABEL = 23
R_UNCONFIRMED = 24
R_DATE_RANGE = 25
FACTOR_MIN, FACTOR_MAX = 0.25, 4.0   # clean_view's print scale range (was 0.5 - 3.0: big print gave the same picture at
                                     # every confirming size; lane REVIEW2 R5)
R_CUT_PRINT = 26


def _today() -> Any:
    """The station's calendar date (a function so tests can set it)."""
    return datetime.now().date()

CONFIRM_SCALES = (1.0, 1.15, 0.85)  # confirm = n: every region is read at the first n of these print scales
# (2026-11-22, 19 live sticker close-ups: 1.0/1.15 agreed on 18 and never on a wrong date; 1.0/1.35 rejected 5)

DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s?/\s?(\d{1,2})\s?/\s?(20\d{2})(?!\d)")
TIME_RE = re.compile(r"(?<!\d)(\d{1,2})\s?:\s?(\d{2})(?:\s?:\s?(\d{2}))?\s?([AP])\.?\s?M", re.IGNORECASE)
PANEL_GAP = 24                 # white rows between stacked views: Tesseract must not join their lines
WORK_SCALE = 4                 # label search runs on a 1/4-size mask (a label is tens of pixels there)
LABEL_MIN_GREY = 100.0         # paper must be at least this bright (0-255)
NEW_PAPER = 0.4                # share of a band that must be paper no accepted label covers yet


# ------------------------------------------------------------------------------------------- Tesseract
class OcrError(Exception):
    """Tesseract is missing, failed or timed out. The tool reports ERROR (fail closed)."""


_FOUND: tuple[str, str] | None = None   # (PATH it was found with, tesseract path)


def find_tesseract() -> str | None:
    """Path of tesseract(.exe): the CLCV_TESSERACT variable, then PATH, then the usual install folders. The path
    found is reused while PATH is unchanged and the file is still there (searching PATH cost about 25 ms per read,
    lane SPEED 2026-11-25), so a station that loses its OCR install still reports it on the next read."""
    global _FOUND
    configured = os.environ.get(TESSERACT_ENV)
    if configured:
        return configured if os.path.isfile(configured) else None
    path_env = os.environ.get("PATH", "")
    cached = _FOUND
    if cached is not None and cached[0] == path_env and os.path.isfile(cached[1]):
        return cached[1]
    found = shutil.which("tesseract") or next((p for p in TESSERACT_PATHS if os.path.isfile(p)), None)
    _FOUND = (path_env, found) if found else None
    return found


@dataclass(frozen=True)
class Word:
    text: str
    conf: float
    left: int
    top: int
    width: int
    height: int
    line: tuple[int, int, int]


WORKER_ENV = "CLCV_TESSERACT_WORKER"     # "0": always start tesseract.exe per read (the behaviour before 2026-11-25)


class _Worker:
    """The persistent Tesseract process of clcvision.tools.ocr_worker (lane SPEED2): one per station process, used
    one read at a time. Any trouble (no libtesseract next to tesseract.exe, start failure, crash, timeout) ends the
    worker; that read is done by tesseract.exe and the next read starts a new worker (at most every RETRY_S)."""

    RETRY_S = 30.0
    START_S = 20.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._replies: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._folder: str | None = None
        self._failed_at = 0.0
        self.last_error = ""

    def _reader(self, proc: subprocess.Popen[bytes], replies: queue.Queue[dict[str, Any] | None]) -> None:
        from .ocr_worker import receive
        assert proc.stdout is not None
        try:
            while True:
                msg = receive(proc.stdout)
                replies.put(msg)
                if msg is None:
                    return
        except Exception:  # noqa: BLE001 - a broken pipe ends the worker
            replies.put(None)

    def _stop(self, why: str) -> None:
        proc, self._proc = self._proc, None
        self.last_error = why
        self._failed_at = time.monotonic()
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass

    def _start(self, folder: str) -> bool:
        from .ocr_worker import library_path
        if library_path(folder) is None:
            return False
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen([sys.executable, "-m", "clcvision.tools.ocr_worker", folder], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags,
                                cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        replies: queue.Queue[dict[str, Any] | None] = queue.Queue()
        threading.Thread(target=self._reader, args=(proc, replies), name="ocr-worker-reader", daemon=True).start()
        self._proc, self._replies, self._folder = proc, replies, folder
        try:
            hello = replies.get(timeout=self.START_S)
        except queue.Empty:
            hello = None
        if not hello or not hello.get("ready"):
            self._stop(f"OCR worker did not start: {(hello or {}).get('error', 'no answer')}")
            return False
        return True

    def read(self, exe: str, image: np.ndarray, psm: int, allow: str, timeout_s: float) -> str | None:
        """TSV text, or None when the worker cannot do this read (the caller uses tesseract.exe)."""
        if os.environ.get(WORKER_ENV, "1") == "0":
            return None
        folder = os.path.dirname(os.path.abspath(exe))
        with self._lock:
            if self._proc is None or self._proc.poll() is not None or self._folder != folder:
                if self._proc is not None:
                    self._stop("OCR worker ended")
                if time.monotonic() - self._failed_at < self.RETRY_S and self._failed_at > 0:
                    return None
                if not self._start(folder):
                    self._failed_at = self._failed_at or time.monotonic()
                    return None
            from .ocr_worker import send
            img = np.ascontiguousarray(image, np.uint8)
            proc = self._proc
            assert proc is not None and proc.stdin is not None
            try:
                send(proc.stdin, {"psm": int(psm), "allow": allow or "", "w": int(img.shape[1]), "h": int(img.shape[0])},
                     img.tobytes())
                reply = self._replies.get(timeout=max(0.1, float(timeout_s)))
            except queue.Empty:
                self._stop(f"OCR took longer than {timeout_s:g} s")
                raise OcrError(f"OCR took longer than {timeout_s:g} s and was stopped") from None
            except OSError as exc:
                self._stop(f"OCR worker pipe: {exc}")
                return None
            if reply is None:
                self._stop("OCR worker ended")
                return None
            if "tsv" not in reply:
                raise OcrError(f"Tesseract failed: {reply.get('error', 'no message')}")
            return str(reply["tsv"])

    def close(self) -> None:
        with self._lock:
            self._stop("closed")
            self._failed_at = 0.0


_WORKER = _Worker()


def run_tesseract(image: np.ndarray, psm: int, allow: str, timeout_s: float) -> tuple[list[Word], float]:
    """One Tesseract read of a grey uint8 picture; returns the words (TSV) and the call time (ms).

    lane SPEED2: through the persistent worker process (clcvision.tools.ocr_worker: same Tesseract build, same calls,
    identical words on the regression set, ~1/3 of the time); tesseract.exe per read when the worker is not available
    or CLCV_TESSERACT_WORKER=0."""
    exe = find_tesseract()
    if exe is None:
        raise OcrError(f"Tesseract OCR is not installed (looked at {TESSERACT_ENV}, PATH and {TESSERACT_PATHS[0]})")
    start = time.perf_counter()
    tsv = _WORKER.read(exe, image, psm, allow, timeout_s)
    if tsv is not None:
        return parse_tsv(tsv), (time.perf_counter() - start) * 1000.0
    return _run_cli(exe, image, psm, allow, timeout_s)


def _run_cli(exe: str, image: np.ndarray, psm: int, allow: str, timeout_s: float) -> tuple[list[Word], float]:
    """One tesseract.exe call on the picture through stdin (the original way)."""
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise OcrError("could not encode the picture for OCR")
    cmd = [exe, "stdin", "stdout", "--psm", str(psm), "-l", "eng"]
    if allow:
        cmd += ["-c", f"tessedit_char_whitelist={allow}"]
    cmd.append("tsv")
    start = time.perf_counter()
    try:
        done = subprocess.run(cmd, input=buf.tobytes(), capture_output=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired as exc:
        raise OcrError(f"OCR took longer than {timeout_s:g} s and was stopped") from exc
    except OSError as exc:
        raise OcrError(f"could not start Tesseract: {exc}") from exc
    ms = (time.perf_counter() - start) * 1000.0
    if done.returncode != 0:
        err = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise OcrError(f"Tesseract failed (exit {done.returncode}): {err[-1] if err else 'no message'}")
    return parse_tsv(done.stdout.decode("utf-8", "replace")), ms


def parse_tsv(text: str) -> list[Word]:
    """Word rows (level 5) of Tesseract's TSV output."""
    words: list[Word] = []
    for row in csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE):
        token = (row.get("text") or "").strip()
        if not token or row.get("level") != "5":
            continue
        try:
            words.append(Word(token, float(row["conf"]), int(row["left"]), int(row["top"]), int(row["width"]),
                              int(row["height"]), (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))))
        except (KeyError, TypeError, ValueError):
            continue
    return words


# ------------------------------------------------------------------------------------------ geometry
@dataclass(frozen=True)
class TextRegion:
    """A region to read, as a rotated rectangle in ROI pixels. angle (deg): turning the picture by +angle about
    the centre (cv2.getRotationMatrix2D) makes the long side horizontal (= OpenCV RotatedRect angle)."""
    cx: float
    cy: float
    length: float
    width: float
    angle: float

    def corners(self) -> np.ndarray:
        return cv2.boxPoints(((self.cx, self.cy), (self.length, self.width), self.angle)).astype(np.float64)


def _longest_true(flags: np.ndarray) -> tuple[int, int]:
    """[start, end) of the longest run of True."""
    padded = np.concatenate(([0], flags.astype(np.int8), [0]))
    edges = np.flatnonzero(np.diff(padded))
    if edges.size == 0:
        return 0, 0
    starts, ends = edges[0::2], edges[1::2]
    k = int(np.argmax(ends - starts))
    return int(starts[k]), int(ends[k])


def paper_mask(gray: np.ndarray, scale: int = WORK_SCALE) -> np.ndarray:
    """Bright paper at 1/scale size, holes (the print) filled. Otsu separates paper from the part; the floor
    LABEL_MIN_GREY keeps a dull grey part from becoming 'paper' when no label is present."""
    small = cv2.resize(gray, None, fx=1.0 / scale, fy=1.0 / scale, interpolation=cv2.INTER_AREA)
    small = cv2.medianBlur(small, 3)
    level, _ = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = (small > max(float(level), LABEL_MIN_GREY)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(mask)
    cv2.drawContours(filled, contours, -1, 1, -1)
    return filled


def _bands(mask: np.ndarray, min_short: int, aspect: float, step: float) -> list[tuple[float, TextRegion]]:
    """Straight bright bands of the mask at every angle: (score, region in mask px)."""
    h, w = mask.shape
    size = int(math.ceil(math.hypot(h, w))) + 4
    pad = np.zeros((size, size), np.uint8)
    oy, ox = (size - h) // 2, (size - w) // 2
    pad[oy:oy + h, ox:ox + w] = mask
    centre = (size / 2.0, size / 2.0)
    kernel = np.ones((1, max(3, int(min_short * aspect))), np.uint8)
    found: list[tuple[float, TextRegion]] = []
    for angle in np.arange(-90.0, 90.0, step):
        rot = cv2.getRotationMatrix2D(centre, float(angle), 1.0)
        turned = cv2.warpAffine(pad, rot, (size, size), flags=cv2.INTER_NEAREST)
        opened = cv2.morphologyEx(turned, cv2.MORPH_OPEN, kernel)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(opened)
        back = cv2.invertAffineTransform(rot)
        for i in range(1, n):
            x, y, bw, bh, area = (int(v) for v in stats[i])
            if bh < min_short or area < min_short * min_short * aspect:
                continue
            sub = labels[y:y + bh, x:x + bw] == i
            rows = sub.sum(axis=1)
            y0, y1 = _longest_true(rows >= 0.8 * rows.max())
            if y1 - y0 < min_short:
                continue
            cols = sub[y0:y1].sum(axis=0)
            x0, x1 = _longest_true(cols >= 0.9 * (y1 - y0))
            if x1 - x0 < aspect * (y1 - y0):
                continue
            fill = float(turned[y + y0:y + y1, x + x0:x + x1].mean())
            if fill < 0.9:
                continue
            c = back @ np.array([x + (x0 + x1 - 1) / 2.0, y + (y0 + y1 - 1) / 2.0, 1.0])
            found.append(((x1 - x0) * (y1 - y0) * fill,
                          TextRegion(float(c[0] - ox), float(c[1] - oy), float(x1 - x0), float(y1 - y0), float(angle))))
    return found


def find_labels(gray: np.ndarray, min_short_px: float = 24.0, max_labels: int = 6, aspect: float = 1.5,
                scale: int = WORK_SCALE) -> list[TextRegion]:
    """Paper labels in gray (ROI px), largest first.

    A blob that already fills its minimum-area rectangle is one label. Otherwise (labels stuck across each
    other) the blob is split: turned in 5-degree steps, at each angle the widest straight bands that stay
    inside the paper are measured; a label is the largest such band at its own angle. Bands are accepted largest
    first, and only when at least NEW_PAPER (40 %) of a band is paper not yet covered by an accepted label (two
    labels crossed at their middles still leave about half of the second one new).
    """
    mask = paper_mask(gray, scale)
    min_short = max(3, int(round(min_short_px / scale)))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    found: list[tuple[float, TextRegion]] = []
    for i in range(1, n):
        x, y, bw, bh, area = (int(v) for v in stats[i])
        if area < min_short * min_short * aspect:
            continue
        blob = (labels[y:y + bh, x:x + bw] == i).astype(np.uint8)
        contours, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        (cx, cy), (rw, rh), angle = cv2.minAreaRect(max(contours, key=cv2.contourArea))
        long_side, short_side = max(rw, rh), min(rw, rh)
        if short_side >= min_short and long_side >= aspect * short_side and area >= 0.85 * rw * rh:
            if rw < rh:
                angle += 90.0
            found.append((float(area), TextRegion(cx + x, cy + y, long_side, short_side, float(angle))))
            continue
        found += [(score, TextRegion(r.cx + x, r.cy + y, r.length, r.width, r.angle))
                  for score, r in _bands(blob, min_short, aspect, 5.0)]
    found.sort(key=lambda item: -item[0])
    kept: list[TextRegion] = []
    covered = np.zeros_like(mask)
    for _, region in found:
        # A label must bring mostly new paper: a band at a neighbouring angle (duplicate) or a band across the
        # crossing of two labels (an inscribed rectangle of their union) is already covered by the real labels.
        shape = np.zeros_like(mask)
        cv2.fillPoly(shape, [np.round(region.corners()).astype(np.int32)], 1)
        area = int(shape.sum())
        if area == 0 or int((shape & (1 - covered)).sum()) < NEW_PAPER * area:
            continue
        kept.append(region)
        covered |= shape
        if len(kept) >= max_labels:
            break
    s = float(scale)
    return [TextRegion((r.cx + 0.5) * s - 0.5, (r.cy + 0.5) * s - 0.5, r.length * s, r.width * s, r.angle)
            for r in kept]


def upright_transform(region: TextRegion, margin: float = 0.0) -> tuple[np.ndarray, tuple[int, int]]:
    """Affine mapping from the observed image to an upright, padded rectangle."""
    length, width = region.length + 2 * margin, region.width + 2 * margin
    rot = cv2.getRotationMatrix2D((region.cx, region.cy), region.angle, 1.0)
    rot[0, 2] += (length - 1) / 2.0 - region.cx
    rot[1, 2] += (width - 1) / 2.0 - region.cy
    return rot, (max(2, int(round(length))), max(2, int(round(width))))


def upright(gray: np.ndarray, region: TextRegion, turn: int = 0, margin: float = 0.0) -> np.ndarray:
    """The region cut out with its long side horizontal, then turned by turn (0/90/180/270) degrees clockwise."""
    rot, size = upright_transform(region, margin)
    patch = cv2.warpAffine(gray, rot, size, flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return turn_view(patch, turn)


def _paper_hull(patch: np.ndarray) -> tuple[np.ndarray, float] | None:
    """0/1 convex hull of the largest bright blob (the label paper with its print closed over) and its share of the
    patch; None when there is nothing to measure."""
    if patch.size == 0 or min(patch.shape[:2]) < 8:
        return None
    _, bright = cv2.threshold(patch, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # no closing: the print makes holes in the paper blob, and holes do not change its outer contour (a closing
    # filled the part's dark corners near the patch border, which then counted as print at the edge)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(bright)
    if n < 2:
        return None
    paper = (lab == 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))).astype(np.uint8)
    contours, _ = cv2.findContours(paper, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    inside = np.zeros_like(paper)
    # the convex hull: print that reaches the paper's edge leaves a notch in the bright blob, and stays inside
    cv2.fillConvexPoly(inside, cv2.convexHull(max(contours, key=cv2.contourArea)), 1)
    return inside, float(inside.mean())


def paper_outline(patch: np.ndarray) -> np.ndarray | None:
    """0/1 map of the label paper's outline in an upright label patch (the convex hull of the paper blob, so print
    that reaches the paper's edge lies inside it), or None when the paper does not stand out from what lies around it
    (the whole patch is paper, as a white sticker on a white part) or the bright class is not paper (light print on
    dark paper)."""
    hull = _paper_hull(patch)
    if hull is None or not 0.6 <= hull[1] <= 0.995:
        return None
    return hull[0]


def paper_only(patch: np.ndarray, inside: np.ndarray | None = None) -> np.ndarray:
    """A label cut out at its own angle, with whatever lies outside the paper's outline painted paper-white.

    Added 2026-11-22: around the rounded date sticker of the black Midnight part, the dark corners of the part inside
    the label's rectangle made Tesseract read 7/28/2026 as 7128/2026 in 3 of 4 live close-ups. With them painted
    over, all 32 test reads were right (4 close-ups x 4 print sizes x psm 6 and 11). The outline is the paper's convex
    hull, so print reaching the edge is kept apart from the outermost 2 px; such print is reported by print_runs_off
    (NG 26) before the read (lane REVIEW F3). The patch is left as it is when the paper does not stand out."""
    inside = paper_outline(patch) if inside is None else inside
    if inside is None:
        return patch
    # the 2 px rim of the outline is the anti-aliased edge between paper and part: painted too (OCR read 10 of 12
    # with it, 12 of 12 without). Print reaching the edge is caught before this by print_runs_off (NG 26).
    keep = cv2.erode(inside, np.ones((3, 3), np.uint8), iterations=2, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    if not keep.any():
        return patch
    # each painted pixel gets the paper level beside it (lane REVIEW2 R1): one bright value next to a shaded sticker end
    # left a dark step that clean_view turned into a bracket hiding the first character (12/28/2026 read 2/28/2026)
    bg = cv2.morphologyEx(patch, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
    weight = (keep > 0).astype(np.float32)
    num = cv2.GaussianBlur(bg.astype(np.float32) * weight, (0, 0), 6.0)
    den = cv2.GaussianBlur(weight, (0, 0), 6.0)
    level = np.where(den > 1e-4, num / np.maximum(den, 1e-4), float(np.percentile(patch[keep > 0], 90)))
    out = patch.copy()
    out[keep == 0] = np.clip(level[keep == 0], 0, 255).astype(patch.dtype)
    return out


def _edge_px(patch: np.ndarray) -> int:
    """Width (px) of the paper's anti-aliased rim and of the band beyond it where print counts as running off: 2 px on
    the live close-ups (sticker about 305 px long), 1 px when the sticker is about 150 px long or less, 3 px on big
    ones. A fixed 2 + 2 px band flagged good stickers at the fixed camera's scale, where the print sits 3.8-4.8 px from
    the edge (night-2 setup lane, 2026-11-23)."""
    return max(1, min(3, int(round(0.0065 * max(patch.shape[:2])))))


def print_runs_off(patch: np.ndarray, inside: np.ndarray | None = None) -> bool:
    """True when print reaches the edge of the label: a character cut by the die-cut edge reads as another, valid
    text (lane REVIEW F11, 2026-11-22: a sticker printed 12/28/2026 with the '1' over the edge was read and confirmed
    as 2/28/2026). The edge is the paper's outline, and the patch's own border where the paper reaches it (the label
    region lies on or inside its paper). The outermost _edge_px() px are the anti-aliased rim, not print; a dark stroke at
    least a fifth of the label's height within as many px beyond the rim is. False when the patch is not a paper
    label."""
    if inside is None:
        hull = _paper_hull(patch)
        if hull is None or hull[1] < 0.6:
            return False
        inside = hull[0] if hull[1] <= 0.995 else np.ones(patch.shape[:2], np.uint8)
    k = np.ones((3, 3), np.uint8)
    edge = _edge_px(patch)
    core = cv2.erode(inside, k, iterations=edge, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    rim = inside & (1 - core)
    near = cv2.dilate(rim, k, iterations=edge) & inside
    otsu, _ = cv2.threshold(patch, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ink = ((patch < otsu) & (inside > 0) & (rim == 0)).astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(ink)
    tall = 0.2 * min(patch.shape[:2])
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_HEIGHT] >= tall and bool((near[lab == i] > 0).any()):
            return True
    return False


def die_cut_ends(patch: np.ndarray) -> bool:
    """Sticker mode: True when both short ends of an upright label patch show the sticker's own rounded corners.

    A region that ends inside the paper - a shadow, a fold, a finger or anything else over one end - has paper in its
    corners there, and the print may be cut at that end (lane REVIEW2 R2, 2026-11-22: a shadow ended the region
    through the '1' of 12/28/2026, which was read and confirmed as 2/28/2026). Each corner square (15 % of the label's
    short side) must lie at least 10 % more outside the paper than the square in the middle of the same long side
    (the patch may hold a few rows of the part along its long sides); on a rounded CLC sticker the corners are about
    40 % outside."""
    hull = _paper_hull(patch)
    if hull is None:
        return False
    inside = hull[0]
    h, w = inside.shape
    s = max(4, int(round(0.15 * min(h, w))))
    if 3 * s >= w or 2 * s >= h:
        return False                                   # too small to tell: not trusted

    def outside(rows: slice, cols: slice) -> float:
        return float((inside[rows, cols] == 0).mean())

    middle = slice(w // 2 - s // 2, w // 2 - s // 2 + s)
    for rows in (slice(0, s), slice(h - s, h)):
        side = outside(rows, middle)
        for cols in (slice(0, s), slice(w - s, w)):
            if outside(rows, cols) - side < 0.10:
                return False
    return True


def print_edge_px(patch: np.ndarray) -> float | None:
    """Closest approach (px) of print at least a fifth of the label's height to the paper's outline; None without a
    paper outline or print. Reported so that print creeping toward the sticker's edge shows before print_runs_off
    rejects good parts (lane REVIEW2 R7: on 72 real close-ups the closest was 6.7 px, the reject band is 4 px)."""
    hull = _paper_hull(patch)
    if hull is None:
        return None
    inside = hull[0]
    core = cv2.erode(inside, np.ones((3, 3), np.uint8), iterations=_edge_px(patch), borderType=cv2.BORDER_CONSTANT,
                     borderValue=0)
    otsu, _ = cv2.threshold(patch, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ink = ((patch < otsu) & (core > 0)).astype(np.uint8)       # the rim is the paper's edge, not print
    n, lab, stats, _ = cv2.connectedComponentsWithStats(ink)
    tall = 0.2 * min(patch.shape[:2])
    dist = cv2.distanceTransform(cv2.copyMakeBorder(inside, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0), cv2.DIST_L2,
                                 3)[1:-1, 1:-1]
    best = None
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_HEIGHT] >= tall:
            d = float(dist[lab == i].min())
            best = d if best is None else min(best, d)
    return best


def print_factor(patch: np.ndarray, target_px: float) -> float:
    """The scale clean_view gives patch so that its capitals come out about target_px tall (1.0 when no
    character-sized print is found)."""
    smooth = cv2.medianBlur(patch, 3)
    if float(np.median(smooth)) < 100:
        smooth = 255 - smooth
    _, otsu = cv2.threshold(smooth, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    height = char_height(otsu)
    return float(np.clip(target_px / height, FACTOR_MIN, FACTOR_MAX)) if height else 1.0


def turn_view(patch: np.ndarray, turn: int) -> np.ndarray:
    codes = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    return patch if turn % 360 == 0 else cv2.rotate(patch, codes[turn % 360])


def dark_print(gray: np.ndarray) -> np.ndarray:
    """0/1 map of the print: dark marks on a lighter background (light marks when the background is dark)."""
    blur = cv2.GaussianBlur(gray, (0, 0), 1.0)
    block = max(15, (min(gray.shape[:2]) // 4) | 1)
    if float(np.median(gray)) < 100:                  # light print on a dark part: the print is the bright side
        return cv2.adaptiveThreshold(blur, 1, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, block, -12)
    return cv2.adaptiveThreshold(blur, 1, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, block, 12)


def text_angle(gray: np.ndarray, coarse_step: float = 3.0) -> tuple[float, float]:
    """Angle (deg) that turns the text lines horizontal, and how clearly (row-profile contrast gain, 1 = none).

    Text lines make the row sums of the print alternate between full (a line) and empty (the gap). That
    contrast is highest when the lines are level, so the angle is searched coarse then fine on a small copy."""
    small_scale = min(1.0, 320.0 / max(gray.shape[:2]))
    small = cv2.resize(gray, None, fx=small_scale, fy=small_scale, interpolation=cv2.INTER_AREA) \
        if small_scale < 1.0 else gray
    ink = dark_print(small).astype(np.float32)
    if float(ink.sum()) < 20:
        return 0.0, 1.0
    h, w = ink.shape
    size = int(math.ceil(math.hypot(h, w)))
    pad = np.zeros((size, size), np.float32)
    pad[(size - h) // 2:(size - h) // 2 + h, (size - w) // 2:(size - w) // 2 + w] = ink

    def contrast(angle: float) -> float:
        rot = cv2.getRotationMatrix2D((size / 2.0, size / 2.0), float(angle), 1.0)
        rows = cv2.warpAffine(pad, rot, (size, size), flags=cv2.INTER_LINEAR).sum(axis=1)
        return float(np.var(rows))

    coarse = {float(a): contrast(a) for a in np.arange(-90.0, 90.0, coarse_step)}
    best = max(coarse, key=lambda a: coarse[a])
    fine = {float(a): contrast(a) for a in np.arange(best - coarse_step, best + coarse_step + 0.01, 0.5)}
    angle = max(fine, key=lambda a: fine[a])
    floor = float(np.median(list(coarse.values())))
    return float(((angle + 90.0) % 180.0) - 90.0), fine[angle] / max(floor, 1e-6)


def char_height(ink: np.ndarray) -> float | None:
    """Median height (px) of character-sized marks in a 0/1 print map, None when there is no print.

    Marks count as characters when they are between 12 % and 70 % of the patch height and not much wider than
    tall: paper grain (tiny) and the label edge (long) must not set the scale."""
    rows = ink.shape[0]
    n, _, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    hs = [int(stats[i, 3]) for i in range(1, n)
          if max(6, 0.12 * rows) <= stats[i, 3] <= 0.7 * rows and stats[i, 2] <= 1.5 * stats[i, 3]
          and stats[i, 4] >= 0.15 * stats[i, 2] * stats[i, 3]]
    return float(np.median(hs)) if len(hs) >= 2 else None


def drop_specks(binary: np.ndarray, min_area: float) -> np.ndarray:
    """White out dark specks smaller than min_area px (paper grain, dust) in a black-on-white picture."""
    _, labels, stats, _ = cv2.connectedComponentsWithStats((binary == 0).astype(np.uint8), connectivity=8)
    small = np.flatnonzero(stats[:, cv2.CC_STAT_AREA] < min_area)
    small = small[small > 0]
    if small.size:
        binary = binary.copy()
        binary[np.isin(labels, small)] = 255
    return binary


def clean_view(patch: np.ndarray, target_px: float) -> np.ndarray:
    """Black print on white, capitals about target_px tall: median (grain), upscale, CLAHE, adaptive threshold,
    speck removal, white border. Measured: grey 'silver' labels binarised with a plain adaptive threshold come
    out covered in paper grain, which both garbles the reading and makes Tesseract several times slower."""
    smooth = cv2.medianBlur(patch, 3)
    if float(np.median(smooth)) < 100:
        smooth = 255 - smooth
    _, otsu = cv2.threshold(smooth, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    height = char_height(otsu)
    factor = float(np.clip(target_px / height, FACTOR_MIN, FACTOR_MAX)) if height else 1.0
    view = smooth if abs(factor - 1.0) < 0.05 else cv2.resize(smooth, None, fx=factor, fy=factor,
                                                               interpolation=cv2.INTER_CUBIC)
    view = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4)).apply(view)
    block = max(15, int(round(target_px * 2.0)) | 1)
    binary = cv2.adaptiveThreshold(cv2.GaussianBlur(view, (0, 0), 1.2), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY, block, 18)
    binary = drop_specks(binary, 0.02 * target_px * target_px)
    return cv2.copyMakeBorder(binary, 8, 8, 12, 12, cv2.BORDER_CONSTANT, value=255)


def stack_views(views: list[np.ndarray]) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """One tall picture of every view with white gaps; returns it and each view's [top, bottom) rows."""
    width = max(v.shape[1] for v in views)
    parts, spans, y = [np.full((PANEL_GAP, width), 255, np.uint8)], [], PANEL_GAP
    for v in views:
        canvas = np.full((v.shape[0], width), 255, np.uint8)
        canvas[:, :v.shape[1]] = v
        parts += [canvas, np.full((PANEL_GAP, width), 255, np.uint8)]
        spans.append((y, y + v.shape[0]))
        y += v.shape[0] + PANEL_GAP
    return np.vstack(parts), spans


def words_text(words: list[Word]) -> str:
    """Words in reading order (Tesseract's lines top to bottom, words left to right), one space between."""
    lines: dict[tuple[int, int, int], list[Word]] = {}
    for w in words:
        lines.setdefault(w.line, []).append(w)
    ordered = sorted(lines.values(), key=lambda ws: (min(w.top for w in ws), min(w.left for w in ws)))
    return " ".join(" ".join(w.text for w in sorted(ws, key=lambda w: w.left)) for ws in ordered)


# -------------------------------------------------------------------------------------------- parsing
def parse_date_time(text: str) -> dict[str, Any]:
    """The first valid m/d/yyyy date and h:mm[:ss] AM/PM time in text (None where absent or impossible)."""
    out: dict[str, Any] = {"date": None, "time": None, "when": None}
    date = None
    for m in DATE_RE.finditer(text):
        month, day, year = (int(v) for v in m.groups())
        try:
            date = datetime(year, month, day)
        except ValueError:
            continue
        out["date"] = f"{month}/{day}/{year}"
        break
    clock = None
    for m in TIME_RE.finditer(text):
        hour, minute = int(m.group(1)), int(m.group(2))
        second = int(m.group(3)) if m.group(3) else None
        if not (1 <= hour <= 12 and minute < 60 and (second is None or second < 60)):
            continue
        meridiem = m.group(4).upper()
        out["time"] = f"{hour}:{minute:02d}" + (f":{second:02d}" if second is not None else "") + f" {meridiem}M"
        clock = (hour % 12 + (12 if meridiem == "P" else 0), minute, second or 0)
        break
    if date is not None:
        out["when"] = date.replace(hour=clock[0], minute=clock[1], second=clock[2]) if clock else date
    return out


def text_matches(text: str, pattern: str, regex: re.Pattern[str] | None) -> bool:
    """Does the reading have the expected form? regex is searched with and without spaces (OCR splits words)."""
    if pattern == "any":
        return bool(text.strip())
    if pattern == "regex":
        return regex is not None and (regex.search(text) is not None or regex.search(text.replace(" ", "")) is not None)
    parsed = parse_date_time(text)
    if pattern == "date":
        return parsed["date"] is not None
    if pattern == "time":
        return parsed["time"] is not None
    return parsed["date"] is not None and parsed["time"] is not None


@dataclass
class Reading:
    region: int
    turn: int
    text: str
    conf: float
    matched: bool
    parsed: dict[str, Any] = field(default_factory=dict)
    variant: int = 0               # which print scale (CONFIRM_SCALES index) this view was read at


def best_per_region(readings: list[Reading]) -> list[Reading]:
    """Per region: the matching reading first, then the more confident, then the longer one."""
    chosen: dict[int, Reading] = {}
    for r in readings:
        cur = chosen.get(r.region)
        if cur is None or (r.matched, r.conf, len(r.text)) > (cur.matched, cur.conf, len(cur.text)):
            chosen[r.region] = r
    return [chosen[k] for k in sorted(chosen)]


def reading_key(r: Reading, pattern: str, regex: re.Pattern[str] | None) -> str | None:
    """What two reads of one print must agree on: the date / time for the date patterns, the match for a regex, the
    normalised text otherwise. None = this read did not give it."""
    if not r.matched:
        return None
    if pattern == "date":
        return r.parsed.get("date")
    if pattern == "time":
        return r.parsed.get("time")
    if pattern == "date_time":
        return f"{r.parsed.get('date')} {r.parsed.get('time')}"
    if pattern == "regex" and regex is not None:
        m = regex.search(r.text) or regex.search(r.text.replace(" ", ""))
        return m.group(0).upper() if m else None
    return " ".join(r.text.split()).upper() or None


def confirmed_readings(readings: list[Reading], pattern: str, regex: re.Pattern[str] | None,
                       need: int) -> tuple[list[Reading], list[str]]:
    """confirm >= 2 (added 2026-11-22, "no false reads"): per region and orientation, the views read at the different
    print scales must all give the same key (reading_key). Returns the best confirmed reading per region, and the
    disagreements: region/orientations where some view gave the expected form but the views did not agree (live:
    a sticker read once as 9/4/2026 instead of 9/1/2026 - one read alone would have passed it)."""
    groups: dict[tuple[int, int], list[Reading]] = {}
    for r in readings:
        groups.setdefault((r.region, r.turn), []).append(r)
    confirmed: list[Reading] = []
    disagree: list[str] = []
    for rs in groups.values():
        keys = [reading_key(r, pattern, regex) for r in sorted(rs, key=lambda r: r.variant)]
        if len(rs) >= need and keys[0] is not None and all(k == keys[0] for k in keys):
            confirmed.append(max(rs, key=lambda r: r.conf))
        elif any(k is not None for k in keys):
            disagree.append(" vs ".join(k or "(no match)" for k in keys))
    return [r for r in best_per_region(confirmed) if r.text], disagree


def reread_unmatched(views: list[np.ndarray], readings: list[Reading], pattern: str, regex: re.Pattern[str] | None,
                     psm: int, allow: str, timeout_s: float, regions: set[int] | None = None,
                     render: Any = None) -> int:
    """confirm >= 2: read again, one by one, the views whose read gave nothing in the expected form while the other
    print scales of the same region and orientation agree on one text. readings[i] belongs to views[i].

    All views are normally read in one shared Tesseract call (stacked). Live on 2026-11-22, 4 of 30 sharp sticker
    close-ups were rejected as "7/28/2026 vs (no match)", and each missing view gave 7/28/2026 when read on its own.
    Two different texts are a real disagreement and are never read again, and the date is still accepted only when
    every print scale gives the same text. Returns how many views were read again.

    render(region, turn, scale) -> view, when given: a view that still gives nothing in the expected form is replaced
    by the same print at the next unused size of CONFIRM_SCALES (live 2026-11-22, result 619: at 1.15 Tesseract read
    the sticker as 7128/2026, '1' for '/', at every try; at 0.85, 1.0, 1.3 and 0.75 it read 7/28/2026). Two print
    sizes must still give the same text, and a size that gives another text in the expected form is a disagreement,
    so a wrong date needs two sizes to misread it the same way, as before."""
    groups: dict[tuple[int, int], list[int]] = {}
    for i, r in enumerate(readings):
        groups.setdefault((r.region, r.turn), []).append(i)
    again = 0
    for (region, _), idxs in groups.items():
        if regions is not None and region not in regions:
            continue
        keys = [reading_key(readings[i], pattern, regex) for i in idxs]
        if None not in keys or len(set(keys) - {None}) != 1:
            continue                        # nothing missing, nothing read at all, or two different texts
        for i, key in zip(idxs, keys):
            if key is not None or i >= len(views):
                continue
            try:
                words, _ = run_tesseract(views[i], psm, allow, timeout_s)
            except OcrError:
                return again                # the shared read's verdict stands
            r = readings[i]
            text = words_text(words)
            conf = float(np.mean([w.conf for w in words])) if words else 0.0
            readings[i] = Reading(r.region, r.turn, text, conf, text_matches(text, pattern, regex),
                                  parse_date_time(text), r.variant)
            again += 1
            if render is None or reading_key(readings[i], pattern, regex) is not None:
                continue
            used = {readings[j].variant for j in idxs}
            for variant in range(len(CONFIRM_SCALES)):
                if variant in used:
                    continue
                try:
                    words, _ = run_tesseract(render(region, r.turn, CONFIRM_SCALES[variant]), psm, allow, timeout_s)
                except OcrError:
                    return again
                text = words_text(words)
                conf = float(np.mean([w.conf for w in words])) if words else 0.0
                extra = Reading(r.region, r.turn, text, conf, text_matches(text, pattern, regex),
                                parse_date_time(text), variant)
                again += 1
                if reading_key(extra, pattern, regex) is not None:
                    readings[i] = extra          # agrees: confirmed by two sizes; another text: a disagreement
                    break
    return again


def unconfirmed_regions(readings: list[Reading], pattern: str, regex: re.Pattern[str] | None,
                        need: int) -> dict[int, list[str]]:
    """confirm >= 2: region -> its disagreements, for every region where some print scale gave the expected form but
    no orientation of the region came out the same at every scale. One such region makes the read NG 24, even when
    another region is confirmed (lane REVIEW F1, 2026-11-22)."""
    groups: dict[tuple[int, int], list[Reading]] = {}
    for r in readings:
        groups.setdefault((r.region, r.turn), []).append(r)
    confirmed: set[int] = set()
    disagree: dict[int, list[str]] = {}
    for (region, _), rs in groups.items():
        keys = [reading_key(r, pattern, regex) for r in sorted(rs, key=lambda r: r.variant)]
        if len(rs) >= need and keys[0] is not None and all(k == keys[0] for k in keys):
            confirmed.add(region)
        elif any(k is not None for k in keys):
            disagree.setdefault(region, []).append(" vs ".join(k or "(no match)" for k in keys))
    return {region: ds for region, ds in sorted(disagree.items()) if region not in confirmed}


def latest_summary(readings: list[Reading], regions: int) -> tuple[Reading | None, bool]:
    """The reading with the newest date-time, and whether that is certain: every region gave a date, the newest
    has a time, and no other label of the same day lacks its time (else a newer one may be among them)."""
    dated = [r for r in readings if r.parsed.get("when") is not None]
    if not dated:
        return None, False
    newest = max(dated, key=lambda r: r.parsed["when"])
    complete = len(dated) == regions and newest.parsed.get("time") is not None
    for r in dated:
        if r is not newest and r.parsed["when"].date() == newest.parsed["when"].date() and r.parsed.get("time") is None:
            complete = False
    return newest, complete


def whole_region(w: int, h: int, angle: float) -> TextRegion:
    """The whole crop as one region turned by angle (the rotated rectangle that covers it)."""
    a = math.radians(angle)
    c, s = abs(math.cos(a)), abs(math.sin(a))
    return TextRegion((w - 1) / 2.0, (h - 1) / 2.0, w * c + h * s, w * s + h * c, angle)


# ------------------------------------------------------------------------------------------------ tool
@register_tool
class TextRead(BaseTool):
    """text.read - read printed text (OCR, Tesseract CLI) and check it against a pattern.

    search: roi = read the ROI as one block of text (deskewed from its text-line angle); labels = find the paper
    labels in the ROI and read each one (labels may be crossed or upside down). orientation: auto = the two
    directions along the text line (plus 90/270 when the line angle is unclear), upright = as seen, all = 0, 90,
    180 and 270. All views are read in one Tesseract call; see the module notes.
    charset: allow-list preset (any, dates = digits / : A P M, digits, alnum, label); allow (text) overrides it.
    pattern: any (some text), date (m/d/yyyy), time (h:mm[:ss] AM/PM), date_time (both), regex (expected_regex,
    searched in the reading). presence: required (no text is NG) or if_present (no text is OK, for a label tour).
    On an aimed close-up it works exactly like code.read: give the tool the aimed camera role (CameraRole.aim)
    whose target is a code.find (kinds = labels) on the overview.
    Values: count (regions with text), matches (regions in the expected form), confidence (Tesseract word
    confidence 0-100 of the chosen reading), regions (labels found; 1 in roi mode), angle_deg, ocr_ms, text (the
    newest / best reading), texts (every region, ' | '), date, time, latest (newest date-time over all labels),
    latest_complete (yes / no).
    Reasons: 1-4 value out of limits; 20 no text read (label missing, blurred, too small or the ROI is off it);
    21 text read but not in the expected form (wrong or damaged label); 22 OCR not available, failed or too slow
    (ERROR: check the Tesseract install); 23 no paper label in the ROI (labels mode).
    """

    TYPE = "text.read"
    LABEL = "Text reader (OCR)"
    CATEGORY = "identify"
    DESCRIPTION = "Reads printed text such as label dates and checks it against a pattern (Tesseract OCR)."
    PARAMS = (
        ParamSpec("search", "enum", "roi", "Read the ROI as one block, or find paper labels in it and read each",
                  choices=SEARCH_MODES),
        ParamSpec("orientation", "enum", "auto", "auto: along the text line, both ways; upright: as seen; all: 0/90/"
                  "180/270", choices=ORIENTATIONS),
        ParamSpec("charset", "enum", "any", "Characters Tesseract may return", choices=tuple(CHARSETS)),
        ParamSpec("allow", "str", None, "Custom allowed characters (overrides charset)", nullable=True),
        ParamSpec("pattern", "enum", "any", "Expected form of the text", choices=PATTERNS),
        ParamSpec("expected_regex", "str", None, "Regular expression searched in the text (pattern = regex)",
                  nullable=True),
        ParamSpec("presence", "enum", "required", "required: no text is NG; if_present: no text is OK",
                  choices=PRESENCE_MODES),
        ParamSpec("char_height_px", "float", 32.0, "Capital height the print is scaled to before OCR", "px",
                  minimum=12.0, maximum=80.0),
        ParamSpec("min_label_px", "float", 24.0, "Smallest label width (short side) in labels mode", "px",
                  minimum=8.0),
        ParamSpec("max_labels", "int", 4, "Most labels read in one ROI", minimum=1, maximum=8),
        ParamSpec("psm", "int", 6, "Tesseract page segmentation mode (6 = block of text, 11 = sparse text)",
                  minimum=3, maximum=13),
        ParamSpec("timeout_s", "float", 5.0, "Longest OCR call before the read fails", "s", minimum=0.5,
                  maximum=30.0),
        ParamSpec("paper_only", "bool", False, "Labels mode, sticker mode for die-cut stickers with rounded corners on a "
                  "dark part: paint what lies outside the paper before reading; NG 26 when print runs off the paper "
                  "or the sticker's rounded corners do not show at both ends (shadow, fold or something over it)"),
        ParamSpec("all_labels_read", "bool", False, "Labels mode: every label at least half as large as the largest "
                  "one must give a reading in the expected form, else NG 21 (an unreadable newer sticker cannot hide "
                  "behind an older one); smaller bright parts such as clips are not labels here"),
        ParamSpec("date_max_future_days", "float", None, "A date more than this many whole calendar days after today "
                  "is NG 25 (a misread or a wrong sticker; 1 allows tomorrow's date); empty = no check. Needs pattern "
                  "date or date_time", "days", minimum=0.0, nullable=True),
        ParamSpec("date_max_age_days", "float", None, "A date more than this many whole calendar days before today is "
                  "NG 25; empty = no check. Needs pattern date or date_time", "days", minimum=0.0, nullable=True),
        ParamSpec("confirm", "int", 1, "Reads that must agree before text is accepted: 2 = every region is also read "
                  "at a second print scale and the date (or regex match) must come out the same, else NG 24",
                  minimum=1, maximum=len(CONFIRM_SCALES)),
    )
    VALUES = (
        ValueSpec("count", "", "Regions with text", action="Label missing or unreadable: check the part."),
        ValueSpec("matches", "", "Regions whose text has the expected form",
                  action="Wrong or damaged label: check the label."),
        ValueSpec("confidence", "", "OCR confidence of the chosen reading (0-100)",
                  action="Print hard to read: check focus, light and the label."),
        ValueSpec("regions", "", "Labels found (1 in roi mode)", action="Missing or extra label: check the part."),
        ValueSpec("angle_deg", "deg", "Turn applied to read the chosen region"),
        ValueSpec("ocr_ms", "ms", "Time of the Tesseract call"),
        ValueSpec("text", "", "Chosen reading (the newest label when dates are read)", numeric=False),
        ValueSpec("texts", "", "Every region's reading (' | ' between regions)", numeric=False),
        ValueSpec("date", "", "Date in the chosen reading (m/d/yyyy)", numeric=False),
        ValueSpec("time", "", "Time in the chosen reading (h:mm:ss AM/PM)", numeric=False),
        ValueSpec("latest", "", "Newest date and time over all labels", numeric=False),
        ValueSpec("latest_complete", "", "yes when every label gave a date (the newest cannot be hidden)",
                  numeric=False),
        ValueSpec("print_edge_px", "px", "Sticker mode: closest approach of the print to the sticker's edge (NG 26 at "
                  "4 px or less)"),
        ValueSpec("labels_checked", "", "all_labels_read: labels that had to give a reading"),
        ValueSpec("rereads", "", "confirm >= 2: views read again on their own because the shared read gave nothing "
                  "for them while the other print scales agreed"),
        ValueSpec("date_age_days", "days", "Days from the chosen date to today (negative: in the future); set when a "
                  "date range is checked"),
        ValueSpec("confirmed", "", "confirm >= 2: yes when the accepted reading came out the same at every print "
                  "scale", numeric=False),
    )
    REASONS = {
        R_NO_TEXT: ("No text read", "Label missing, blurred or too small, or the ROI is off the label: check the part "
                                    "and the close-up."),
        R_NO_MATCH: ("Text not in the expected form", "Wrong or damaged label: check the label and the print."),
        R_OCR: ("OCR not available or failed", "Check the Tesseract installation on the station PC."),
        R_NO_LABEL: ("No label found", "Label missing or outside the ROI: check the part and the ROI."),
        R_CUT_PRINT: ("Print may be cut off", "Print runs off the sticker, or the sticker's edge does not show at both "
                                              "ends (shadow, fold or something over it): a character may be cut off "
                                              "(12/28 reads as 2/28). Check the sticker by eye and what covers it."),
        R_DATE_RANGE: ("Date out of range", "The date is in the future or older than allowed: check the sticker and the "
                                            "sticker printer's clock; set the part aside for quality."),
        R_UNCONFIRMED: ("Reading not confirmed", ("Two reads of the same print disagree: check the print, focus "
                                                  "and light; set the part aside for a manual check.")),
    }

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        regex = None
        if params["pattern"] == "regex":
            if not params["expected_regex"]:
                raise ParamError("pattern 'regex' needs expected_regex")
            try:
                regex = re.compile(params["expected_regex"])
            except re.error as exc:
                raise ParamError(f"expected_regex is not a valid regular expression: {exc}") from exc
        if (params["date_max_future_days"] is not None or params["date_max_age_days"] is not None) \
                and params["pattern"] not in ("date", "date_time"):
            raise ParamError("date_max_future_days / date_max_age_days need pattern date or date_time")
        region = self.region(ctx, img, out)
        gray = img.gray_u8(region.box)
        x0, y0 = region.box[0], region.box[1]
        orientation = params["orientation"]
        if params["search"] == "labels":
            regions = find_labels(gray, params["min_label_px"], params["max_labels"])
            out.set("regions", len(regions))
            if not regions:
                out.set("count", 0)
                if params["presence"] == "if_present":
                    return
                raise ToolFailure(ToolStatus.NG, R_NO_LABEL, "no paper label in the ROI")
            turns: tuple[int, ...] = {"auto": (0, 180), "upright": (0,), "all": (0, 90, 180, 270)}[orientation]
            margin = 0.0
            paper = bool(params["paper_only"])
        else:
            h, w = gray.shape
            angle, strength = (0.0, 99.0) if orientation == "upright" else text_angle(gray)
            regions = [whole_region(w, h, angle)]
            out.set("regions", 1)
            turns = (0,) if orientation == "upright" else (0, 180) if orientation == "auto" and strength >= 1.5 \
                else (0, 90, 180, 270)
            margin = 4.0
            paper = False
        scales = CONFIRM_SCALES[:params["confirm"]]
        views, keys = [], []
        cut: set[int] = set()
        prints: dict[int, np.ndarray] = {}
        raws: dict[int, np.ndarray] = {}
        for index, reg in enumerate(regions):
            patch = upright(gray, reg, 0, margin)
            if paper:
                raws[index] = patch
                if print_runs_off(patch) or not die_cut_ends(patch):
                    cut.add(index)
                patch = paper_only(patch)
            prints[index] = patch
            for variant, scale in enumerate(scales):
                clean = clean_view(patch, params["char_height_px"] * scale)
                for turn in turns:
                    views.append(turn_view(clean, turn))
                    keys.append((index, turn, variant))
        same_size: set[int] = set()
        if len(scales) > 1:      # lane REVIEW2 R5: two "print sizes" that are the same picture confirm nothing
            for index, p in prints.items():
                sizes = [round(print_factor(p, params["char_height_px"] * s), 2) for s in CONFIRM_SCALES]
                if len(set(sizes)) < len(sizes):
                    same_size.add(index)
        picture, spans = stack_views(views)
        allow = params["allow"] if params["allow"] is not None else CHARSETS[params["charset"]]
        try:
            words, ms = run_tesseract(picture, params["psm"], allow, params["timeout_s"])
        except OcrError as exc:
            raise ToolFailure(ToolStatus.ERROR, R_OCR, str(exc)) from exc
        out.set("ocr_ms", ms)
        readings = []
        for (index, turn, variant), (top, bottom) in zip(keys, spans):
            mine = [w for w in words if top <= w.top + w.height / 2.0 < bottom]
            text = words_text(mine)
            conf = float(np.mean([w.conf for w in mine])) if mine else 0.0
            readings.append(Reading(index, turn, text, conf, text_matches(text, params["pattern"], regex),
                                    parse_date_time(text), variant))
        chosen = [r for r in best_per_region(readings) if r.text]
        if len(scales) > 1:
            confirmed, disagree = confirmed_readings(readings, params["pattern"], regex, len(scales))
            bad = unconfirmed_regions(readings, params["pattern"], regex, len(scales))
            if bad:
                again = reread_unmatched(views, readings, params["pattern"], regex, params["psm"], allow,
                                         params["timeout_s"], regions=set(bad),
                                         render=lambda region, turn, scale: turn_view(
                                             clean_view(prints[region], params["char_height_px"] * scale), turn))
                if again:
                    out.set("rereads", again)
                    confirmed, disagree = confirmed_readings(readings, params["pattern"], regex, len(scales))
                    bad = unconfirmed_regions(readings, params["pattern"], regex, len(scales))
                    chosen = [r for r in best_per_region(readings) if r.text]
            out.set("confirmed", "yes" if confirmed and not bad else "no")
            if bad:
                # any region whose print scales disagree and that has no confirmed reading is NG, even when another
                # region is confirmed (lane REVIEW F1: a confirmed old sticker hid a newer one read 9/4 vs 9/7)
                disagree = [d for ds in bad.values() for d in ds]
                out.set("count", len(chosen))
                out.set("matches", 0)
                out.set("texts", " | ".join(r.text for r in chosen))
                raise ToolFailure(ToolStatus.NG, R_UNCONFIRMED, "reads at different print scales disagree: "
                                  + "; ".join(disagree))
            if confirmed:
                chosen = confirmed
        for i, reg in enumerate(regions):
            hit = next((r for r in chosen if r.region == i), None)
            out.draw("polygon", reg.corners() + np.array([x0, y0]), hit.text[:40] if hit else "no text",
                     style=None if hit is not None and hit.matched else "warn")
        out.set("count", len(chosen))
        out.set("matches", sum(1 for r in chosen if r.matched))
        out.set("texts", " | ".join(r.text for r in chosen))
        if not chosen:
            if params["presence"] == "if_present":
                return
            raise ToolFailure(ToolStatus.NG, R_NO_TEXT, f"nothing legible in {len(regions)} region(s)")
        must = list(range(len(regions)))
        if params["search"] == "labels" and params["all_labels_read"]:
            # lane REVIEW2 R4: every label of a sticker's size must give a reading; one that gives none (smeared,
            # half covered) could be the newest, and the part must not pass on an older label's date
            biggest = max(r.length * r.width for r in regions)
            must = [i for i, r in enumerate(regions) if r.length * r.width >= 0.5 * biggest]
            out.set("labels_checked", len(must))
            read_ok = {r.region for r in chosen if r.matched}
            missing = [i for i in must if i not in read_ok]
            if missing:
                raise ToolFailure(ToolStatus.NG, R_NO_MATCH, f"{len(missing)} of {len(must)} label(s) gave no reading in "
                                  "the expected form: an unreadable label may be the newest")
            if any(i in cut for i in must):
                raise ToolFailure(ToolStatus.NG, R_CUT_PRINT, "a label's print may be cut off: its edge does not show "
                                  "all round")
        newest, complete = latest_summary([r for r in chosen if r.region in must], len(must))
        if newest is not None:
            out.set("latest", " ".join(v for v in (newest.parsed["date"], newest.parsed["time"]) if v))
            out.set("latest_complete", "yes" if complete else "no")
        pick = newest or next((r for r in chosen if r.matched), None) or max(chosen, key=lambda r: r.conf)
        out.set("text", pick.text)
        out.set("date", pick.parsed.get("date"))
        out.set("time", pick.parsed.get("time"))
        out.set("confidence", pick.conf)
        out.set("angle_deg", ((regions[pick.region].angle + pick.turn + 180.0) % 360.0) - 180.0)
        if params["pattern"] != "any" and not any(r.matched for r in chosen):
            raise ToolFailure(ToolStatus.NG, R_NO_MATCH, f"read {' | '.join(r.text for r in chosen)!r}")
        if pick.region in raws:
            edge = print_edge_px(raws[pick.region])
            if edge is not None:
                out.set("print_edge_px", edge)
        if pick.region in cut:
            raise ToolFailure(ToolStatus.NG, R_CUT_PRINT, f"read {pick.text!r}, but print runs off the sticker or its "
                              "edge does not show at both ends: a character may be cut off")
        if pick.region in same_size:
            raise ToolFailure(ToolStatus.NG, R_UNCONFIRMED, f"read {pick.text!r}, but the print could not be read at two "
                              "different sizes (print too large or too small, or no character-sized print)")
        when = pick.parsed.get("when")
        future, oldest = params["date_max_future_days"], params["date_max_age_days"]
        if when is None and (future is not None or oldest is not None):
            raise ToolFailure(ToolStatus.NG, R_DATE_RANGE, f"no valid date in {pick.text!r} to check the date range")
        if when is not None and (future is not None or oldest is not None):
            # 2026-11-22 ("no false positives"): a well-printed but impossible date no longer passes on its form alone
            age = (_today() - when.date()).days
            out.set("date_age_days", float(age))
            if future is not None and -age > future:
                raise ToolFailure(ToolStatus.NG, R_DATE_RANGE, f"the date {pick.parsed['date']} is {-age} day(s) in the "
                                  f"future (at most {future:g} allowed)")
            if oldest is not None and age > oldest:
                raise ToolFailure(ToolStatus.NG, R_DATE_RANGE, f"the date {pick.parsed['date']} is {age} days old "
                                  f"(at most {oldest:g} allowed)")


from . import labelread as _labelread  # noqa: E402,F401 - registers label.read (lane LABEL)
