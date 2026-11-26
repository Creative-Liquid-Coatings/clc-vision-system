"""Lane HAND: the build knows the twin its locator found - a plain message the wizard can offer, not a dead end."""
from __future__ import annotations

import re

from clcvision.inspect.auto_build import TwinFoundError, twin_found_error

ENGINE = "Wrong part or wrong hand: found PT01356769 RH, expected PT01356768"
WIZARD = re.compile(r"Wrong part or wrong hand: found (\S+?)(?: (LH|RH))?, expected (\S+?)\)")   # auto-program.js


def test_the_twin_found_is_named_and_offered():
    err = twin_found_error(ENGINE, ["PT01356768", "PT01356769"], "PT01356768")
    assert isinstance(err, TwinFoundError) and isinstance(err, ValueError)
    assert (err.found, err.found_hand, err.expected) == ("PT01356769", "RH", "PT01356768")
    msg = str(err)
    assert msg.startswith("This is the other hand") and "Use PT01356769 and plan again" in msg
    m = WIZARD.search(msg)                       # the wizard's 'It is PT01356769 RH: use it and plan again' still works
    assert m and m.groups() == ("PT01356769", "RH", "PT01356768")


def test_other_failures_stay_failures():
    assert twin_found_error("Part not found (score 0.31)", ["A1", "A2"], "A1") is None
    assert twin_found_error("Wrong part or wrong hand: found Z9 RH, expected A1", ["A1", "A2"], "A1") is None
    assert twin_found_error("", ["A1"], "A1") is None
