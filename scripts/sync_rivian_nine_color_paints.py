"""Copy a fully taught station paint catalogue into all nine Rivian draft recipes.

Never changes an approved or active recipe. Run after teaching all paints on the
new station, then verify and approve each resulting draft independently.
"""
from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path

import numpy as np

from clcvision.config import Settings
from clcvision.recipes.rivian_nine_color import FIRST_NUMBER
from clcvision.tools.colorimetry import ciede2000
from clcvision.tools.paint import ORIGINAL_PAINTS, catalogue_json, parse_catalogue


def readiness(raw: dict) -> list[str]:
    entries = parse_catalogue(raw)
    by_code = {entry.code.upper(): entry for entry in entries if entry.kind == "paint"}
    problems: list[str] = []
    selected = []
    for code, name, _hex in ORIGINAL_PAINTS:
        entry = by_code.get(code)
        if entry is None or entry.name != name:
            problems.append(f"{code} {name}: missing or renamed in the station paint catalogue")
        elif not entry.taught or entry.n < 3:
            problems.append(f"{code} {name}: needs at least three real camera samples")
        else:
            selected.append(entry)
    for left, right in combinations(selected, 2):
        distance = float(ciede2000(np.asarray(left.refs)[:, None, :],
                                   np.asarray(right.refs)[None, :, :]).min())
        needed = max(left.tolerance, right.tolerance) + 2.0
        if distance <= needed:
            problems.append(f"{left.code}/{right.code}: taught colors overlap ({distance:.1f} dE00; "
                            f"need more than {needed:.1f}); improve lighting/ROI or retrain")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Check and copy the taught nine-color station catalogue")
    parser.add_argument("--data", type=Path, required=True, help="Vision station data folder")
    parser.add_argument("--apply", action="store_true", help="Update the nine unapproved drafts")
    args = parser.parse_args()
    data = args.data.resolve()
    shared = data / "paints" / "catalogue.json"
    if not shared.is_file():
        raise SystemExit(f"Station paint catalogue does not exist: {shared}")
    raw = json.loads(shared.read_text(encoding="utf-8"))
    gaps = readiness(raw)
    if gaps:
        for gap in gaps:
            print("NOT READY: " + gap)
        return 1

    from clcvision.app_context import build_runtime

    runtime = build_runtime(Settings(data_dir=data))
    try:
        current = {p.number: p for p in runtime.ctx.programs.list()}
        programs = []
        for i, (code, name, _hex) in enumerate(ORIGINAL_PAINTS):
            number = FIRST_NUMBER + i
            program = current.get(number)
            if program is None or program.state != "draft" or name not in program.name:
                raise ValueError(f"Program {number} is missing or is not an editable {name} draft; no changes made")
            if any(program.tool(f"{part}_paint") is None
                   or program.tool(f"{part}_paint").params.get("expected") != code
                   for part in ("lh", "rh", "center")):
                raise ValueError(f"Program {number} has a different paint plan; no changes made")
            programs.append(program)
        if args.apply:
            frozen = catalogue_json(parse_catalogue(raw))
            for program in programs:
                updated = program.model_copy(deep=True)
                updated.resources["paints"] = frozen
                updated.resources["commissioning"]["paint_catalogue_taught"] = True
                runtime.ctx.programs.save_draft(updated, "CLC Vision station setup")
            print("Copied the nine taught paint references into all nine drafts. Verify each recipe again.")
        else:
            print("Nine paints and nine editable drafts are ready. Re-run with --apply to copy the catalogue.")
    finally:
        runtime.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
