"""The AI interface: one document listing every endpoint an AI assistant needs to look, test, read results, and set
up a program (scan / teach), with method, purpose, effect and parameters.

Ported from the original station's /api/ai/manifest. Effects: "read" changes nothing anywhere; "write" changes
station state (a record, a draft, a setting). Every write keeps the station's normal role check (the clcv_user
cookie, "name|role") and audit trail: the manifest grants nothing, it only describes. A test (tests/test_ai_manifest.py)
proves every listed path is a real route of the app, so the manifest cannot drift from the code silently.
"""
from __future__ import annotations

from typing import Any

VERSION = 1


def _ep(method: str, path: str, purpose: str, effect: str = "read", role: str | None = None,
        params: dict[str, str] | None = None, body: dict[str, str] | None = None, group: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"group": group, "method": method, "path": path, "purpose": purpose, "effect": effect,
                           "role": role or ("operator" if effect == "read" else "technician")}
    if params:
        out["params"] = params
    if body:
        out["body"] = body
    return out


LOOK = "look"
TEST = "test"
RESULTS = "results"
INSIGHTS = "insights"
SETUP = "setup"
STATION = "station"
REV = {"number": "program number", "revision": "revision number"}

ENDPOINTS: list[dict[str, Any]] = [
    # ---------------------------------------------------------------- station state
    _ep("GET", "/api/station/status", "Station mode, selected program, readiness reasons, last result, counters.",
        group=STATION),
    _ep("GET", "/api/programs", "Every program with its latest revision and state (draft/verified/approved/active).",
        group=STATION),
    _ep("GET", "/api/programs/{number}/revisions", "Revision history of one program.",
        params={"number": "program number"}, group=STATION),
    _ep("POST", "/api/station/mode", "Switch between production and test mode.", "write", "technician",
        body={"mode": "production | test"}, group=STATION),
    # ---------------------------------------------------------------- look
    _ep("GET", "/api/cameras/bindings", "Camera roles of this station and the bound camera serials.", group=LOOK),
    _ep("GET", "/api/cameras/live/{serial}.jpg", "Live JPEG preview of one camera (not evidence).",
        params={"serial": "camera serial from /api/cameras/bindings"}, group=LOOK),
    _ep("GET", "/api/cameras/snapshot/{serial}.jpg", "One still JPEG from a camera.",
        params={"serial": "camera serial"}, group=LOOK),
    _ep("GET", "/api/library/collections", "Image library collections (good, bad, challenge, captures).", group=LOOK),
    _ep("GET", "/api/library/images", "Library images with labels; filter by collection.",
        params={"collection": "optional collection name", "limit": "page size", "offset": "page offset"}, group=LOOK),
    _ep("GET", "/api/library/images/{image_id}.png", "A library image, lossless.",
        params={"image_id": "library image id"}, group=LOOK),
    _ep("POST", "/api/library/capture", "Grab a frame from a station camera into the library.", "write", "technician",
        body={"role": "camera role", "collection": "target collection", "label": "ok | ng | unlabelled"}, group=LOOK),
    _ep("POST", "/api/library/upload", "Upload an image file into the library.", "write", "technician",
        body={"file": "multipart image file", "collection": "target collection"}, group=LOOK),
    # ---------------------------------------------------------------- test
    _ep("POST", "/api/studio/run", "Run a program (saved or unsaved) on library images; stores nothing.",
        body={"program": "program JSON (or number + revision)", "images": "library image ids or {role: id} maps"},
        group=TEST),
    _ep("POST", "/api/studio/regression", "Run a program over its labelled regression images; stores nothing.",
        body={"program": "program JSON", "images": "optional subset"}, group=TEST),
    _ep("POST", "/api/station/trigger", "Inspect the part in front of the camera now (Test mode); the result is "
        "stored as a TEST result with evidence.", "write", "technician", body={"test": "true"}, group=TEST),
    _ep("POST", "/api/identify", "Which active program does the part in an image belong to? Runs every active "
        "program's locator, ranks by score and margin; stores nothing.",
        body={"image_id": "library image id", "result_id": "inspection id or 'latest' (its stored evidence)",
              "role": "camera role of the image (default: the locator's role)",
              "programs": "optional list of program numbers", "include_drafts": "engineer only: latest revisions",
              "stop_score": "optional early-exit locator score"}, group=TEST),
    # ---------------------------------------------------------------- results
    _ep("GET", "/api/results", "Stored inspection results, newest first.",
        params={"total": "OK | NG | NOT_EVALUATED | ...", "program": "program number", "source": "trigger source",
                "flag": "test | challenge", "limit": "page size", "offset": "page offset"}, group=RESULTS),
    _ep("GET", "/api/results/{inspection_id}", "One result with every tool's values, limits and overlays.",
        params={"inspection_id": "inspection id"}, group=RESULTS),
    _ep("GET", "/api/results/{inspection_id}/image/{role}.png", "The lossless evidence image of a result.",
        params={"inspection_id": "inspection id", "role": "camera role"}, group=RESULTS),
    _ep("GET", "/api/insights/failure", "Why a result failed: plain-English headline, every failing check with "
        "measured value, limit and good-part range, crops, colour swatches.",
        params={"id": "inspection id; omit or 'latest' for the latest NG"}, group=RESULTS),
    # ---------------------------------------------------------------- insights
    _ep("GET", "/api/insights/baselines", "Per check of a program: OK vs NG distributions (min/median/p5/p95, "
        "histogram), current and suggested limits, red flags.",
        params={"program": "program number", "revision": "optional revision (default active or latest)",
                "limit": "newest results considered (default 2000)"}, group=INSIGHTS),
    _ep("GET", "/api/insights/cycle-times", "Median and p90 per cycle phase (settings, grab, identify, aim, process, "
        "evidence, cycle).", params={"program": "optional program number"}, group=INSIGHTS),
    _ep("GET", "/api/ai/program-report", "Baselines, timing, findings and suggested limit changes for one program.",
        params={"number": "program number"}, group=INSIGHTS),
    _ep("GET", "/api/identify/settings", "The auto-select-program-on-trigger setting.", group=INSIGHTS),
    _ep("POST", "/api/identify/settings", "Change auto-select on trigger (OFF by default; refused in Production "
        "unless allow_in_production, which needs the quality role).", "write", "engineer",
        body={"enabled": "bool", "min_confidence": "0-1 (default 0.6)", "allow_in_production": "bool (quality)"},
        group=INSIGHTS),
    # ---------------------------------------------------------------- setup
    _ep("POST", "/api/scan", "Auto-detect features on good library images (proposes a locator and checks).", "write",
        "engineer", body={"image_ids": "library ids of good parts", "region": "optional region of interest"},
        group=SETUP),
    _ep("GET", "/api/scan/{scan_id}", "A stored scan with its proposals.", params={"scan_id": "scan id"},
        group=SETUP),
    _ep("POST", "/api/scan/{scan_id}/program", "Create a draft program from a scan's proposals (taught on its "
        "images).", "write", "engineer", params={"scan_id": "scan id"},
        body={"number": "new program number", "name": "program name", "selected": "proposal ids to keep"},
        group=SETUP),
    _ep("GET", "/api/studio/programs/{number}", "The editable program (latest revision) as JSON.",
        params={"number": "program number"}, group=SETUP),
    _ep("GET", "/api/studio/tool-types", "Every tool type with parameters, values and default limits.", group=SETUP),
    _ep("POST", "/api/studio/teach", "Teach one tool on OK (and NG) images: template, reference, limits; returns "
        "the taught tool, saves nothing.", "read", "engineer",
        body={"program": "program JSON", "tool_id": "tool to teach", "ok": "OK image ids", "ng": "NG image ids"},
        group=SETUP),
    _ep("POST", "/api/studio/programs", "Save a program as a new draft revision.", "write", "engineer",
        body={"program": "program JSON"}, group=SETUP),
    _ep("POST", "/api/studio/programs/{number}/{revision}/verify", "Verify a draft (runs its regression set).",
        "write", "engineer", params=REV, group=SETUP),
    _ep("POST", "/api/studio/programs/{number}/{revision}/approve", "Approve a verified revision.", "write",
        "quality", params=REV, group=SETUP),
    _ep("POST", "/api/studio/programs/{number}/{revision}/activate", "Make an approved revision the active one.",
        "write", "engineer", params=REV, group=SETUP),
]

