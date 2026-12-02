"""The nine uncommissioned recipes keep every requested inspection separate and fail closed."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

from clcvision.model.required_checks import config_errors
from clcvision.model.status import ToolStatus
from clcvision.recipes.rivian_nine_color import build_all, write_bundle
from clcvision.testing.programs import roi_rect, run_tool, tool
from clcvision.tools.paint import ORIGINAL_PAINTS
from clcvision.web.routes.studio import program_problems


def test_every_paint_has_three_parts_and_independent_required_checks():
    programs = build_all()
    assert len(programs) == 9
    assert [p.number for p in programs] == list(range(701, 710))
    for program, (paint_code, _name, _hex) in zip(programs, ORIGINAL_PAINTS, strict=True):
        assert program.state == "draft" and not program.part_numbers
        assert len(program.tools) == len(program.resources["required_checks"]) == 18
        assert not config_errors(program)
        assert program_problems(program)[0] == []
        assert all(t.enabled and t.gating and t.roi.w == t.roi.h == 0 for t in program.tools)
        for side in ("lh", "rh"):
            assert program.tool(f"{side}_clip_1").fixture == f"{side}_locate"
            assert program.tool(f"{side}_clip_2").fixture == f"{side}_locate"
            assert program.tool(f"{side}_code").params["presence"] == "required"
            assert program.tool(f"{side}_label").params["expected"] == [f"hand={side.upper()}"]
        for part in ("lh", "rh", "center"):
            assert program.tool(f"{part}_paint").params["expected"] == paint_code
            assert program.tool(f"{part}_paint").params["require_taught"]
            assert program.tool(f"{part}_overspray").params["paint_code"] == paint_code
            assert program.tool(f"{part}_overspray").limits["area_pct"].hi == 0
        assert program.resources["required_checks"]["image_quality"]["isolated_ng_required"] is False
        assert not program.resources["regression"]["ok"] and not program.resources["regression"]["ng"]


def test_overspray_area_uses_only_station_taught_paint():
    from clcvision.tools.colorimetry import bgr_to_lab

    image = np.full((80, 80, 3), (112, 116, 124), np.uint8)
    reference = [float(v) for v in bgr_to_lab(image[0:1, 0:1])[0, 0]]
    spec = tool("overspray", "color.area", roi_rect(39.5, 39.5, 60, 60),
                params={"paint_code": "A9E", "max_de": 5.0})
    untaught = {"paints": {"entries": [{"name": "Half Dome", "code": "A9E", "refs": [reference],
                                      "taught": False}]}}
    result = run_tool(image, spec, px_per_mm=1.0, resources=untaught)
    assert result.status == ToolStatus.ERROR and result.reason == 94
    untaught["paints"]["entries"][0]["taught"] = True
    result = run_tool(image, spec, px_per_mm=1.0, resources=untaught)
    assert result.status == ToolStatus.OK and result.values["area_pct"] > 99


def test_exported_bundle_round_trips_and_detects_tampering(tmp_path):
    from scripts.import_rivian_nine_color import load_bundle

    write_bundle(tmp_path)
    assert len(load_bundle(tmp_path)) == 9
    path = tmp_path / "701-1aw.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["tools"][0]["gating"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    try:
        load_bundle(tmp_path)
    except ValueError as exc:
        assert "match the manifest" in str(exc)
    else:
        raise AssertionError("Changed recipe must be rejected")


def test_installer_adds_nine_drafts_to_an_empty_station_without_activation(tmp_path):
    from clcvision.app_context import build_runtime
    from clcvision.config import Settings

    bundle, data = tmp_path / "bundle", tmp_path / "station-data"
    write_bundle(bundle)
    command = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" /
                                "import_rivian_nine_color.py"), "--bundle", str(bundle),
               "--data", str(data), "--apply"]
    first = subprocess.run(command, capture_output=True, text=True, check=True)
    second = subprocess.run(command, capture_output=True, text=True, check=True)
    assert "Nine draft recipes" in first.stdout and "Nine draft recipes" in second.stdout
    runtime = build_runtime(Settings(data_dir=data))
    try:
        programs = [p for p in runtime.ctx.programs.list() if 701 <= p.number <= 709]
        assert len(programs) == 9
        assert all(p.state == "draft" and p.revision == 1 for p in programs)
        assert all(runtime.ctx.programs.active(p.number) is None for p in programs)
    finally:
        runtime.stop()


def test_paint_sync_refuses_nominal_swatches():
    from clcvision.tools.paint import catalogue_json, default_catalogue
    from scripts.sync_rivian_nine_color_paints import readiness

    gaps = readiness(catalogue_json(default_catalogue()))
    assert len(gaps) == 9
    assert all("needs at least three real camera samples" in gap for gap in gaps)
