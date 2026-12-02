"""Validate or install the nine uncommissioned Rivian recipes in a vision data folder.

Run with --apply --data <station data folder> only after the new station has this
source version installed. Existing program numbers are never overwritten.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from clcvision.model.program import Program
from clcvision.model.required_checks import config_errors
from clcvision.recipes.rivian_nine_color import FIRST_NUMBER
from clcvision.tools.paint import ORIGINAL_PAINTS

DEFAULT_BUNDLE = Path(__file__).resolve().parents[1] / "deploy" / "rivian-nine-color"


def load_bundle(directory: Path) -> list[Program]:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    entries = manifest["programs"]
    if len(entries) != len(ORIGINAL_PAINTS):
        raise ValueError("Bundle must contain all nine paint recipes")
    programs: list[Program] = []
    for index, (code, name, _hex) in enumerate(ORIGINAL_PAINTS):
        item = entries[index]
        number = FIRST_NUMBER + index
        if item["number"] != number or item["code"] != code:
            raise ValueError(f"Manifest entry {index + 1} is out of order or has the wrong paint code")
        program = Program.model_validate_json((directory / f"{number}-{code.lower()}.json").read_text(encoding="utf-8"))
        if (program.number != number or program.state != "draft" or name not in program.name
                or program.content_sha256() != item["sha256"]):
            raise ValueError(f"Program {number} does not match the manifest")
        if errors := config_errors(program):
            raise ValueError(f"Program {number} has invalid required checks: {errors}")
        if len(program.tools) != item["checks"]:
            raise ValueError(f"Program {number} has a different number of checks than the manifest")
        programs.append(program)
    return programs


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate or install nine Rivian draft recipes")
    parser.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    parser.add_argument("--data", type=Path, help="Vision station data folder (required with --apply)")
    parser.add_argument("--apply", action="store_true", help="Save new drafts on the station")
    args = parser.parse_args()
    programs = load_bundle(args.bundle)
    if not args.apply:
        print(f"Validated {len(programs)} draft recipes ({sum(len(p.tools) for p in programs)} check rows). "
              "No station data changed.")
        return 0
    if args.data is None:
        parser.error("--apply requires --data, so recipes cannot go to the wrong station")

    from clcvision.app_context import build_runtime
    from clcvision.config import Settings

    settings = Settings(data_dir=args.data.resolve())
    runtime = build_runtime(settings)
    try:
        existing = {p.number: p for p in runtime.ctx.programs.list()}
        collisions = [p.number for p in programs if p.number in existing
                      and existing[p.number].content_sha256() != p.content_sha256()]
        if collisions:
            raise ValueError(f"Existing programs use {collisions}; no drafts were imported")
        for program in programs:
            if program.number not in existing:
                runtime.ctx.programs.save_draft(program, "CLC Vision station setup")
        print(f"Nine draft recipes are present in {settings.data_dir}. "
              "They remain uncommissioned and cannot be activated until taught, verified and approved.")
    finally:
        runtime.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
