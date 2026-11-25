"""Program-level engine options (lane SPEED2, 2026-11-25).

They live in program.resources["options"] so programs saved before the option existed keep their exact JSON, hash and
PLC signature, and run exactly as before (an absent option is OFF). Newly created programs (Studio, quick setup, auto
program, scan) start from new_program_options(), which switches the speed options ON.

fast_locator: a big pattern locator template (more than FAST_MAX_PIXELS at full size, e.g. a 4K setup's whole-part
    template) is refined on the pyramid level where it is at most ~1 MP, then placed with sub-pixel accuracy on the full
    picture (one full-size look instead of a dozen). The position may differ from the full-size refinement by about
    0.1 px and the angle by a few hundredths of a degree; the score is still the full-size correlation at the found
    pose. Smaller templates are found exactly as before.
"""
from __future__ import annotations

from typing import Any

FAST_LOCATOR = "fast_locator"
HELP = {
    FAST_LOCATOR: "Fast locator: big locator patterns are refined on a reduced picture, then placed to a tenth of a "
                  "pixel on the full picture (several times faster on 4K cameras).",
}


def options(resources: dict[str, Any] | None) -> dict[str, Any]:
    raw = (resources or {}).get("options")
    return raw if isinstance(raw, dict) else {}


def fast_locator(resources: dict[str, Any] | None) -> bool:
    return options(resources).get(FAST_LOCATOR) is True


def new_program_options() -> dict[str, Any]:
    """Options a newly created program starts with."""
    return {FAST_LOCATOR: True}


def with_new_program_options(resources: dict[str, Any] | None = None) -> dict[str, Any]:
    """resources of a NEW program with the new-program options added (options already set are kept)."""
    out = dict(resources or {})
    opts = dict(new_program_options())
    opts.update(options(out))
    out["options"] = opts
    return out
