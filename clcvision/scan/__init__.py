"""Auto-detect: a full pixel-by-pixel feature scan that proposes inspection checks for a new part.

    from clcvision.scan import scan_features, propose, build_program
    scan = scan_features(frames, region={"x": 380, "y": 560, "w": 1100, "h": 520})
    for c in scan.candidates: print(c.id, c.kind, c.name, round(c.score, 2))
    proposals = propose(scan, px_per_mm=4.0)              # ToolSpec dicts (program geometry conventions)
    program, report = build_program(scan, frames, number=12, name="Door panel", selected=["c1", "c4"])

maps (pixel stage), detect / edges / locator (candidate stage), score (measurement, scoring, de-duplication),
render (heat map and overlay), propose (tool proposals), build (draft program, proof and teach), store (scans
kept on disk for the web API, clcvision/web/routes/scan.py).
"""
from .build import apply_to_program, build_program, prove
from .core import scan_features
from .propose import program_scale, propose
from .store import ScanStore
from .types import KIND_COLOURS, KIND_LABELS, KINDS, Candidate, Region, ScanOptions, ScanResult, parse_region

__all__ = ["scan_features", "propose", "program_scale", "build_program", "apply_to_program", "prove", "ScanStore",
           "Candidate", "Region", "ScanOptions", "ScanResult", "parse_region", "KINDS", "KIND_COLOURS", "KIND_LABELS"]
