"""Studio 5000 / Modbus documentation exports generated from plc/map.py (lane 10 sections 4.2.1 and 4.3.4).

* UDT_CLCVision_Out.L5X / UDT_CLCVision_In.L5X: importable DataType exports (UDT_CLCVis_Out = 128 bytes,
  UDT_CLCVis_In = 400 bytes with nested UDT_CLCVis_Result and UDT_CLCVis_Counters). BOOL members are packed the way
  Logix stores them (BIT members on hidden SINT hosts), so the 32 control/status bits occupy bytes 0-3 and every
  DINT lands on 4 x its assembly index; logix_layout() computes that layout and the tests prove it, which is the
  alignment caveat of QA 13 section 3.5 item 6 checked by code instead of by hand.
* tags.csv: one row per member with assembly DINT/bit, module address (Vision:I.Data[n].b) and UDT path.
* modbus_map.csv: register-level map of the Modbus mirror (low word first).
* modbus_register_map.csv / .md (register_map_files, not part of export_all): the map a Modbus master programmer
  needs, by tag: register and 1-based address, function code, word order, the bit inside the 16-bit register for
  BOOLs, R or R/W, meaning and enumerated values (served by the PLC page next to the exports).
"""
from __future__ import annotations

import csv
import io
import re
from typing import Any
from dataclasses import dataclass
from datetime import datetime
from xml.sax.saxutils import quoteattr

from . import map as m
from .modbus import HR_MIRROR_BASE, HR_OUT_BASE, IR_BASE

UDT_OUT, UDT_IN, UDT_RESULT, UDT_COUNTERS = "UDT_CLCVis_Out", "UDT_CLCVis_In", "UDT_CLCVis_Result", "UDT_CLCVis_Counters"
_ALIGN = {"SINT": 1, "BOOL": 1, "DINT": 4, "REAL": 4}
_SIZE = {"SINT": 1, "DINT": 4, "REAL": 4}


@dataclass(frozen=True)
class Member:
    name: str
    data_type: str            # BOOL | SINT | DINT | REAL | a UDT name
    dimension: int = 0        # 0 = scalar
    description: str = ""
    radix: str = "Decimal"


def _bools(fields: tuple[m.Field, ...], bool_count: int, spare_prefix: str) -> list[Member]:
    """The packed BOOL members of DINT 0, in bit order; unused bits become named spares (Spare14-Spare31)."""
    bits = {f.bit: f for f in fields if f.type == "BOOL"}
    return [Member(bits[b].member if b in bits else f"{spare_prefix}{b}", "BOOL",
                   description=bits[b].description if b in bits else "Spare, must be 0") for b in range(bool_count)]


def _word(f: m.Field) -> Member:
    radix = "ASCII" if f.kind == "text" else ("Float" if f.type == "REAL" else "Decimal")
    return Member(f.member, f.type, f.count if f.count > 1 else 0, f"DINT {f.dint}: {f.description}", radix)


def udt_definitions() -> dict[str, list[Member]]:
    """name -> members, dependencies first."""
    res = [_word(f) for f in m.IN_FIELDS if f.group == "Res"]
    cnt = [_word(f) for f in m.IN_FIELDS if f.group == "Cnt"]
    out = _bools(m.OUT_FIELDS, 32, "Spare") + [_word(f) for f in m.OUT_FIELDS if f.type != "BOOL"]
    inp = _bools(m.IN_FIELDS, 32, "Spare")
    for f in m.IN_FIELDS:
        if f.type == "BOOL" or f.group == "Cnt" or (f.group == "Res" and f.name != "Res.PartSeqEcho"):
            continue
        if f.name == "Res.PartSeqEcho":
            inp.append(Member("Res", UDT_RESULT, 0, "DINT 18-74: presented result (valid only while ResultValid)",
                              "NullType"))
        else:
            inp.append(_word(f))
    # counters block sits between the result block and the camera masks (DINT 75-87)
    idx = next(i for i, mem in enumerate(inp) if mem.name == "CameraRequiredMask")
    inp.insert(idx, Member("Cnt", UDT_COUNTERS, 0, "DINT 75-87: counters and health", "NullType"))
    return {UDT_RESULT: res, UDT_COUNTERS: cnt, UDT_OUT: out, UDT_IN: inp}


