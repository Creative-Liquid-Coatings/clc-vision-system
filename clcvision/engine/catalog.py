"""Tool-type catalogue for the program editor: every registered type with its parameter schema."""
from __future__ import annotations

from typing import Any

from .. import tools  # noqa: F401  (importing the package registers every tool type)
from ..tools.base import registered_types
from ..tools.common import TOOL_CLASSES

CATEGORY_ORDER = ("quality", "locate", "presence", "measure", "color", "identify", "defect")


def tool_types() -> list[dict[str, Any]]:
    """[{type, label, category, description, roi_shapes, provides_pose, params[], values[], reasons[],
    default_limits, teachable}] - params carry type/default/description/unit/choices/min/max."""
    from .teach import TEACHABLE_TYPES

    out: list[dict[str, Any]] = []
    for name in registered_types():
        cls = TOOL_CLASSES.get(name)
        if cls is not None:
            entry = cls.describe()
        else:                                     # registered by another lane without a schema
            entry = {"type": name, "label": name, "category": "other", "description": "", "roi_shapes": [],
                     "provides_pose": False, "limit_status": "NG", "params": [], "values": [], "reasons": [],
                     "default_limits": {}}
        entry["teachable"] = name in TEACHABLE_TYPES
        out.append(entry)
    rank = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    out.sort(key=lambda e: (rank.get(e["category"], len(rank)), e["type"]))
    return out
