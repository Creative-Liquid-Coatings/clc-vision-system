import pytest

from clcvision.plc.service import PlcServiceImpl
from clcvision.runtime.services import ServiceError
from tests.test_runtime_fakes import Rig, wait_for


@pytest.fixture()
def svc(tmp_path):
    rig = Rig(tmp_path, mode="test")          # the PLC test panel works in Test mode only
    s = PlcServiceImpl(rig.settings, rig.station, rig.programs)
    s.start()
    yield rig, s
    s.stop()
    rig.close()


def test_threaded_virtual_plc_end_to_end(svc):
    rig, s = svc
    with pytest.raises(ServiceError) as e:
        s.virtual_plc("trigger")
    assert e.value.code == "virtual-plc-stopped"
    s.virtual_plc("start")
    assert wait_for(lambda: s.snapshot()["plc_heartbeat_ok"])
    s.virtual_plc("load", number=7)
    assert wait_for(lambda: "7" in s.snapshot()["virtual_plc"]["approved_signatures"])
    assert wait_for(lambda: s.snapshot()["input"]["TriggerReady"])
    s.virtual_plc("trigger", part_seq=11)
    assert wait_for(lambda: s.snapshot()["virtual_plc"]["last_result"] is not None)
    snap = s.snapshot()
    last = snap["virtual_plc"]["last_result"]
    assert last["part_seq"] == 11 and last["is_test"] and last["verdict"] == "REJECT"   # Test mode: TEST result
    assert snap["owner"] == "virtual" and snap["connection"] == "virtual"
    assert snap["interface_version"] == "16#0100" and len(snap["timeline"]) <= 50
    assert snap["heartbeat_ages_ms"]["plc"] is not None
    s.virtual_plc("heartbeat_off")
    assert wait_for(lambda: s.snapshot()["input"]["FaultCode"] == 1001)
    snap = s.snapshot()
    assert any(n["bit"] == 10 for n in snap["not_ready"]) and snap["fault_code"]["code"] == 1001
    with pytest.raises(ServiceError):
        s.virtual_plc("dance")
    s.virtual_plc("stop")
    assert s.snapshot()["owner"] is None


def test_test_panel_is_test_mode_only(tmp_path):
    rig = Rig(tmp_path, mode="test")
    s = PlcServiceImpl(rig.settings, rig.station, rig.programs)
    s.start()
    try:
        s.virtual_plc("start")
        assert wait_for(lambda: s.snapshot()["owner"] == "virtual")
        rig.station.set_mode("production", "eng")
        assert wait_for(lambda: s.snapshot()["owner"] is None)       # stopped by itself: the line PLC can connect
        with pytest.raises(ServiceError) as e:
            s.virtual_plc("start")
        assert e.value.code == "test-panel-production"
        s.virtual_plc("stop")                                          # always allowed
    finally:
        s.stop()
        rig.close()


def test_tables_and_export(svc):
    _, s = svc
    assert any(f["code"] == 6002 and f["action"] for f in s.fault_table())
    assert {c["code"] for c in s.command_table()} >= {24, 82, 100}
    assert set(s.tag_export()) == {"UDT_CLCVision_Out.L5X", "UDT_CLCVision_In.L5X", "tags.csv", "modbus_map.csv"}
    assert s.snapshot()["modbus"]["port"] == 0
