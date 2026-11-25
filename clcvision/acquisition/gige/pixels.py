"""Pixel formats of GigE Vision payloads (PFNC codes) and their conversion to frame images.

Why a table plus small numpy routines: the leader of every GVSP block carries the 32-bit PFNC pixel-format code, so
conversion keys on that code, not on a GenApi string. Output follows the frame contract of the other drivers
(gentl.py, pylon.py): mono 8-bit -> uint8; mono 10/12/14/16-bit -> uint16 MSB-aligned (bit depth reported
separately); Bayer, RGB, BGR and YUV -> BGR uint8. Packed formats come in two flavours:

* GigE Vision legacy "Packed" (Mono10Packed, Mono12Packed, Bayer..10Packed/12Packed): 2 pixels in 3 bytes, the
  high bits of each pixel in bytes 0 and 2, the low bits shared in byte 1 (GigE Vision 1.2, pixel formats annex).
* PFNC "p" formats (Mono10p, Mono12p, Bayer..10p/12p): a little-endian bit stream, pixel 0 in the lowest bits.

Unpacked deep formats (Mono10/12/16, Bayer..10/12/16) are little-endian 16-bit words (the GigE Vision default).
encode() is the exact inverse, used by the emulator and the tests (raw values in, wire bytes out).

GenICam Bayer names describe the top-left 2x2 cell (BayerRG: R at (0,0)); OpenCV names the pattern one pixel
further, so BayerRG maps to COLOR_BayerBG2BGR (same mapping as gentl.py, verified against pylon's converter and by
tests/test_gige_pixels.py with flat colour patches).
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class PixelFormat:
    name: str
    code: int            # PFNC / GigE Vision pixel format id
    bits: int            # significant bits per pixel (per component)
    storage: str         # "u8" | "u16" | "gev_packed" | "pfnc_p" | "rgb8" | "bgr8" | "uyvy" | "yuyv"
    bayer: str | None = None   # "RG" | "GR" | "GB" | "BG" for raw Bayer formats

    @property
    def bits_per_pixel(self) -> int:
        """Bits one pixel occupies on the wire (all components)."""
        return {"u8": 8, "u16": 16, "gev_packed": 12, "rgb8": 24, "bgr8": 24, "uyvy": 16, "yuyv": 16}.get(
            self.storage, self.bits)

    @property
    def colour(self) -> bool:
        return self.bayer is not None or self.storage in ("rgb8", "bgr8", "uyvy", "yuyv")

    @property
    def pixel_multiple(self) -> int:
        """Pixel count granularity of packed formats (whole bytes per group)."""
        if self.storage == "gev_packed" or (self.storage == "pfnc_p" and self.bits == 12):
            return 2
        if self.storage == "pfnc_p":
            return 4
        return 1


_FORMATS: list[PixelFormat] = [
    PixelFormat("Mono8", 0x01080001, 8, "u8"),
    PixelFormat("Mono10", 0x01100003, 10, "u16"),
    PixelFormat("Mono10Packed", 0x010C0004, 10, "gev_packed"),
    PixelFormat("Mono12", 0x01100005, 12, "u16"),
    PixelFormat("Mono12Packed", 0x010C0006, 12, "gev_packed"),
    PixelFormat("Mono14", 0x01100025, 14, "u16"),
    PixelFormat("Mono16", 0x01100007, 16, "u16"),
    PixelFormat("Mono10p", 0x010A0046, 10, "pfnc_p"),
    PixelFormat("Mono12p", 0x010C0047, 12, "pfnc_p"),
    PixelFormat("RGB8", 0x02180014, 8, "rgb8"),
    PixelFormat("BGR8", 0x02180015, 8, "bgr8"),
    PixelFormat("YUV422_8_UYVY", 0x0210001F, 8, "uyvy"),   # also known as YUV422Packed (GigE Vision 1.x)
    PixelFormat("YUV422_8", 0x02100032, 8, "yuyv"),        # YUYV order
]
_BAYER_CODES = {
    # pattern: (8, 10, 12, 16, 10Packed, 12Packed, 10p, 12p)
    "GR": (0x01080008, 0x0110000C, 0x01100010, 0x0110002E, 0x010C0026, 0x010C002A, 0x010A0056, 0x010C0057),
    "RG": (0x01080009, 0x0110000D, 0x01100011, 0x0110002F, 0x010C0027, 0x010C002B, 0x010A0058, 0x010C0059),
    "GB": (0x0108000A, 0x0110000E, 0x01100012, 0x01100030, 0x010C0028, 0x010C002C, 0x010A0054, 0x010C0055),
    "BG": (0x0108000B, 0x0110000F, 0x01100013, 0x01100031, 0x010C0029, 0x010C002D, 0x010A0052, 0x010C0053),
}
for _pat, (_c8, _c10, _c12, _c16, _c10pk, _c12pk, _c10p, _c12p) in _BAYER_CODES.items():
    _FORMATS += [
        PixelFormat(f"Bayer{_pat}8", _c8, 8, "u8", _pat),
        PixelFormat(f"Bayer{_pat}10", _c10, 10, "u16", _pat),
        PixelFormat(f"Bayer{_pat}12", _c12, 12, "u16", _pat),
        PixelFormat(f"Bayer{_pat}16", _c16, 16, "u16", _pat),
        PixelFormat(f"Bayer{_pat}10Packed", _c10pk, 10, "gev_packed", _pat),
        PixelFormat(f"Bayer{_pat}12Packed", _c12pk, 12, "gev_packed", _pat),
        PixelFormat(f"Bayer{_pat}10p", _c10p, 10, "pfnc_p", _pat),
        PixelFormat(f"Bayer{_pat}12p", _c12p, 12, "pfnc_p", _pat),
    ]

BY_CODE: dict[int, PixelFormat] = {f.code: f for f in _FORMATS}
BY_NAME: dict[str, PixelFormat] = {f.name: f for f in _FORMATS}
BY_NAME["YUV422Packed"] = BY_NAME["YUV422_8_UYVY"]
BY_NAME["RGB8Packed"] = BY_NAME["RGB8"]
BY_NAME["BGR8Packed"] = BY_NAME["BGR8"]

# GenICam Bayer pattern -> OpenCV demosaicing code (OpenCV names the pattern of the second row/column).
_CV_BAYER = {"RG": cv2.COLOR_BayerBG2BGR, "BG": cv2.COLOR_BayerRG2BGR, "GR": cv2.COLOR_BayerGB2BGR,
             "GB": cv2.COLOR_BayerGR2BGR}


class PixelFormatError(ValueError):
    """The payload cannot be turned into an image (unknown format, wrong size)."""


def lookup(fmt: int | str) -> PixelFormat:
    found = BY_CODE.get(fmt) if isinstance(fmt, int) else BY_NAME.get(str(fmt))
    if found is None:
        text = f"0x{fmt:08X}" if isinstance(fmt, int) else repr(fmt)
        raise PixelFormatError(f"pixel format {text} is not supported by the built-in GigE Vision driver")
    return found


def name_of(code: int) -> str:
    pf = BY_CODE.get(int(code))
    return pf.name if pf else f"0x{int(code):08X}"


def payload_bytes(fmt: int | str, width: int, height: int) -> int:
    """Image bytes on the wire for width x height pixels (no line padding)."""
    pf = lookup(fmt)
    return (int(width) * int(height) * pf.bits_per_pixel + 7) // 8


# ----------------------------------------------------------------------------------------------- decoding

def _unpack_gev(raw: np.ndarray, bits: int, count: int) -> np.ndarray:
    b = raw[: (count // 2) * 3].reshape(-1, 3).astype(np.uint16)
    out = np.empty((b.shape[0], 2), np.uint16)
    if bits == 12:
        out[:, 0] = (b[:, 0] << 4) | (b[:, 1] & 0x0F)
        out[:, 1] = (b[:, 2] << 4) | (b[:, 1] >> 4)
    else:
        out[:, 0] = (b[:, 0] << 2) | (b[:, 1] & 0x03)
        out[:, 1] = (b[:, 2] << 2) | ((b[:, 1] >> 4) & 0x03)
    return out.reshape(-1)


def _unpack_p(raw: np.ndarray, bits: int, count: int) -> np.ndarray:
    if bits == 12:
        b = raw[: (count // 2) * 3].reshape(-1, 3).astype(np.uint16)
        out = np.empty((b.shape[0], 2), np.uint16)
        out[:, 0] = b[:, 0] | ((b[:, 1] & 0x0F) << 8)
        out[:, 1] = (b[:, 1] >> 4) | (b[:, 2] << 4)
        return out.reshape(-1)
    b = raw[: (count // 4) * 5].reshape(-1, 5).astype(np.uint16)
    out = np.empty((b.shape[0], 4), np.uint16)
    out[:, 0] = b[:, 0] | ((b[:, 1] & 0x03) << 8)
    out[:, 1] = (b[:, 1] >> 2) | ((b[:, 2] & 0x0F) << 6)
    out[:, 2] = (b[:, 2] >> 4) | ((b[:, 3] & 0x3F) << 4)
    out[:, 3] = (b[:, 3] >> 6) | (b[:, 4] << 2)
    return out.reshape(-1)


def _flat(data: bytes | bytearray | memoryview | np.ndarray, line_bytes: int, height: int,
          padding_x: int) -> np.ndarray:
    """The image bytes without line padding, as a flat uint8 array (a view when no padding is present)."""
    raw = data.reshape(-1).view(np.uint8) if isinstance(data, np.ndarray) else np.frombuffer(data, dtype=np.uint8)
    stride = line_bytes + int(padding_x)
    need = stride * height - int(padding_x)
    if raw.size < need:
        raise PixelFormatError(f"payload has {raw.size} bytes, the image needs {need}")
    if padding_x:
        padded = np.zeros(stride * height, np.uint8)
        padded[:need] = raw[:need]
        return np.ascontiguousarray(padded.reshape(height, stride)[:, :line_bytes]).reshape(-1)
    return raw[: line_bytes * height]


def deep_values(data: bytes | bytearray | memoryview | np.ndarray, width: int, height: int, fmt: int | str,
                padding_x: int = 0) -> np.ndarray:
    """Raw pixel values (uint8 for 8-bit, uint16 right-aligned otherwise) as a (h, w[, c]) array, before demosaicing
    or colour conversion. Used for bit-exact comparisons."""
    pf = lookup(fmt)
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise PixelFormatError(f"invalid image size {w}x{h}")
    if (w * h) % pf.pixel_multiple:
        raise PixelFormatError(f"{pf.name} needs a pixel count divisible by {pf.pixel_multiple}")
    line_bits = w * pf.bits_per_pixel
    if padding_x:
        if line_bits % 8:
            raise PixelFormatError(f"{pf.name}: line padding needs byte-aligned lines")
        flat = _flat(data, line_bits // 8, h, padding_x)
    else:
        flat = _flat(data, payload_bytes(pf.code, w, h), 1, 0)
    if pf.storage == "u8":
        return flat.reshape(h, w).copy()
    if pf.storage == "u16":
        return flat.view("<u2").reshape(h, w).astype(np.uint16)
    if pf.storage == "gev_packed":
        return _unpack_gev(flat, pf.bits, w * h).reshape(h, w)
    if pf.storage == "pfnc_p":
        return _unpack_p(flat, pf.bits, w * h).reshape(h, w)
    if pf.storage in ("rgb8", "bgr8"):
        return flat.reshape(h, w, 3).copy()
    return flat.reshape(h, w, 2).copy()     # uyvy / yuyv


def convert(data: bytes | bytearray | memoryview | np.ndarray, width: int, height: int, fmt: int | str,
            padding_x: int = 0) -> tuple[np.ndarray, int]:
    """Payload -> (frame image, significant bit depth). Raises PixelFormatError for unknown formats or short data."""
    pf = lookup(fmt)
    values = deep_values(data, width, height, pf.code, padding_x)
    if pf.bayer is not None:
        if pf.bits > 8:
            aligned = (values.astype(np.uint16) << (16 - pf.bits)).astype(np.uint16)
            bgr16 = cv2.cvtColor(aligned, _CV_BAYER[pf.bayer])
            return (bgr16 >> 8).astype(np.uint8), pf.bits
        return cv2.cvtColor(values, _CV_BAYER[pf.bayer]), 8
    if pf.storage == "rgb8":
        return cv2.cvtColor(values, cv2.COLOR_RGB2BGR), 8
    if pf.storage == "bgr8":
        return values, 8
    if pf.storage == "uyvy":
        return cv2.cvtColor(values, cv2.COLOR_YUV2BGR_UYVY), 8
    if pf.storage == "yuyv":
        return cv2.cvtColor(values, cv2.COLOR_YUV2BGR_YUYV), 8
    if pf.bits == 8:
        return values, 8
    return (values.astype(np.uint16) << (16 - pf.bits)).astype(np.uint16), pf.bits


# ----------------------------------------------------------------------------------------------- encoding

def _pack_gev(v: np.ndarray, bits: int) -> bytes:
    p = v.reshape(-1, 2).astype(np.uint16)
    out = np.empty((p.shape[0], 3), np.uint8)
    if bits == 12:
        out[:, 0] = p[:, 0] >> 4
        out[:, 1] = (p[:, 0] & 0x0F) | ((p[:, 1] & 0x0F) << 4)
        out[:, 2] = p[:, 1] >> 4
    else:
        out[:, 0] = p[:, 0] >> 2
        out[:, 1] = (p[:, 0] & 0x03) | ((p[:, 1] & 0x03) << 4)
        out[:, 2] = p[:, 1] >> 2
    return out.tobytes()


def _pack_p(v: np.ndarray, bits: int) -> bytes:
    if bits == 12:
        p = v.reshape(-1, 2).astype(np.uint16)
        out = np.empty((p.shape[0], 3), np.uint8)
        out[:, 0] = p[:, 0] & 0xFF
        out[:, 1] = (p[:, 0] >> 8) | ((p[:, 1] & 0x0F) << 4)
        out[:, 2] = p[:, 1] >> 4
        return out.tobytes()
    p = v.reshape(-1, 4).astype(np.uint16)
    out = np.empty((p.shape[0], 5), np.uint8)
    out[:, 0] = p[:, 0] & 0xFF
    out[:, 1] = (p[:, 0] >> 8) | ((p[:, 1] & 0x3F) << 2)
    out[:, 2] = (p[:, 1] >> 6) | ((p[:, 2] & 0x0F) << 4)
    out[:, 3] = (p[:, 2] >> 4) | ((p[:, 3] & 0x03) << 6)
    out[:, 4] = p[:, 3] >> 2
    return out.tobytes()


def encode(values: np.ndarray, fmt: int | str) -> bytes:
    """Wire bytes for raw values: (h, w) right-aligned values for mono/Bayer, (h, w, 3) BGR uint8 for RGB8/BGR8/YUV.

    Values above the format's bit depth are masked. YUV formats are produced from BGR with OpenCV's converter.
    """
    pf = lookup(fmt)
    if pf.storage in ("rgb8", "bgr8", "uyvy", "yuyv"):
        bgr = np.asarray(values, dtype=np.uint8)
        if bgr.ndim != 3 or bgr.shape[2] != 3:
            raise PixelFormatError(f"{pf.name} needs a BGR image")
        if pf.storage == "bgr8":
            return bgr.tobytes()
        if pf.storage == "rgb8":
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).tobytes()
        code = cv2.COLOR_BGR2YUV_UYVY if pf.storage == "uyvy" else cv2.COLOR_BGR2YUV_YUYV
        return cv2.cvtColor(bgr, code).tobytes()
    v = np.asarray(values).astype(np.uint32) & ((1 << pf.bits) - 1)
    if v.size % pf.pixel_multiple:
        raise PixelFormatError(f"{pf.name} needs a pixel count divisible by {pf.pixel_multiple}")
    if pf.storage == "u8":
        return v.astype(np.uint8).tobytes()
    if pf.storage == "u16":
        return v.astype("<u2").tobytes()
    if pf.storage == "gev_packed":
        return _pack_gev(v.reshape(-1), pf.bits)
    return _pack_p(v.reshape(-1), pf.bits)


def mosaic(bgr: np.ndarray, pattern: str) -> np.ndarray:
    """Sample a BGR image into a Bayer mosaic with the GenICam pattern of the top-left cell (test patterns)."""
    h, w = bgr.shape[:2]
    out = np.empty((h, w), bgr.dtype)
    idx = {"R": 2, "G": 1, "B": 0}
    cells = {"RG": ("R", "G", "G", "B"), "GR": ("G", "R", "B", "G"), "GB": ("G", "B", "R", "G"),
             "BG": ("B", "G", "G", "R")}[pattern]
    out[0::2, 0::2] = bgr[0::2, 0::2, idx[cells[0]]]
    out[0::2, 1::2] = bgr[0::2, 1::2, idx[cells[1]]]
    out[1::2, 0::2] = bgr[1::2, 0::2, idx[cells[2]]]
    out[1::2, 1::2] = bgr[1::2, 1::2, idx[cells[3]]]
    return out
