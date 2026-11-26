"""Lane TIDYB: a web request on the station's PLC (Modbus) port is one plain warning, not an ERROR per request
(QA3: every such knock turned Health yellow)."""
import logging
import socket
import time

import pytest
from pymodbus.client import ModbusTcpClient

from clcvision.ops.health import _noise
from clcvision.plc import modbus as mbmod
from clcvision.plc.interface import InterfaceEngine
from clcvision.plc.modbus import ModbusMirror, _recv_bytes
from tests.test_runtime_fakes import Rig


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _knock(port: int, data: bytes) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
        s.sendall(data)
        time.sleep(0.15)


class _Grab(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture()
def mirror(tmp_path, monkeypatch):
    # a fresh filter for this test: an earlier test's ModbusMirror left the process-wide one (with its counts and its
    # hourly note memory) on pymodbus' logger - take it off for the test and put it back afterwards
    pylog = logging.getLogger("pymodbus.logging")
    earlier = [f for f in pylog.filters if isinstance(f, mbmod.ForeignClientLog)]
    for f in earlier:
        pylog.removeFilter(f)
    monkeypatch.setattr(mbmod, "_FOREIGN", None)
    rig = Rig(tmp_path, mode="run")
    engine = InterfaceEngine(rig.station, rig.programs)
    engine.step()
    mb = ModbusMirror(engine, port=_free_port())
    grab = _Grab()
    pylog.addHandler(grab)
    mb.start()
    yield mb, grab
    mb.stop()
    pylog.removeHandler(grab)
    if mbmod._FOREIGN is not None:
        pylog.removeFilter(mbmod._FOREIGN)
    for f in earlier:
        pylog.addFilter(f)
    rig.close()


def _wait(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def test_web_requests_on_the_modbus_port_are_one_warning_and_counted(mirror):
    mb, grab = mirror
    for _ in range(3):
        _knock(mb.port, f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{mb.port}\r\n\r\n".encode())
    assert _wait(lambda: mb.info()["foreign_clients"]["count"] >= 3)
    errors = [r for r in grab.records if r.levelno >= logging.ERROR]
    assert errors == [], [r.getMessage() for r in errors]
    warnings = [r for r in grab.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert 'a web request ("GET / HTTP/1.1")' in text and "not a PLC or station fault" in text
    assert "0x47" not in text and "Invalid Modbus protocol id" not in text
    info = mb.info()["foreign_clients"]
    assert info["count"] == 3 and info["web_requests"] == 3 and info["last_sample"] == "GET / HTTP/1.1"


def test_a_real_modbus_master_still_works_and_logs_nothing_foreign(mirror):
    mb, grab = mirror
    _knock(mb.port, b"GET / HTTP/1.1\r\n\r\n")
    client = ModbusTcpClient("127.0.0.1", port=mb.port, timeout=2)
    assert client.connect()
    try:
        rr = client.read_input_registers(0, count=4)
        assert not rr.isError()
    finally:
        client.close()
    assert not [r for r in grab.records if r.levelno >= logging.ERROR]


def test_non_http_garbage_is_named_as_not_modbus(mirror):
    mb, grab = mirror
    _knock(mb.port, bytes([0, 1, 0x12, 0x34, 0, 6, 1, 3, 0, 0, 0, 1]))
    assert _wait(lambda: mb.info()["foreign_clients"]["count"] >= 1)
    warnings = [r.getMessage() for r in grab.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "data that is not Modbus TCP (00 01 12 34" in warnings[0]
    assert mb.info()["foreign_clients"]["web_requests"] == 0


def test_another_note_comes_after_an_hour_with_the_count(mirror, monkeypatch):
    mb, grab = mirror
    _knock(mb.port, b"GET / HTTP/1.1\r\n\r\n")
    _knock(mb.port, b"GET / HTTP/1.1\r\n\r\n")
    assert _wait(lambda: mb.info()["foreign_clients"]["count"] >= 2)
    f = mbmod.foreign_client_log()
    f._logged_at -= mbmod.FOREIGN_LOG_EVERY_S + 1
    _knock(mb.port, b"POST /x HTTP/1.1\r\n\r\n")
    assert _wait(lambda: mb.info()["foreign_clients"]["count"] >= 3)
    warnings = [r.getMessage() for r in grab.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2 and warnings[1].endswith("1 more since the last note.")


def test_recv_bytes_and_health_noise():
    msg = ("Invalid Modbus protocol id: 21536\n>>>>> recv: 0x47 0x45 0x54 0x20 0x2f 0x20 0x48 0x54 0x54 0x50 0x2f 0x31 "
           "0x2e 0x31 0xd 0xa 0xd 0xa extra data: ")
    assert _recv_bytes(msg).startswith(b"GET / HTTP/1.1")
    # the Health page's noise rule (lane FIX2) still lists an old ERROR line from before this filter as noise
    assert _noise({"logger": "pymodbus.logging", "level": "ERROR", "message": msg})
