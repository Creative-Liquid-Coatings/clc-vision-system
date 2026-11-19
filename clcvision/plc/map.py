"""CLC PLC Interface Specification v1.0 as data (lane 10 section 4.1, with the QA lane 13 section 3 corrections).

Everything the PLC sees is defined once, here: assemblies (names, DINT index, bit, type), the fault table, the
command codes, the NotReadyReasons bits and the OfflineReason / PackML codes. The interface engine, the virtual
PLC, the Modbus mirror, the Studio 5000 exports and the web diagnostics page all read these tables, so the
controls documentation can never drift from the running code.

Wire conventions: little-endian DINTs (CIP). REAL = IEEE-754 float32 bit pattern in the DINT. SINT arrays pack
byte k into DINT (first + k // 4) at byte position k % 4. ActiveProgramSignature / Res.ProgramSignature are the
first 4 bytes (big-endian) of the SHA-256 of the approved base program as a signed DINT (QA 13 section 3.6;
test vector SHA-256("abc") -> 16#BA7816BF -> -1166534977 -> wire bytes BF 16 78 BA).
CheckValue[n] is valid only when CheckStatus[n] is 1, 2 or 4; otherwise the device writes 0.0 (QA 13 section 3.5).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any

INTERFACE_VERSION = 0x0100
OUT_DINTS = 32
IN_DINTS = 100
INPUT_ASSEMBLY = 100          # T->O, vision -> PLC
OUTPUT_ASSEMBLY = 150         # O->T, PLC -> vision
CONFIG_ASSEMBLY = 151         # size 0
INPUT_ONLY_HEARTBEAT = 152    # QA 13 section 3.5 item 7 (not 238)
LISTEN_ONLY_HEARTBEAT = 153
MAX_CHECKS = 32               # CheckStatus SINT[32]
MAX_CHECK_VALUES = 16         # CheckValue REAL[16]


@dataclass(frozen=True)
class Field:
    """One assembly member. bit is set for BOOLs; count > 1 for arrays (DINT[n], REAL[n], SINT[n])."""
    name: str
    dint: int
    bit: int | None
    type: str                 # "BOOL" | "DINT" | "REAL" | "SINT"
    description: str
    count: int = 1
    kind: str = ""            # output bits: "L" level / "E" edge; "text" ASCII SINT[]; "int64" low/high DINT pair
    group: str = ""           # UDT grouping: Ctl, Sts, Res, Cnt, Cam (empty = top-level member)

    @property
    def member(self) -> str:
        """UDT member name (without the group prefix)."""
        return self.name.split(".", 1)[1] if "." in self.name else self.name

    @property
    def size_dints(self) -> int:
        if self.type == "BOOL":
            return 0
        if self.type == "SINT":
            return (self.count + 3) // 4
        return self.count

    @property
    def logix_type(self) -> str:
        return self.type if self.count == 1 else f"{self.type}[{self.count}]"


def _b(name: str, bit: int, kind: str, desc: str, group: str) -> Field:
    return Field(name, 0, bit, "BOOL", desc, kind=kind, group=group)


OUT_FIELDS: tuple[Field, ...] = (
    _b("TriggerEnable", 0, "L", "Arms acquisition (hardware line or bit). 0 = inhibit.", "Ctl"),
    _b("Trigger", 1, "E", "Software trigger. Rising edge while TriggerReady; hold until TriggerAck.", "Ctl"),
    _b("ResultAck", 2, "E", "Acknowledges the presented result. Drop it after ResultValid drops.", "Ctl"),
    _b("BufferResultsEnable", 3, "L", "0 = strict lock-step (default); 1 = queue up to 8 results.", "Ctl"),
    _b("CmdReq", 4, "E", "Execute CmdCode / CmdParam. Dropping it before CmdDone means abort.", "Ctl"),
    _b("ProgramLoadReq", 5, "E", "Load ProgramNumberReq. Only accepted when not Busy.", "Ctl"),
    _b("FaultReset", 6, "E", "Clears latched faults whose cause is gone. Faults are queued.", "Ctl"),
    _b("ClearExposureComplete", 7, "L", "Clears ExposureComplete.", "Ctl"),
    _b("SetOffline", 8, "L", "PLC requests Offline (changeover or maintenance).", "Ctl"),
    _b("TestMode", 9, "L", "Results flagged test; ResultOK forced 0.", "Ctl"),
    _b("ChallengeMode", 10, "L", "Red-rabbit verification (section 4.1.8).", "Ctl"),
    _b("ResetCounters", 11, "E", "Clears counters 75-82.", "Ctl"),
    _b("AbortInspection", 12, "E", "Abort the current inspection; its result becomes NG-aborted (code 5).", "Ctl"),
    _b("LaunchMode", 13, "L", "Safe-launch period: 100 % image retention; results tagged launch.", "Ctl"),
    Field("PLC_Heartbeat", 1, None, "DINT", "PLC increments it every 100-250 ms."),
    Field("ProgramNumberReq", 2, None, "DINT", "Requested program number 0-999."),
    Field("VariantNumber", 3, None, "DINT", "0-255. Applied at the next trigger, with no reload."),
    Field("PartSeq", 4, None, "DINT", "Part sequence/tracking number; the PLC increments it per part; 0 = unknown."),
    Field("CmdCode", 5, None, "DINT", "Command code (section 4.1.7)."),
    Field("CmdParam", 6, None, "DINT", "CmdParam1-4.", count=4),
    Field("ChallengePartID", 10, None, "DINT", "ID of the loaded challenge part (numeric part of e.g. CH-101)."),
    Field("OperatorID", 11, None, "DINT", "Badge or user number from the PanelView log-in. Used for records."),
    Field("PLC_StationState", 12, None, "DINT", "The machine's PackML state number, for context logging."),
    Field("PartIDLen", 13, None, "DINT", "0-28."),
    Field("PartID", 14, None, "SINT", "MES lot or serial, if available.", count=28, kind="text"),
    Field("Spare", 21, None, "DINT", "Spare, must be 0.", count=10),
    Field("InterfaceVersionExpected", 31, None, "DINT", "Interface version the PLC expects (16#0100)."),
)

_STS = [
    ("SystemReady", "Start-up complete."), ("Online", "Device online (run mode, not SetOffline, no fault)."),
    ("TriggerReady", "A trigger now will be inspected."), ("TriggerAck", "Trigger latched (also for refused triggers)."),
    ("ExposureComplete", "Image acquired; the part may move."), ("Busy", "Inspection in progress."),
    ("ResultValid", "Result block DINT 18-74 is valid; frozen until ResultAck."),
    ("ResultToggle", "Inverts with every new result."), ("ResultOK", "Pass (only when valid; never for test/challenge)."),
    ("ResultNG", "Reject (only when valid)."), ("ResultBufferOverrun", "A result was lost: buffer full."),
    ("MissedTrigger", "Trigger while not ready (latched)."), ("CmdReady", "Ready for a command."),
    ("CmdBusy", "Command executing."), ("CmdDone", "Command finished."), ("CmdError", "CmdResultCode != 0."),
    ("ProgramLoading", "Program load in progress."), ("ProgramLoadDone", "Program loaded and verified."),
    ("ProgramLoadFailed", "Program load failed; see FaultCode."), ("Fault", "A fault is active; see FaultCode."),
    ("Warning", "A warning is active; see WarningCode."), ("TestModeActive", "Test mode active."),
    ("ChallengeModeActive", "Challenge mode active."), ("ChallengeRequired", "Challenge parts must be run."),
    ("ChallengePassed", "All required challenge parts passed in the current window."),
    ("ForceActive", "Output forcing active."), ("ConfigLocked", "Production lock: configuration cannot change."),
    ("PLCHeartbeatOK", "PLC heartbeat is changing."), ("ClockSynced", "Clock synchronised."),
    ("StorageOK", "Evidence storage OK."), ("ResultIsTest", "The presented result is a test or challenge result."),
]

IN_FIELDS: tuple[Field, ...] = (
    *(Field(n, 0, i, "BOOL", d, group="Sts") for i, (n, d) in enumerate(_STS)),
    Field("NotReadyReasons", 1, None, "DINT", "Bit mask, see NOT_READY_BITS."),
    Field("OfflineReason", 2, None, "DINT", "0 online; 1 starting; 2 editing/setup; 3 PLC SetOffline; "
          "4 program loading; 5 fault; 6 comms/heartbeat lost; 7 halted."),
    Field("VisionStatePackML", 3, None, "DINT", "3 Starting, 4 Idle, 6 Execute, 11 Held, 9 Aborted, 2 Stopped."),
    Field("HeartbeatEcho", 4, None, "DINT", "Copy of PLC_Heartbeat."),
    Field("VisionHeartbeat", 5, None, "DINT", "Counter incremented every 100 ms by the device."),
    Field("ActiveProgramNumber", 6, None, "DINT", "Active program number."),
    Field("ActiveProgramRevision", 7, None, "DINT", "Active program revision."),
    Field("ActiveProgramSignature", 8, None, "DINT", "First 4 bytes (big-endian) of the program SHA-256."),
    Field("ActiveVariantNumber", 9, None, "DINT", "Variant applied to the next trigger."),
    Field("FaultCode", 10, None, "DINT", "Highest-priority active fault (section 4.1.9)."),
    Field("WarningCode", 11, None, "DINT", "Most recent active warning."),
    Field("ActiveFaultCount", 12, None, "DINT", "Number of queued faults."),
    Field("CmdResultCode", 13, None, "DINT", "0 OK; 2 unknown; 3 not allowed; 4 locked; 22 parameter; 91 timeout."),
    Field("CmdData1", 14, None, "DINT", "Command data 1."),
    Field("CmdData2", 15, None, "DINT", "Command data 2."),
    Field("AcqCount", 16, None, "DINT", "Increments per exposure."),
    Field("LatchedPartSeq", 17, None, "DINT", "PartSeq captured at the last trigger, written before TriggerAck."),
    Field("Res.PartSeqEcho", 18, None, "DINT", "PartSeq of the presented result.", group="Res"),
    Field("Res.InspectionID", 19, None, "DINT", "Unique, increasing; key to the evidence images.", group="Res"),
    Field("Res.ProgramNumber", 20, None, "DINT", "Program that produced the result.", group="Res"),
    Field("Res.ProgramSignature", 21, None, "DINT", "Signature of the program that produced it.", group="Res"),
    Field("Res.VariantNumber", 22, None, "DINT", "Variant used.", group="Res"),
    Field("Res.TotalStatusCode", 23, None, "DINT", "1 OK; 2 NG; 3 not evaluated; 4 timeout; 5 aborted; 6 test; "
          "7 challenge pass; 8 challenge fail; 0 none.", group="Res"),
    Field("Res.FailMask", 24, None, "DINT", "Bit n = check n+1 NG.", group="Res"),
    Field("Res.ErrorMask", 25, None, "DINT", "Bit n = check n+1 not evaluated.", group="Res"),
    Field("Res.FirstFailCheck", 26, None, "DINT", "1-based; 0 = none.", group="Res"),
    Field("Res.ReasonCode", 27, None, "DINT", "check x 100 + reason, e.g. 301.", group="Res"),
    Field("Res.CycleTime_ms", 28, None, "DINT", "Trigger to result.", group="Res"),
    Field("Res.ProcessTime_ms", 29, None, "DINT", "Processing time.", group="Res"),
    Field("Res.Timestamp_us", 30, None, "DINT", "UTC microseconds; low then high DINT.", count=2, kind="int64",
          group="Res"),
    Field("Res.ColorIndex", 32, None, "DINT", "Paint-catalogue index; 0 = none.", group="Res"),
    Field("Res.ColorCode", 33, None, "SINT", "4 ASCII characters, e.g. '5AW '.", count=4, kind="text", group="Res"),
    Field("Res.ColorDeltaE", 34, None, "REAL", "Colour delta E.", group="Res"),
    Field("Res.ColorConfidence", 35, None, "REAL", "0-1.", group="Res"),
    Field("Res.PoseX_mm", 36, None, "REAL", "Part pose X.", group="Res"),
    Field("Res.PoseY_mm", 37, None, "REAL", "Part pose Y.", group="Res"),
    Field("Res.PoseTheta_deg", 38, None, "REAL", "Part pose angle.", group="Res"),
    Field("Res.PoseScore", 39, None, "REAL", "Locator score.", group="Res"),
    Field("Res.CheckStatus", 40, None, "SINT", "0 not run, 1 OK, 2 NG, 3 not evaluated, 4 report-only, 5 disabled.",
          count=32, group="Res"),
    Field("Res.CheckValue", 48, None, "REAL", "Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4.",
          count=16, group="Res"),
    Field("Res.CodeLen", 64, None, "DINT", "Length of CodeText.", group="Res"),
    Field("Res.CodeText", 65, None, "SINT", "Label or 2D-code text.", count=40, kind="text", group="Res"),
    Field("Cnt.TotalCount", 75, None, "DINT", "Production inspections since reset.", group="Cnt"),
    Field("Cnt.OKCount", 76, None, "DINT", "OK results.", group="Cnt"),
    Field("Cnt.NGCount", 77, None, "DINT", "NG results.", group="Cnt"),
    Field("Cnt.NotEvaluatedCount", 78, None, "DINT", "Not evaluated / timeout results.", group="Cnt"),
    Field("Cnt.MissedTriggerCount", 79, None, "DINT", "Triggers while not ready.", group="Cnt"),
    Field("Cnt.BufferOverrunCount", 80, None, "DINT", "Results lost to a full buffer.", group="Cnt"),
    Field("Cnt.CycleTimeMax_ms", 81, None, "DINT", "Since reset.", group="Cnt"),
    Field("Cnt.CycleTimeAvg_ms", 82, None, "DINT", "Since reset.", group="Cnt"),
    Field("Cnt.ResultQueueDepth", 83, None, "DINT", "Results waiting for delivery.", group="Cnt"),
    Field("Cnt.ChallengeLastPassAge_min", 84, None, "DINT", "Minutes since the last challenge window passed.",
          group="Cnt"),
    Field("Cnt.ChallengeLastResultCode", 85, None, "DINT", "7 pass / 8 fail / 0 none.", group="Cnt"),
    Field("Cnt.CameraStatusMask", 86, None, "DINT", "Bit per camera slot: OK.", group="Cnt"),
    Field("Cnt.LightingStatusMask", 87, None, "DINT", "Bit per light: OK.", group="Cnt"),
    Field("CameraRequiredMask", 88, None, "DINT", "Camera slots used by the active program."),
    Field("CameraIdentityOKMask", 89, None, "DINT", "Slot serial matches the station manifest (binding)."),
    Field("CameraFaultMask", 90, None, "DINT", "Per-slot fault."),
    Field("Res_CameraMask", 91, None, "DINT", "Slots that contributed to the presented result."),
    Field("Spare", 92, None, "DINT", "Spare (92 reserved for a future ValueValidMask, QA 13 section 3.5).", count=7),
    Field("InterfaceVersion", 99, None, "DINT", "16#0100 = v1.0."),
)

OUT: dict[str, Field] = {f.name: f for f in OUT_FIELDS}
IN: dict[str, Field] = {f.name: f for f in IN_FIELDS}

# NotReadyReasons (input DINT 1) bits
NOT_READY_BITS: dict[int, str] = {
    0: "starting", 1: "offline / editing", 2: "TriggerEnable off", 3: "no program / loading",
    4: "required camera missing or identity mismatch", 5: "camera settings not applied", 6: "lighting fault",
    7: "challenge required", 8: "result buffer full", 9: "fault active", 10: "PLC heartbeat lost",
    11: "interface version mismatch", 12: "storage full", 13: "acquisition in progress (normal)",
    14: "processing backlog",
}
NR_STARTING, NR_OFFLINE, NR_TRIGGER_ENABLE, NR_PROGRAM, NR_CAMERA, NR_SETTINGS, NR_LIGHTING, NR_CHALLENGE, \
    NR_BUFFER, NR_FAULT, NR_HEARTBEAT, NR_VERSION, NR_STORAGE, NR_ACQUIRING, NR_BACKLOG = range(15)

OFFLINE_REASONS = {0: "online", 1: "starting", 2: "editing/setup", 3: "PLC SetOffline", 4: "program loading",
                   5: "fault", 6: "comms/heartbeat lost", 7: "halted"}
PACKML = {"STOPPED": 2, "STARTING": 3, "IDLE": 4, "EXECUTE": 6, "ABORTED": 9, "HELD": 11}


@dataclass(frozen=True)
class FaultCode:
    code: int
    severity: str          # "Fault" | "Warn" | "Status" | "Result"
    text: str              # HMI text, <= 40 characters
    cause: str
    action: str            # corrective action for the technician
    plc_action: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "severity": self.severity, "text": self.text, "cause": self.cause,
                "action": self.action, "plc_action": self.plc_action}


FAULT_CODES: tuple[FaultCode, ...] = (
    FaultCode(1001, "Fault", "PLC heartbeat lost", "PLC in Program mode, connection closed, cable or switch",
              "Check PLC mode, the vision module status in Studio 5000 and the cables; then Fault Reset",
              "Hold station; reject parts in process"),
    FaultCode(1002, "Fault", "Vision application not responding", "Inspection process hung or restarting",
              "Wait 30 s for the auto-restart; if it persists, restart the service from Diagnostics and call controls",
              "Hold; reject in process"),
    FaultCode(1003, "Fault", "Interface version mismatch", "AOI/UDT and vision software from different releases",
              "Load matching AOI/UDT (see version on Diagnostics) or roll back the vision software", "Hold"),
    FaultCode(1101, "Warn", "Command refused", "PLC logic error", "Check CmdCode/CmdParam in the PLC; see "
              "CmdResultCode", "Log"),
    FaultCode(1102, "Warn", "Command unknown", "PLC logic error", "Check CmdCode/CmdParam in the PLC; see "
              "CmdResultCode", "Log"),
    FaultCode(1103, "Warn", "Command bad parameter", "PLC logic error", "Check CmdCode/CmdParam in the PLC; see "
              "CmdResultCode", "Log"),
    FaultCode(1201, "Fault", "Inspection result timeout", "Cycle exceeded MaxCycle",
              "See Diagnostics > timing; check part presentation and lighting; raise MaxCycle only with "
              "engineering approval", "Reject part"),
    FaultCode(1202, "Fault", "Result does not match part", "PartSeq echo mismatch (stale or out-of-order result)",
              "Fault Reset; if repeated, check that the PLC writes PartSeq before the trigger",
              "Reject; hold after 2"),
    FaultCode(1203, "Fault", "Result buffer overflow", "PLC not acknowledging fast enough",
              "Check ResultAck logic and PLC scan time; clear with Reset", "Reject parts with missing results"),
    FaultCode(1204, "Fault", "Trigger not acknowledged", "Trigger -> TriggerAck exceeded 200 ms",
              "Check the vision module connection and the device load; then Fault Reset", "Reject part"),
    FaultCode(1205, "Fault", "ResultValid did not drop after ack", "ResultAck -> ResultValid fall exceeded "
              "3 RPI + 50 ms", "Check the ResultAck logic and the module connection; then Fault Reset", "Hold"),
    FaultCode(2001, "Fault", "Camera not connected", "Cable, power or PoE, IP conflict, or no camera bound",
              "Check the camera LED, cable at camera and PC port, PoE switch port; Diagnostics > Camera check",
              "Hold"),
    FaultCode(2002, "Fault", "Camera settings not applied", "Camera rejected exposure/gain",
              "Re-load the program; if it persists, replace the camera (procedure M-03)", "Hold"),
    FaultCode(2003, "Fault", "Camera serial differs from manifest", "Camera replaced or swapped",
              "If replaced on purpose: Maintenance log-in > Accept replacement > run the verification wizard",
              "Hold until challenge passes"),
    FaultCode(2004, "Fault", "No image after trigger", "Trigger wiring, trigger mode, cable",
              "Check the trigger LED at the camera and the photo-eye; I/O monitor > trigger line",
              "Reject; hold after 3"),
    FaultCode(2101, "Warn", "Missed trigger", "Trigger while busy: parts too close, photo-eye bounce",
              "Check part spacing and photo-eye alignment; see MissedTriggerCount", "Reject part"),
    FaultCode(2102, "Warn", "Trigger input stuck ON", "Photo-eye blocked or misaligned",
              "Clean or realign the photo-eye", "Hold if > 10 s"),
    FaultCode(2201, "Fault", "Image too dark / too bright", "Light off, PLC light enable off, lens cap, dirty window",
              "Check the light-controller power and enable output; clean the window; compare with the reference "
              "image", "Hold"),
    FaultCode(2202, "Warn", "Focus check low", "Lens bumped or dirty",
              "Clean the lens; check the focus lock against marks on the settings sheet", "Continue; hold if Fault"),
    FaultCode(3001, "Fault", "Program number not found", "Wrong number from the PLC or HMI",
              "Check the requested number against the program list (Diagnostics > Programs)", "Hold"),
    FaultCode(3002, "Fault", "Program not approved", "Draft or unapproved revision",
              "Ask engineering to approve, or select the approved revision", "Hold"),
    FaultCode(3003, "Fault", "Program signature mismatch", "Program file changed outside the approval process",
              "Restore the approved revision from backup; investigate the change log", "Hold"),
    FaultCode(3004, "Fault", "Program incomplete", "Required check not configured",
              "Engineering must finish and verify the program", "Hold"),
    FaultCode(3005, "Fault", "Program master missing", "Reference image or template of the program is missing",
              "Restore the program bundle from backup or re-teach the master in Program Studio", "Hold"),
    FaultCode(3006, "Fault", "Program load timeout", "ProgramLoadReq -> Done/Failed exceeded 30 s",
              "Check the device load and the program size; retry the load; call engineering if repeated", "Hold"),
    FaultCode(4001, "Warn", "Inspection slow", "Cycle near MaxCycle",
              "Check the CPU/GPU load and image size; inform engineering", "Continue"),
    FaultCode(4002, "Result", "Check not evaluated", "Tool error on this part",
              "Part goes NG; if frequent, check presentation", "Reject"),
    FaultCode(5001, "Warn", "Disk space low", "Evidence storage",
              "Run archive/cleanup; check the retention policy; replace the disk", "Continue"),
    FaultCode(5002, "Fault", "Disk full", "Evidence storage",
              "Run archive/cleanup; check the retention policy; replace the disk", "Hold (no evidence = no pass)"),
    FaultCode(5003, "Warn", "Clock not synchronised", "SNTP server unreachable",
              "Check the network and NTP settings", "Continue"),
    FaultCode(6001, "Status", "Challenge part required", "Restart, program change, interval due",
              "Load the challenge parts from red-rabbit storage and run Challenge", "Production blocked"),
    FaultCode(6002, "Fault", "Challenge part failed", "Inspection cannot detect the defect",
              "Reaction plan: contain parts since the last pass; call Quality and Engineering; do not run",
              "Hold, MES alert"),
    FaultCode(6003, "Warn", "Challenge due in < 30 min", "Interval", "Plan the challenge", "Continue"),
    FaultCode(6004, "Warn", "Output forcing active", "Maintenance forcing",
              "Release the forces on the I/O page", "Production blocked"),
)
FAULTS: dict[int, FaultCode] = {f.code: f for f in FAULT_CODES}


def fault(code: int) -> FaultCode:
    """Fault-table entry; unknown codes get a generic entry instead of a KeyError in a fault path."""
    return FAULTS.get(code) or FaultCode(code, "Fault", f"Fault {code}", "", "See Diagnostics", "Hold")


@dataclass(frozen=True)
class Command:
    code: int
    name: str
    params: str
    returns: str
    notes: str = ""


COMMAND_CODES: dict[int, Command] = {c.code: c for c in (
    Command(10, "Reset runtime", "", "", "Clears queue and buffers; counters unless P1 = 1"),
    Command(13, "Clear faults", "", "", "Same as FaultReset"),
    Command(24, "Load program", "P1 = program no.", "no., revision", "Alternative to ProgramLoadReq"),
    Command(25, "Read program", "", "no., signature"),
    Command(45, "Write judgement limit", "P1 = check, P2 = limit id, P3 = value x 1000", "old value",
            "Disabled by default; only when the program allows it and the user has the role; audited"),
    Command(64, "Clear statistics", "", ""),
    Command(68, "Save evidence image", "P1 = tag", "InspectionID"),
    Command(80, "Set clock", "P1-P2 = UTC seconds", "", "Prefer SNTP"),
    Command(82, "Read version", "", "software version, InterfaceVersion"),
    Command(100, "Start challenge sequence", "P1 = challenge part ID", "expected outcome code"),
    Command(101, "End challenge sequence", "", "pass/fail summary"),
)}
CMD_RESULT = {0: "OK", 2: "Unknown command", 3: "Not allowed in the current state",
              4: "Locked: role or approval required", 22: "Parameter error", 91: "Timeout"}
CMD_OK, CMD_UNKNOWN, CMD_NOT_ALLOWED, CMD_LOCKED, CMD_PARAM, CMD_TIMEOUT = 0, 2, 3, 4, 22, 91

# Timing limits (section 4.1.6), seconds
HEARTBEAT_TIMEOUT_S = 1.0
TRIGGER_ACK_TIMEOUT_S = 0.2
PROGRAM_LOAD_TIMEOUT_S = 30.0
CMD_TIMEOUT_S = 5.0
RESULT_BUFFER_DEPTH = 8


# ---------------------------------------------------------------------------- encoding
def to_int32(value: int) -> int:
    """Wrap any int into the signed 32-bit range (DINT semantics)."""
    return ((int(value) + 0x80000000) & 0xFFFFFFFF) - 0x80000000


def real_to_dint(value: float) -> int:
    return struct.unpack("<i", struct.pack("<f", float(value)))[0]


def dint_to_real(value: int) -> float:
    return struct.unpack("<f", struct.pack("<i", to_int32(value)))[0]


def _sint_bytes(value: Any, count: int, text: bool) -> bytes:
    if text:
        raw = (value or "").encode("ascii", "replace") if isinstance(value, str) else bytes(value or b"")
    else:
        raw = bytes((int(v) & 0xFF) for v in (value or []))
    return raw[:count].ljust(count, b"\0")


def encode(fields: tuple[Field, ...], size: int, values: dict[str, Any]) -> list[int]:
    """Assembly image (list of signed DINTs) from {field name: value}; missing fields are 0."""
    image = [0] * size
    for f in fields:
        if f.name not in values or values[f.name] is None:
            continue
        v = values[f.name]
        if f.type == "BOOL":
            word = image[f.dint] & 0xFFFFFFFF
            word = word | (1 << f.bit) if v else word & ~(1 << f.bit)
            image[f.dint] = to_int32(word)
        elif f.type == "SINT":
            raw = _sint_bytes(v, f.count, f.kind == "text").ljust(f.size_dints * 4, b"\0")
            for i in range(f.size_dints):
                image[f.dint + i] = struct.unpack("<i", raw[4 * i:4 * i + 4])[0]
        elif f.kind == "int64":
            n = int(v) & 0xFFFFFFFFFFFFFFFF
            image[f.dint], image[f.dint + 1] = to_int32(n & 0xFFFFFFFF), to_int32(n >> 32)
        elif f.count > 1:
            seq = list(v)[:f.count]
            for i, item in enumerate(seq):
                image[f.dint + i] = real_to_dint(item) if f.type == "REAL" else to_int32(item)
        else:
            image[f.dint] = real_to_dint(v) if f.type == "REAL" else to_int32(v)
    return image


def decode(fields: tuple[Field, ...], image: list[int]) -> dict[str, Any]:
    """{field name: value} from an assembly image (BOOL -> bool, text -> str, arrays -> list)."""
    out: dict[str, Any] = {}
    for f in fields:
        if f.type == "BOOL":
            out[f.name] = bool((image[f.dint] >> f.bit) & 1)
        elif f.type == "SINT":
            raw = b"".join(struct.pack("<i", to_int32(image[f.dint + i])) for i in range(f.size_dints))[:f.count]
            if f.kind == "text":
                out[f.name] = raw.split(b"\0", 1)[0].decode("ascii", "replace")
            else:
                out[f.name] = [b - 256 if b > 127 else b for b in raw]
        elif f.kind == "int64":
            out[f.name] = (image[f.dint] & 0xFFFFFFFF) | ((image[f.dint + 1] & 0xFFFFFFFF) << 32)
        elif f.count > 1:
            vals = image[f.dint:f.dint + f.count]
            out[f.name] = [dint_to_real(x) for x in vals] if f.type == "REAL" else [to_int32(x) for x in vals]
        else:
            out[f.name] = dint_to_real(image[f.dint]) if f.type == "REAL" else to_int32(image[f.dint])
    return out


def encode_output(values: dict[str, Any]) -> list[int]:
    return encode(OUT_FIELDS, OUT_DINTS, values)


def decode_output(image: list[int]) -> dict[str, Any]:
    return decode(OUT_FIELDS, _sized(image, OUT_DINTS))


def encode_input(values: dict[str, Any]) -> list[int]:
    return encode(IN_FIELDS, IN_DINTS, values)


def decode_input(image: list[int]) -> dict[str, Any]:
    return decode(IN_FIELDS, _sized(image, IN_DINTS))


def _sized(image: list[int], size: int) -> list[int]:
    if len(image) != size:
        raise ValueError(f"assembly image has {len(image)} DINTs, expected {size}")
    return [to_int32(x) for x in image]


def bit(image: list[int], field: Field) -> bool:
    return bool((image[field.dint] >> field.bit) & 1)


def not_ready_text(mask: int) -> list[str]:
    return [text for b, text in NOT_READY_BITS.items() if (mask >> b) & 1]