WORKFLOWS: list[dict[str, Any]] = [
    {"name": "Explain a reject", "steps": [
        "GET /api/insights/failure (latest NG) or ?id=<inspection id>",
        "Read headline, then each failing check: value, limit, good-part range; open crop_url for the region",
        "GET /api/insights/baselines?program=<n> to see whether the limit or the part is the problem"]},
    {"name": "Review a program's limits", "steps": [
        "GET /api/ai/program-report?number=<n>",
        "Act on findings with severity bad first; suggested_changes are proposals with their effect on the record",
        "Apply changes only through the Studio workflow (draft, verify, approve, activate)"]},
    {"name": "Test on the part in front of the camera", "steps": [
        "POST /api/station/mode {mode: test} (technician)",
        "POST /api/station/trigger {test: true}",
        "GET /api/insights/failure?id=<returned id>"]},
    {"name": "Identify a part", "steps": [
        "POST /api/identify {image_id} or {result_id: 'latest'}",
        "Trust best only when confidence >= 0.6 and margin is clear; otherwise ask a person"]},
    {"name": "Set up a new program", "steps": [
        "Capture or upload good (and bad) images into the library",
        "POST /api/scan with the good image ids (engineer)",
        "POST /api/scan/<id>/program to create the draft; POST /api/studio/teach for any tool that needs it",
        "POST /api/studio/regression, then verify; a quality user approves; activate"]},
]


def manifest() -> dict[str, Any]:
    return {
        "name": "CLC Vision station - AI interface",
        "version": VERSION,
        "conventions": {
            "auth": "Cookie clcv_user='<name>|<role>'. Roles are cumulative: operator < technician < engineer < "
                    "quality < admin. Each endpoint lists the least role it needs.",
            "effects": {"read": "changes nothing", "write": "changes station state; audited"},
            "errors": "409 {code, message, action} for refusals (read 'action' aloud to the user); 403 for a "
                      "missing role; 404 for unknown ids.",
            "bodies": "JSON unless stated (library upload is multipart).",
            "safety": "Never change limits, approve or activate without a person's go-ahead; suggestions in reports "
                      "are proposals, not instructions.",
        },
        "endpoints": ENDPOINTS,
        "workflows": WORKFLOWS,
    }
