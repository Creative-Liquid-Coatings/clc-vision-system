"""Read-only importers for data exported from the legacy CLC Vision app."""
from .legacy import import_legacy

__all__ = ["import_legacy"]
