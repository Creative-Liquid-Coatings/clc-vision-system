import hashlib
import struct

import pytest

from clcvision.plc import map as m


def _coverage(fields, size):
    used = {}
    for f in fields:
        if f.type == "BOOL":
            assert f.dint == 0
            continue
        for i in range(f.size_dints):
            assert f.dint + i not in used, f"{f.name} overlaps {used.get(f.dint + i)}"
            used[f.dint + i] = f.name
    return set(range(1, size)) - set(used)


def test_assemblies_cover_every_dint_exactly_once():
    assert _coverage(m.OUT_FIELDS, m.OUT_DINTS) == set()
    assert _coverage(m.IN_FIELDS, m.IN_DINTS) == set()
    assert len({f.bit for f in m.OUT_FIELDS if f.type == "BOOL"}) == 14
    assert len({f.bit for f in m.IN_FIELDS if f.type == "BOOL"}) == 31


@pytest.mark.parametrize("name,dint", [("PLC_Heartbeat", 1), ("ProgramNumberReq", 2), ("PartSeq", 4),
                                       ("ChallengePartID", 10), ("PartID", 14), ("InterfaceVersionExpected", 31)])
def test_output_indices_match_spec(name, dint):
    assert m.OUT[name].dint == dint


@pytest.mark.parametrize("name,dint", [("NotReadyReasons", 1), ("ActiveProgramSignature", 8), ("FaultCode", 10),
                                       ("LatchedPartSeq", 17), ("Res.PartSeqEcho", 18), ("Res.TotalStatusCode", 23),
                                       ("Res.Timestamp_us", 30), ("Res.CheckStatus", 40), ("Res.CheckValue", 48),
                                       ("Res.CodeText", 65), ("Cnt.TotalCount", 75), ("Res_CameraMask", 91),
                                       ("InterfaceVersion", 99)])
def test_input_indices_match_spec(name, dint):
    assert m.IN[name].dint == dint


def test_bits_match_spec():
    assert (m.OUT["Trigger"].bit, m.OUT["ResultAck"].bit, m.OUT["LaunchMode"].bit) == (1, 2, 13)
    assert (m.IN["TriggerReady"].bit, m.IN["ResultValid"].bit, m.IN["ResultOK"].bit,
            m.IN["PLCHeartbeatOK"].bit, m.IN["ResultIsTest"].bit) == (2, 6, 8, 27, 30)


def test_round_trip_all_fields():
    values = {}
    for i, f in enumerate(m.IN_FIELDS):
        if f.type == "BOOL":
            values[f.name] = i % 2 == 0
        elif f.kind == "text":
            values[f.name] = "AB12-xyz"[:f.count]
        elif f.kind == "int64":
            values[f.name] = 1_763_500_000_123_456
        elif f.type == "SINT":
            values[f.name] = [(k % 7) - 2 for k in range(f.count)]
        elif f.type == "REAL":
            values[f.name] = [0.5 * k for k in range(f.count)] if f.count > 1 else -12.25
        elif f.count > 1:
            values[f.name] = [k - 3 for k in range(f.count)]
        else:
            values[f.name] = -(i * 1000 + 7)
    image = m.encode_input(values)
    assert len(image) == 100 and all(-2**31 <= v < 2**31 for v in image)
    assert m.decode_input(image) == values
    out = {"Trigger": True, "TriggerEnable": True, "PartSeq": 2**31 - 1, "CmdParam": [1, -2, 3, -4],
           "PartID": "LOT-4711", "InterfaceVersionExpected": m.INTERFACE_VERSION}
    back = m.decode_output(m.encode_output(out))
    assert {k: back[k] for k in out} == out and back["ResultAck"] is False


def test_signature_test_vector_and_wrapping():
    sig = int.from_bytes(hashlib.sha256(b"abc").digest()[:4], "big", signed=True)
    assert sig == -1166534977
    img = m.encode_input({"ActiveProgramSignature": sig})
    assert struct.pack("<i", img[8]) == bytes.fromhex("BF1678BA")
    assert m.to_int32(2**32 + 5) == 5 and m.to_int32(2**31) == -2**31
    assert m.decode_input(m.encode_input({"SystemReady": True, "ResultIsTest": True}))["ResultIsTest"]


def test_fault_and_command_tables():
    codes = {f.code for f in m.FAULT_CODES}
    assert {1001, 1003, 1201, 1202, 1203, 2001, 2003, 2004, 3001, 3002, 3003, 3004, 5002, 6001, 6002} <= codes
    assert all(len(f.text) <= 40 and f.action for f in m.FAULT_CODES)
    assert m.fault(6002).severity == "Fault" and m.fault(4242).code == 4242
    assert sorted(m.COMMAND_CODES) == [10, 13, 24, 25, 45, 64, 68, 80, 82, 100, 101]
    assert m.not_ready_text((1 << 7) | (1 << 10)) == ["challenge required", "PLC heartbeat lost"]
    with pytest.raises(ValueError):
        m.decode_input([0] * 99)
