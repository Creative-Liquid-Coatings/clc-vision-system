"""Engineering drawings on the Inspect workspace (2026-11-25, lane DRAW).

- import: DXF (ASCII), SVG and pictures of drawings -> one model (model.py) in millimetres, y down;
- compare(image, drawing, ...): align the drawing with the part (similarity, optionally mirrored) and measure outline
  deviations, missing / extra holes and slots, missing / extra material (compare.py);
- reverse(image, partmap=...): a measured drawing of a part without a drawing, as DXF (R12) and SVG (reverse.py);
- DrawingStore: uploaded drawings under <data_dir>/drawings (store.py); get_drawings(ctx) gives the one of an app.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .compare import compare, render_overlay
from .model import DrawingError
from .reverse import drawing_svg, reverse, to_dxf, to_svg
from .store import DrawingNotFound, DrawingStore, parse_drawing

__all__ = ["DrawingError", "DrawingNotFound", "DrawingStore", "compare", "drawing_svg", "get_drawings",
           "parse_drawing", "render_overlay", "reverse", "to_dxf", "to_svg"]

_lock = threading.Lock()
_stores: dict[str, DrawingStore] = {}


def get_drawings(ctx: Any) -> DrawingStore:
    from .. import data_dir_of
    root = str((Path(data_dir_of(ctx)) / "drawings").resolve())
    with _lock:
        st = _stores.get(root)
        if st is None:
            st = _stores[root] = DrawingStore(root)
        return st