def logix_layout(udt: str, defs: dict[str, list[Member]] | None = None) -> tuple[int, dict[str, int]]:
    """(size in bytes, {member: byte offset}) using Logix rules: consecutive BOOLs share hidden SINT hosts,
    SINT align 1, DINT/REAL/UDT align 4, UDT size rounded up to 4."""
    defs = defs or udt_definitions()
    offset, layout, bool_run = 0, {}, 0
    for mem in defs[udt]:
        if mem.data_type == "BOOL":
            if bool_run % 8 == 0:
                offset += 1                     # a new hidden SINT host
            layout[mem.name] = (offset - 1) * 8 + bool_run % 8     # bit position for BOOLs
            bool_run += 1
            continue
        bool_run = 0
        if mem.data_type in defs:
            align, size = 4, logix_layout(mem.data_type, defs)[0]
        else:
            align, size = _ALIGN[mem.data_type], _SIZE[mem.data_type] * max(1, mem.dimension)
        offset = (offset + align - 1) // align * align
        layout[mem.name] = offset
        offset += size
    return (offset + 3) // 4 * 4, layout


def _cdata(text: str) -> str:
    return "<![CDATA[" + text.replace("]]>", "]] >") + "]]>"


def _datatype_xml(name: str, members: list[Member], use: str, description: str) -> str:
    lines = [f'<DataType Name="{name}" Family="NoFamily" Class="User" Use="{use}">',
             f"<Description>{_cdata(description)}</Description>", "<Members>"]
    host, bit_index = "", 0
    for mem in members:
        if mem.data_type == "BOOL":
            if bit_index % 8 == 0:
                host = f"ZZZZZZZZZZ{name}{bit_index // 8}"
                lines.append(f'<Member Name="{host}" DataType="SINT" Dimension="0" Radix="Decimal" Hidden="true" '
                             'ExternalAccess="Read/Write"/>')
            lines.append(f'<Member Name={quoteattr(mem.name)} DataType="BIT" Dimension="0" Radix="Decimal" '
                         f'Hidden="false" Target="{host}" BitNumber="{bit_index % 8}" ExternalAccess="Read/Write">')
            bit_index += 1
        else:
            bit_index = 0
            lines.append(f'<Member Name={quoteattr(mem.name)} DataType="{mem.data_type}" Dimension="{mem.dimension}" '
                         f'Radix="{mem.radix}" Hidden="false" ExternalAccess="Read/Write">')
        lines.append(f"<Description>{_cdata(mem.description)}</Description>")
        lines.append("</Member>")
    lines += ["</Members>", "</DataType>"]
    return "\n".join(lines)


def l5x(target: str, now: datetime | None = None) -> str:
    """Studio 5000 DataType export of target with its nested UDTs as context."""
    defs = udt_definitions()
    deps = [UDT_RESULT, UDT_COUNTERS] if target == UDT_IN else []
    stamp = (now or datetime.now()).strftime("%a %b %d %H:%M:%S %Y")
    descr = {UDT_OUT: "CLC vision output assembly 150 (PLC -> vision), interface v1.0, 32 DINT",
             UDT_IN: "CLC vision input assembly 100 (vision -> PLC), interface v1.0, 100 DINT",
             UDT_RESULT: "CLC vision result block (input DINT 18-74)",
             UDT_COUNTERS: "CLC vision counters (input DINT 75-87)"}
    body = [_datatype_xml(d, defs[d], "Context", descr[d]) for d in deps]
    body.append(_datatype_xml(target, defs[target], "Target", descr[target]))
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<RSLogix5000Content SchemaRevision="1.0" SoftwareRevision="32.00" TargetName="{target}" '
        f'TargetType="DataType" ContainsContext="{"true" if deps else "false"}" ExportDate="{stamp}" '
        'ExportOptions="References NoRawData L5KData DecoratedData ForceProtectedEncoding AllProjDocTrans">',
        '<Controller Use="Context" Name="CLC_Vision">',
        '<DataTypes Use="Context">', *body, "</DataTypes>", "</Controller>", "</RSLogix5000Content>", ""])


