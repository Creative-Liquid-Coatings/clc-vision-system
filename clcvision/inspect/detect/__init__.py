"""Part-map detectors (Inspect workspace, 2026-11-25). Each detector takes the prepared Scene and returns part-map
features (image px). partmap.analyze() runs them in parallel threads and times each one."""
from .base import Scene, feature, prepare

__all__ = ["Scene", "feature", "prepare"]
