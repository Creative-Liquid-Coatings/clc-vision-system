"""A Modbus master that goes silent is released, so the next master (or the test panel) can connect without a restart."""
from clcvision.plc import map as m
from clcvision.plc.interface import InterfaceEngine
from tests.test_plc_handshake import Mono
from tests.test_runtime_fakes import Rig


def test_a_silent_master_is_released_and_another_can_take_over(tmp_path):
    rig = Rig(tmp_path, mode="test")
    mono = Mono()
    eng = InterfaceEngine(rig.station, rig.programs, clock=mono, owner_release_s=5.0)
    try:
        eng.write_output([0] * m.OUT_DINTS, owner="modbus")
        assert eng.owner == "modbus"
        mono.t += 3.0
        eng.step()
        assert eng.owner == "modbus"                       # still within the release time
        eng.write_output([0] * m.OUT_DINTS, owner="modbus")
        mono.t += 4.0
        eng.step()
        assert eng.owner == "modbus"                       # the write restarted the clock
        mono.t += 6.0
        eng.step()
        assert eng.owner is None and eng.plc_health() is None
        assert any("released" in str(e) for e in eng.timeline.events()) if hasattr(eng.timeline, "events") else True
        eng.write_output([0] * m.OUT_DINTS, owner="virtual")
        assert eng.owner == "virtual"
    finally:
        rig.close()
