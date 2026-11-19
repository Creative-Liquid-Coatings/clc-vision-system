import csv
import io
import xml.dom.minidom

from clcvision.plc import export as e
from clcvision.plc import map as m


def test_udt_sizes_match_assemblies_exactly():
    assert e.logix_layout(e.UDT_OUT)[0] == 4 * m.OUT_DINTS == 128
    assert e.logix_layout(e.UDT_IN)[0] == 4 * m.IN_DINTS == 400
    assert e.logix_layout(e.UDT_RESULT)[0] == 4 * (75 - 18)
    assert e.logix_layout(e.UDT_COUNTERS)[0] == 4 * (88 - 75)


def test_every_member_offset_is_four_times_its_dint():
    _, out = e.logix_layout(e.UDT_OUT)
    for f in m.OUT_FIELDS:
        assert out[f.member] == (f.bit if f.type == "BOOL" else 4 * f.dint), f.name
    _, inp = e.logix_layout(e.UDT_IN)
    _, res = e.logix_layout(e.UDT_RESULT)
    _, cnt = e.logix_layout(e.UDT_COUNTERS)
    for f in m.IN_FIELDS:
        if f.group == "Res":
            assert inp["Res"] + res[f.member] == 4 * f.dint, f.name
        elif f.group == "Cnt":
            assert inp["Cnt"] + cnt[f.member] == 4 * f.dint, f.name
        else:
            assert inp[f.member] == (f.bit if f.type == "BOOL" else 4 * f.dint), f.name


def test_export_files_parse():
    files = e.export_all()
    assert set(files) == {"UDT_CLCVision_Out.L5X", "UDT_CLCVision_In.L5X", "tags.csv", "modbus_map.csv"}
    doc = xml.dom.minidom.parseString(files["UDT_CLCVision_In.L5X"].encode())
    names = [d.getAttribute("Name") for d in doc.getElementsByTagName("DataType")]
    assert names == [e.UDT_RESULT, e.UDT_COUNTERS, e.UDT_IN]
    out = xml.dom.minidom.parseString(files["UDT_CLCVision_Out.L5X"].encode())
    bits = [x for x in out.getElementsByTagName("Member") if x.getAttribute("DataType") == "BIT"]
    assert len(bits) == 32 and bits[1].getAttribute("Name") == "Trigger"
    tags = list(csv.DictReader(io.StringIO(files["tags.csv"])))
    assert len(tags) == len(m.OUT_FIELDS) + len(m.IN_FIELDS)
    trig = next(t for t in tags if t["Name"] == "Trigger")
    assert trig["ModuleAddress"] == "Vision:O.Data[0].1"
    regs = list(csv.DictReader(io.StringIO(files["modbus_map.csv"])))
    tsc = [r for r in regs if r["Name"] == "Res.TotalStatusCode" and r["Table"] == "Input registers"]
    assert [(r["Register"], r["Word"]) for r in tsc] == [("46", "low"), ("47", "high")]