def tags_csv(module: str = "Vision", in_tag: str = "VIS1_In", out_tag: str = "VIS1_Out") -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["Direction", "Assembly", "Name", "DINT", "Bit", "DataType", "ModuleAddress", "UdtPath",
                "Description"])
    for direction, asm, fields, io_letter, tag in (("PLC->Vision", m.OUTPUT_ASSEMBLY, m.OUT_FIELDS, "O", out_tag),
                                                   ("Vision->PLC", m.INPUT_ASSEMBLY, m.IN_FIELDS, "I", in_tag)):
        for f in fields:
            addr = f"{module}:{io_letter}.Data[{f.dint}]" + (f".{f.bit}" if f.bit is not None else "")
            if f.size_dints > 1:
                addr = f"{module}:{io_letter}.Data[{f.dint}..{f.dint + f.size_dints - 1}]"
            w.writerow([direction, asm, f.name, f.dint, "" if f.bit is None else f.bit, f.logix_type, addr,
                        f"{tag}.{f.name}", f.description])
    return buf.getvalue()


def modbus_csv() -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["Table", "Register", "Register_1based", "Word", "DINT", "Bit", "Name", "DataType", "Access",
                "Description"])
    layout = (("Input registers", IR_BASE, 30001, m.IN_FIELDS, "R"),
              ("Holding registers", HR_OUT_BASE, 40001, m.OUT_FIELDS, "R/W (refused while another owner holds it)"),
              ("Holding registers (mirror)", HR_MIRROR_BASE, 40001, m.IN_FIELDS, "R"))
    for table, base, one, fields, access in layout:
        for f in fields:
            for k in range(max(1, f.size_dints)):
                dint = f.dint + k
                name = f.name if f.size_dints <= 1 else f"{f.name}[{k}]"
                if f.type == "BOOL":
                    word = "low" if f.bit < 16 else "high"
                    reg = base + 2 * dint + (0 if f.bit < 16 else 1)
                    w.writerow([table, reg, one + reg, word, dint, f.bit, name, "BOOL", access, f.description])
                    continue
                for word, off in (("low", 0), ("high", 1)):
                    reg = base + 2 * dint + off
                    w.writerow([table, reg, one + reg, word, dint, "", name, f.logix_type, access, f.description])
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------- Modbus register map
REGISTER_MAP_COLUMNS = ("Tag", "Direction", "Table", "FunctionCodes", "Register", "Address_1based", "MirrorHolding",
                        "Word", "RegisterBit", "DINT", "DINTBit", "DataType", "Access", "Meaning", "Values")
REGISTER_RULES = (
    "Registers are 0-based (Address_1based = classic 3xxxx / 4xxxx notation); unit id: any.",
    "Every DINT / REAL is two registers, LOW word first (word order CDAB); bytes inside a register are big-endian "
    "as Modbus defines. REAL = IEEE-754 single. Text / SINT arrays: element 2j in bits 0-7, 2j+1 in bits 8-15.",
    "BOOLs: DINT bit b lives in register 2 x DINT + (b // 16), RegisterBit = b % 16 (bits 16-31 are in the HIGH word).",
    "Write the output assembly (holding 0-63) with FC16; write data words in an earlier request than the flag that "
    "uses them. The first accepted write makes the master the owner; writes are refused with exception 04 while "
    "another owner (the internal virtual PLC) holds the image.",
    "Heartbeat: change PLC_Heartbeat every 100-250 ms; no change for 1 s = fault 1001 (PLC heartbeat lost), "
    "outputs treated as 0, results in flight discarded. Watch VisionHeartbeat (changes every 100 ms) the same way.",
    "Read the input assembly with FC4 (input registers 0-199, at most 125 per request: e.g. 0-99 and 100-199) or "
    "with FC3 from the read-only holding mirror (MirrorHolding = 1000 + register).",
)


