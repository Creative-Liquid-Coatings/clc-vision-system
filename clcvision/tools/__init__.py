"""Inspection tools. Importing this package registers every tool type (lane N2 keeps the import list current)."""
from .base import ToolContext, create, register, registered_types  # noqa: F401
from . import circle, code, color, compare, edge, locate, presence, quality  # noqa: F401  (registration)
from . import paint, text  # noqa: F401  (registration; lane PAINT-OCR: color.paint, text.read)
from . import cad_tools  # noqa: F401,E402  (lane CAD: locate.cad, inspect.silhouette)
from . import surface  # noqa: F401,E402  (lane DEFECT: surface.scratch, surface.spots, surface.variation)
