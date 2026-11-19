"""Status codes shared by tools, results, the PLC map and the UI (lane 10 v1.0 wire codes, QA lane 13)."""
from enum import IntEnum


class ToolStatus(IntEnum):
    NOT_EXECUTED = 0
    OK = 1
    NG = 2
    ERROR = 3          # shown to the PLC as "not evaluated"
    REPORT_ONLY = 4
    DISABLED = 5


class TotalStatus(IntEnum):
    NONE = 0
    OK = 1
    NG = 2
    NOT_EVALUATED = 3  # a gating tool errored or could not run
    TIMEOUT = 4
    ABORTED = 5
    TEST = 6
    CHALLENGE_PASS = 7
    CHALLENGE_FAIL = 8


def value_is_valid(status: ToolStatus) -> bool:
    """Per-check values are meaningful only for OK, NG or REPORT_ONLY (QA lane 13 section 6.4)."""
    return status in (ToolStatus.OK, ToolStatus.NG, ToolStatus.REPORT_ONLY)