def _values(f: m.Field) -> str:
    """Enumerated meaning of coded words (bit texts, reason codes, status names)."""
    from ..model.status import TotalStatus
    if f.name == "NotReadyReasons":
        return "; ".join(f"bit {b} {', '.join(m.not_ready_text(1 << b))}" for b in range(32) if m.not_ready_text(1 << b))
    if f.name == "OfflineReason":
        return "; ".join(f"{k} {v}" for k, v in m.OFFLINE_REASONS.items())
    if f.name == "VisionStatePackML":
        return "; ".join(f"{v} {k}" for k, v in m.PACKML.items())
    if f.name in ("Res.TotalStatusCode", "Cnt.ChallengeLastResultCode"):
        return "; ".join(f"{s.value} {s.name}" for s in TotalStatus)
    if f.name == "CmdResultCode":
        return "; ".join(f"{k} {v}" for k, v in m.CMD_RESULT.items())
    if f.name == "CmdCode":
        return "; ".join(f"{k} {c.name}" for k, c in sorted(m.COMMAND_CODES.items()))
    if f.name in ("FaultCode", "WarningCode"):
        return "see the fault table (/api/plc/faults); 0 = none"
    if f.name in ("InterfaceVersion", "InterfaceVersionExpected"):
        return "16#0100 = v1.0"
    return ""


def modbus_register_map() -> list[dict[str, object]]:
    """One row per register a Modbus master touches, by tag (both assemblies)."""
    rows: list[dict[str, object]] = []
    for direction, table, fcs, base, one, mirror, fields, access in (
            ("PLC->Vision", "Holding", "FC3 read, FC16 write", HR_OUT_BASE, 40001, None, m.OUT_FIELDS, "R/W"),
            ("Vision->PLC", "Input", "FC4 read (FC3 at MirrorHolding)", IR_BASE, 30001, HR_MIRROR_BASE, m.IN_FIELDS,
             "R")):
        for f in fields:
            common = {"Direction": direction, "Table": table, "FunctionCodes": fcs, "Access": access,
                      "Meaning": f.description, "Values": _values(f)}
            if f.type == "BOOL":
                reg = base + 2 * f.dint + f.bit // 16
                rows.append({"Tag": f.name, **common, "Register": reg, "Address_1based": one + reg,
                             "MirrorHolding": "" if mirror is None else mirror + reg,
                             "Word": "low" if f.bit < 16 else "high", "RegisterBit": f.bit % 16, "DINT": f.dint,
                             "DINTBit": f.bit, "DataType": "BOOL"})
                continue
            per = 4 if f.type == "SINT" else 1
            for k in range(max(1, f.size_dints)):
                if f.size_dints <= 1:
                    tag = f.name
                elif per == 4:
                    tag = f"{f.name}[{4 * k}..{min(f.count, 4 * k + 4) - 1}]"
                else:
                    tag = f"{f.name}[{k}]"
                dtype = f.logix_type if f.size_dints <= 1 else f"{f.type} (array of {f.count})"
                for word, off in (("low", 0), ("high", 1)):
                    reg = base + 2 * (f.dint + k) + off
                    rows.append({"Tag": tag, **common, "Register": reg, "Address_1based": one + reg,
                                 "MirrorHolding": "" if mirror is None else mirror + reg, "Word": word,
                                 "RegisterBit": "", "DINT": f.dint + k, "DINTBit": "", "DataType": dtype})
    return rows


def modbus_register_map_csv() -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=REGISTER_MAP_COLUMNS, lineterminator="\r\n")
    w.writeheader()
    for row in modbus_register_map():
        w.writerow(row)
    return buf.getvalue()


