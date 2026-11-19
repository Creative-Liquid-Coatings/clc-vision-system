import socket

import pytest
from pymodbus.client import ModbusTcpClient

from clcvision.plc import map as m
from clcvision.plc.interface import InterfaceEngine
from clcvision.plc.modbus import ModbusMirror, dints_to_registers, registers_to_dints
from clcvision.plc.virtual import VirtualPLC
from tests.test_runtime_fakes import Rig


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_register_packing_low_word_first():
    assert dints_to_registers([0x00010002, -1]) == [2, 1, 0xFFFF, 0xFFFF]
    assert registers_to_dints([2, 1, 0xFFFF, 0xFFFF]) == [0x00010002, -1]


@pytest.fixture()
def mirror(tmp_path):
    rig = Rig(tmp_path, mode="run")
    engine = InterfaceEngine(rig.station, rig.programs)
    engine.step()
    mb = ModbusMirror(engine, port=_free_port())
    mb.start()
    client = ModbusTcpClient("127.0.0.1", port=mb.port, timeout=2)
    assert client.connect()
    yield rig, engine, mb, client
    client.close()
    mb.stop()
    rig.close()


def test_read_input_registers_and_mirror(mirror):
    rig, engine, mb, client = mirror
    image = engine.read_input()
    r = client.read_input_registers(0, count=100, device_id=1)
    r2 = client.read_input_registers(100, count=100, device_id=1)
    assert not r.isError() and not r2.isError()
    regs = r.registers + r2.registers
    assert registers_to_dints(regs) == image
    assert regs[198:200] == [m.INTERFACE_VERSION, 0]
    h = client.read_holding_registers(1000 + 2 * 6, count=2, device_id=1)
    assert registers_to_dints(h.registers) == [image[6]]                 # ActiveProgramNumber
    assert client.write_register(1000, 1, device_id=1).isError()        # mirror is read-only


def test_holding_write_takes_ownership_and_virtual_owner_refuses(mirror):
    rig, engine, mb, client = mirror
    assert not client.write_registers(2 * 4, dints_to_registers([4711]), device_id=1).isError()
    assert engine.owner == "modbus" and engine.output_image()[4] == 4711
    back = client.read_holding_registers(8, count=2, device_id=1)
    assert registers_to_dints(back.registers) == [4711]
    engine.detach("modbus")
    plc = VirtualPLC(engine)
    plc.start(threaded=False)
    refused = client.write_registers(0, [1, 0], device_id=1)
    assert refused.isError() and getattr(refused, "exception_code", None) == 4
    assert engine.owner == "virtual"
    plc.stop()


def test_stop_is_clean_and_busy_port_is_reported(tmp_path):
    rig = Rig(tmp_path, mode="run")
    engine = InterfaceEngine(rig.station, rig.programs)
    port = _free_port()
    mb = ModbusMirror(engine, port=port)
    mb.start()
    assert mb.running
    mb.stop()
    assert not mb.running
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    busy = ModbusMirror(engine, port=blocker.getsockname()[1])
    with pytest.raises(RuntimeError):
        busy.start(timeout=3)
    blocker.close()
    rig.close()
