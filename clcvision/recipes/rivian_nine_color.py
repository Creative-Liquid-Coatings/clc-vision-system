"""Nine three-part Rivian station drafts. No image-dependent geometry is invented here.

These programs intentionally contain zero-size ROIs and untaught references. They can be
saved and edited in Studio, but cannot inspect a production part until the new station is
commissioned with real captures and isolated defective examples for every required check.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..model.program import CameraRole, Limits, Program, ROISpec, ToolSpec
from ..tools.paint import ORIGINAL_PAINTS, catalogue_json, default_catalogue

FIRST_NUMBER = 701
PARTS = (("lh", "Left hand"), ("rh", "Right hand"), ("center", "Center"))
UNSET_ROI = ROISpec(shape="rect", cx=0, cy=0, w=0, h=0)


def _tool(tool_id: str, kind: str, name: str, *, fixture: str | None,
          params: dict | None = None, limits: dict[str, Limits] | None = None) -> ToolSpec:
    return ToolSpec(id=tool_id, type=kind, name=name, camera_role="main", fixture=fixture,
                    roi=UNSET_ROI.model_copy(deep=True), params=params or {}, limits=limits or {},
                    gating=True, enabled=True, cp_char=tool_id.upper())


def build_program(number: int, paint_code: str, paint_name: str) -> Program:
    tools = [
        _tool("image_quality", "quality.image", "Image sharpness and exposure", fixture=None,
              limits={"mean": Limits(lo=5, hi=250)}),
    ]
    for part, label in PARTS:
        locator = f"{part}_locate"
        tools.append(_tool(locator, "locate.pattern", f"{label}: present, correct and seated", fixture=None,
                           params={"search_area": "image", "angle_range_deg": 15.0}))
        if part in ("lh", "rh"):
            for clip in (1, 2):
                tools.append(_tool(f"{part}_clip_{clip}", "compare.template",
                                   f"{label}: clip {clip} present and correct", fixture=locator,
                                   limits={"defect_area_px": Limits(hi=0)}))
            tools.append(_tool(f"{part}_code", "code.read", f"{label}: label code and serial",
                               fixture=locator, params={"formats": ["DataMatrix", "QRCode", "Code128"],
                                                        "presence": "required", "search": "roi",
                                                        "expected_regex": None},
                               limits={"count": Limits(lo=1)}))
        tools.append(_tool(f"{part}_paint", "color.paint", f"{label}: {paint_name} ({paint_code})",
                           fixture=locator, params={"expected": paint_code, "check": "must_be",
                                                    "require_taught": True, "min_spots": 2}))
        if part in ("lh", "rh"):
            hand = "LH" if part == "lh" else "RH"
            tools.append(_tool(f"{part}_label", "label.read", f"{label}: label text and hand",
                               fixture=locator, params={"expected": [f"hand={hand}"], "unreadable": "ng",
                                                        "read_code": True,
                                                        "formats": ["DataMatrix", "QRCode", "Code128"],
                                                        "part_tool": "", "colour_tool": f"{part}_paint"}))
        tools.append(_tool(f"{part}_overspray", "color.area", f"{label}: overspray beyond paint boundary",
                           fixture=locator, params={"paint_code": paint_code, "max_de": 5.0},
                           limits={"area_pct": Limits(hi=0)}))

    requirements: dict[str, dict] = {}
    for tool in tools:
        fixed: dict = {}
        minimums: dict[str, float] = {}
        if tool.id == "image_quality":
            minimums = {"mean": 5.0}
        elif tool.type == "color.paint":
            fixed = {"expected": paint_code, "check": "must_be", "require_taught": True}
        elif tool.type == "color.area":
            fixed = {"paint_code": paint_code}
        elif tool.type == "code.read":
            fixed = {"formats": ["DataMatrix", "QRCode", "Code128"], "presence": "required"}
            minimums = {"count": 1.0}
        elif tool.type == "label.read":
            fixed = {"unreadable": "ng", "read_code": True, "colour_tool": tool.params["colour_tool"]}
        requirements[tool.id] = {"type": tool.type, "camera_role": tool.camera_role,
                                 "fixture": tool.fixture, "minimums": minimums, "fixed_params": fixed}
        if tool.id == "image_quality":
            # Bad images are NOT_EVALUATED/ERROR, not an NG part; test them separately.
            requirements[tool.id]["isolated_ng_required"] = False

    return Program(
        number=number, name=f"Rivian three-part - {paint_name} ({paint_code})",
        part_numbers=[], cameras=[CameraRole(role="main", imaging_class="new station camera - assign serial")],
        tools=tools, max_cycle_ms=20000, resources={
            "paints": catalogue_json(default_catalogue()),
            "required_checks": requirements,
            "regression": {"ok": [], "ng": []},
            "commissioning": {"status": "awaiting new PC, camera, reference parts and labeled defect examples",
                              "part_numbers_confirmed": False, "roi_taught": False,
                              "paint_catalogue_taught": False, "label_formats_confirmed": False},
        },
        state="draft", author="CLC Vision setup",
        notes=("UNCOMMISSIONED DRAFT. One cycle checks LH, RH and center pieces. Draw every ROI on the new "
               "camera image, teach all nine paints on that camera, confirm part numbers and label format, "
               "then teach each locator, clip and forbidden overspray zone. Each required check needs its "
               "own isolated NG image; image quality needs separate blur/dark testing. Verify, obtain "
               "independent Quality approval, then activate. Never use nominal display swatches as camera references."),
    )


def build_all() -> list[Program]:
    return [build_program(FIRST_NUMBER + i, code, name)
            for i, (code, name, _hex) in enumerate(ORIGINAL_PAINTS)]


def write_bundle(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    programs = build_all()
    for program, (code, _name, _hex) in zip(programs, ORIGINAL_PAINTS, strict=True):
        path = directory / f"{program.number}-{code.lower()}.json"
        path.write_text(json.dumps(program.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")
    manifest = {"name": "Rivian nine-color three-part station", "state": "draft",
                "programs": [{"number": p.number, "code": code, "name": p.name,
                              "sha256": p.content_sha256(), "checks": len(p.tools)}
                             for p, (code, _name, _hex) in zip(programs, ORIGINAL_PAINTS, strict=True)]}
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the uncommissioned Rivian nine-color recipe bundle")
    parser.add_argument("--out", type=Path, default=Path("deploy/rivian-nine-color"))
    args = parser.parse_args()
    write_bundle(args.out)
    print(f"Wrote nine draft recipes to {args.out}")


if __name__ == "__main__":
    main()