def modbus_register_map_md() -> str:
    """Printable register map: rules first, then one table per direction (word rows of a DINT merged)."""
    lines = [f"# CLC vision - Modbus TCP register map (interface v{m.INTERFACE_VERSION >> 8}.{m.INTERFACE_VERSION & 0xFF})",
             "", *[f"- {rule}" for rule in REGISTER_RULES]]
    for direction, title in (("PLC->Vision", "Output assembly, PLC -> vision (holding registers, R/W)"),
                             ("Vision->PLC", "Input assembly, vision -> PLC (input registers, R)")):
        lines += ["", f"## {title}", "", "| Tag | Register (1-based) | Word / bit | DINT.bit | Type | Meaning |",
                  "|---|---|---|---|---|---|"]
        rows = [r for r in modbus_register_map() if r["Direction"] == direction]
        i = 0
        while i < len(rows):
            r = rows[i]
            if r["DataType"] == "BOOL":
                where = f"{r['Register']} ({r['Address_1based']})"
                wb = f"{r['Word']} word, bit {r['RegisterBit']}"
                db = f"{r['DINT']}.{r['DINTBit']}"
                i += 1
            else:
                hi = rows[i + 1]
                where = f"{r['Register']}-{hi['Register']} ({r['Address_1based']}-{hi['Address_1based']})"
                wb, db = "low, high", str(r["DINT"])
                i += 2
            meaning = str(r["Meaning"]) + (f" Values: {r['Values']}." if r["Values"] else "")
            lines.append(f"| {r['Tag']} | {where} | {wb} | {db} | {r['DataType']} | {meaning.replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def register_map_files() -> dict[str, str]:
    """The Modbus register map downloads (kept out of export_all, whose file set is part of the service API)."""
    return {"modbus_register_map.csv": modbus_register_map_csv(), "modbus_register_map.md": modbus_register_map_md()}


def export_all() -> dict[str, str]:
    return {"UDT_CLCVision_Out.L5X": l5x(UDT_OUT), "UDT_CLCVision_In.L5X": l5x(UDT_IN),
            "tags.csv": tags_csv(), "modbus_map.csv": modbus_csv()}



# ---------------------------------------------------------------------------------------------- tag names, check map
_LOGIX_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")


def valid_tag_name(name: str) -> bool:
    """Studio 5000 rules: letter or underscore first, then letters, digits and single underscores, no trailing
    underscore, at most 40 characters."""
    return bool(_LOGIX_NAME.match(name or "")) and "__" not in name and not name.endswith("_")


def check_map(program: Any, in_tag: str = "VIS1_In") -> list[dict[str, object]]:
    """Which check of a program the PLC sees where: check n (program order, 1-based) = Res.CheckStatus[n-1],
    Res.FailMask bit n-1, Res.CheckValue[n-1] (first 16) and Res.FirstFailCheck = n. Moving a check changes its
    position; renaming it does not (the HMI text comes from this map)."""
    rows: list[dict[str, object]] = []
    for i, t in enumerate(program.tools):
        n = i + 1
        sent = i < m.MAX_CHECKS
        rows.append({
            "check": n, "tool_id": t.id, "name": t.name or t.id, "type": t.type, "gating": bool(t.gating),
            "enabled": bool(t.enabled), "camera_role": t.camera_role,
            "fail_mask_bit": i if sent else None,
            "check_status_tag": f"{in_tag}.Res.CheckStatus[{i}]" if sent else "",
            "check_value_tag": f"{in_tag}.Res.CheckValue[{i}]" if i < m.MAX_CHECK_VALUES else "",
            "first_fail_check": n if sent else None,
            "note": "" if sent else f"beyond check {m.MAX_CHECKS}: reported in TotalStatus only",
        })
    return rows


def check_map_csv(program: Any, in_tag: str = "VIS1_In") -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["Program", "Revision", "Signature", "Check", "FailMaskBit", "CheckStatusTag", "CheckValueTag",
                "FirstFailCheck", "ToolId", "Name", "Type", "Gating", "Enabled", "CameraRole", "Note"])
    sig = f"16#{program.plc_signature() & 0xFFFFFFFF:08X}"
    for r in check_map(program, in_tag):
        w.writerow([program.number, program.revision, sig, r["check"], "" if r["fail_mask_bit"] is None else r["fail_mask_bit"],
                    r["check_status_tag"], r["check_value_tag"], "" if r["first_fail_check"] is None else r["first_fail_check"],
                    r["tool_id"], r["name"], r["type"], "yes" if r["gating"] else "report only",
                    "yes" if r["enabled"] else "no", r["camera_role"] or "", r["note"]])
    return buf.getvalue()
