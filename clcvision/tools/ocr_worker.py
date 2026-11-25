"""Persistent Tesseract for text.read (lane SPEED2, 2026-11-25).

text.read used to start tesseract.exe for every read (~200-550 ms, mostly loading the language model). This module
is a small worker PROCESS that loads libtesseract (the same Tesseract build, next to tesseract.exe) once and then reads
picture after picture through its C API. It stays a separate process on purpose: a crash inside Tesseract ends the
worker, never the station; the next read starts a new worker (and that one read falls back to the command line).

Same text as the command line: the worker makes the calls tesseract.exe makes for "stdin stdout --psm N -l eng
-c tessedit_char_whitelist=... tsv" (page segmentation mode and whitelist set for every picture, TSV of page 0, the
resolution left to Tesseract's own estimate as for a PNG without one). Checked on every Tesseract call of the
regression set (46 calls of the stored station pictures and the synthetic programs): identical words, confidences
and boxes; 552 -> 162 ms per call on the loaded development PC.

Protocol (stdin/stdout, binary): request = 4-byte big-endian length + JSON {"psm", "allow", "w", "h"}, then w*h bytes
of 8-bit grey; reply = 4-byte big-endian length + JSON {"tsv": text} or {"error": text}. First reply after start is
{"ready": true} or {"error": ...}.

Run: python -m clcvision.tools.ocr_worker <folder of libtesseract-5.dll>
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
from typing import Any, BinaryIO

TSV_HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
LIB_NAMES = ("libtesseract-5.dll", "libtesseract-5.5.dll", "libtesseract.so.5", "libtesseract.5.dylib")


def library_path(folder: str) -> str | None:
    for name in LIB_NAMES:
        p = os.path.join(folder, name)
        if os.path.isfile(p):
            return p
    return None


def send(out: BinaryIO, obj: dict[str, Any], payload: bytes = b"") -> None:
    head = json.dumps(obj).encode("utf-8")
    out.write(struct.pack(">I", len(head)) + head + payload)
    out.flush()


def receive(inp: BinaryIO) -> dict[str, Any] | None:
    raw = inp.read(4)
    if len(raw) < 4:
        return None
    (n,) = struct.unpack(">I", raw)
    head = inp.read(n)
    if len(head) < n:
        return None
    return json.loads(head.decode("utf-8"))


class Api:
    """The few TessBaseAPI calls text.read needs."""

    def __init__(self, folder: str) -> None:
        path = library_path(folder)
        if path is None:
            raise OSError(f"no libtesseract in {folder}")
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(folder)
        lib = ctypes.CDLL(path)
        vp, cp, ci = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
        lib.TessBaseAPICreate.restype = vp
        lib.TessBaseAPIInit3.argtypes = [vp, cp, cp]
        lib.TessBaseAPISetPageSegMode.argtypes = [vp, ci]
        lib.TessBaseAPISetVariable.argtypes = [vp, cp, cp]
        lib.TessBaseAPISetImage.argtypes = [vp, vp, ci, ci, ci, ci]
        lib.TessBaseAPIRecognize.argtypes = [vp, vp]
        lib.TessBaseAPIGetTsvText.argtypes = [vp, ci]
        lib.TessBaseAPIGetTsvText.restype = vp
        lib.TessDeleteText.argtypes = [vp]
        lib.TessBaseAPIClear.argtypes = [vp]
        self.lib = lib
        self.api = lib.TessBaseAPICreate()
        tessdata = os.path.join(folder, "tessdata")
        if lib.TessBaseAPIInit3(self.api, tessdata.encode() if os.path.isdir(tessdata) else None, b"eng") != 0:
            raise OSError("Tesseract could not load the English model")
        lib.TessBaseAPISetVariable(self.api, b"tessedit_create_tsv", b"1")       # the "tsv" config of the CLI

    def read(self, data: bytes, w: int, h: int, psm: int, allow: str) -> str:
        lib, api = self.lib, self.api
        lib.TessBaseAPISetPageSegMode(api, int(psm))
        lib.TessBaseAPISetVariable(api, b"tessedit_char_whitelist", (allow or "").encode("utf-8"))
        buf = ctypes.create_string_buffer(data, len(data))
        lib.TessBaseAPISetImage(api, ctypes.cast(buf, ctypes.c_void_p), int(w), int(h), 1, int(w))
        try:
            if lib.TessBaseAPIRecognize(api, None) != 0:
                raise RuntimeError("Tesseract could not read the picture")
            p = lib.TessBaseAPIGetTsvText(api, 0)
            try:
                text = ctypes.string_at(p).decode("utf-8", "replace") if p else ""
            finally:
                if p:
                    lib.TessDeleteText(p)
        finally:
            lib.TessBaseAPIClear(api)
        return TSV_HEADER + text


def main(argv: list[str]) -> int:
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr                     # stray prints must never corrupt the protocol
    try:
        api = Api(argv[0] if argv else "")
    except Exception as exc:  # noqa: BLE001 - reported to the station, which falls back to the command line
        send(out, {"error": f"{type(exc).__name__}: {exc}"})
        return 1
    send(out, {"ready": True})
    while True:
        req = receive(inp)
        if req is None:
            return 0
        w, h = int(req["w"]), int(req["h"])
        data = inp.read(w * h)
        if len(data) < w * h:
            return 0
        try:
            send(out, {"tsv": api.read(data, w, h, int(req["psm"]), str(req.get("allow") or ""))})
        except Exception as exc:  # noqa: BLE001
            send(out, {"error": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
