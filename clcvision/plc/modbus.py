"""Modbus TCP mirror of the PLC assemblies (lane 10 section 4.3.4) for gateways, HMIs and diagnostics tools.

Register map (0-based PDU addresses; the 3xxxx/4xxxx notation is address + 1):
* Input registers 0-199: the input assembly (vision -> PLC). DINT i occupies registers 2i (LOW word) and 2i+1
  (HIGH word): low word first, the order most masters call "word swapped" / CDAB. Bytes inside a register are
  big-endian as Modbus requires.
* Holding registers 0-63: the output assembly (PLC -> vision), same packing. Writes are accepted only while no
  other owner (for example the virtual PLC) holds the output image; otherwise the server answers exception 04
  (server device failure), so two masters can never fight over the trigger bits. The first accepted write makes
  "modbus" the owner, which also starts heartbeat supervision: a Modbus master must increment PLC_Heartbeat.
* Holding registers 1000-1199: read-only mirror of the input assembly for masters that cannot read input
  registers (writes answer exception 02).

The server runs pymodbus 3.16's asyncio server (SimDevice API) in its own thread and binds 127.0.0.1 by default:
the mirror is a local diagnostics/gateway port, not a plant-network service.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from pymodbus.constants import ExcCodes
from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import SimData, SimDevice
from pymodbus.simulator.simutils import DataType

from . import map as m
from .interface import InterfaceEngine

log = logging.getLogger(__name__)
_PYMODBUS_LOGGER = "pymodbus.logging"
FOREIGN_LOG_EVERY_S = 3600.0
# first bytes of a web request as text: a browser, a port checker or an HTTP probe knocked on the PLC port
_HTTP_STARTS = (b"GET ", b"POST", b"HEAD", b"PUT ", b"OPTI", b"DELE", b"PATC", b"CONN", b"TRAC", b"PRI ")


def _recv_bytes(message: str) -> bytes:
    """The received bytes pymodbus prints after its error (">>>>> recv: 0x47 0x45 0x54 ... extra data: ..."). pymodbus
    lists up to 20 earlier frames before it (also good ones from a real master): the offending one is the last."""
    lines = [ln for ln in message.splitlines() if ">>>>> recv:" in ln]
    out = bytearray()
    for tok in (lines[-1].split("recv:", 1)[1].split("extra data:", 1)[0].split() if lines else []):
        try:
            out.append(int(tok, 16) & 0xFF)
        except ValueError:
            break
    return bytes(out)


class ForeignClientLog(logging.Filter):
    """pymodbus logs every request that is not Modbus TCP (\"Invalid Modbus protocol id: 21536\" plus the bytes) as an
    ERROR, once per request; Health then turned yellow after a web browser, a port checker or an HTTP probe knocked on
    the station's PLC port (QA3). Such a client is not a PLC or station fault: the first one is logged as ONE warning
    in plain words, later ones only counted (another warning at most once an hour, with the count). A real Modbus
    master never sends a non-zero protocol id, so nothing a PLC does is hidden. pymodbus' own \"Repeating....\" line
    after such a record is treated the same."""

    def __init__(self) -> None:
        super().__init__("clcv-modbus-foreign")
        self._lock = threading.Lock()
        self.count = 0
        self.http = 0
        self.first_at: float | None = None
        self.last_at: float | None = None
        self.last_sample = ""
        self._logged_at: float | None = None
        self._since_logged = 0
        self._last_was_foreign = False

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a broken record is not ours to judge
            return True
        foreign = "Invalid Modbus protocol id" in msg or (msg.startswith("Repeating") and self._last_was_foreign)
        if not foreign:
            self._last_was_foreign = False
            return True
        import time
        try:            # pymodbus prints the same error once more as "Repeating...." and then nothing: reset its memory
            from pymodbus.logging import Log  # so every knock reaches this filter and is counted
            Log.last_log_text, Log.repeat_log = "", False
        except Exception:  # noqa: BLE001 - only the count gets less exact
            pass
        data = _recv_bytes(msg)
        is_http = data[:4] in _HTTP_STARTS
        sample = data.split(b"\r\n", 1)[0][:60].decode("ascii", "replace") if is_http else data[:16].hex(" ")
        now = time.time()
        with self._lock:
            self._last_was_foreign = True
            self.count += 1
            self.http += int(is_http)
            self.first_at = self.first_at or now
            self.last_at = now
            self.last_sample = sample or self.last_sample
            due = self._logged_at is None or now - self._logged_at >= FOREIGN_LOG_EVERY_S
            if not due:
                self._since_logged += 1
                return False
            more, self._since_logged, self._logged_at = self._since_logged, 0, now
        what = (f"a web request (\"{sample}\")" if is_http else
                f"data that is not Modbus TCP ({sample or 'no bytes shown'})")
        text = (f"A program that does not speak Modbus sent {what} to this station's PLC (Modbus) port; it was "
                "ignored. This is not a PLC or station fault: usually a web browser, a port checker or an address "
                "typed with the PLC port. Later ones are counted, not logged (at most one note an hour).")
        if more:
            text += f" {more} more since the last note."
        record.msg, record.args = text, ()
        record.levelno, record.levelname = logging.WARNING, logging.getLevelName(logging.WARNING)
        record.exc_info = record.exc_text = None
        return True

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {"count": self.count, "web_requests": self.http, "last_sample": self.last_sample,
                    "first_at": self.first_at, "last_at": self.last_at}


_FOREIGN: ForeignClientLog | None = None
_FOREIGN_LOCK = threading.Lock()


def foreign_client_log() -> ForeignClientLog:
    """The one filter on pymodbus' logger (installed once per process, idempotent)."""
    global _FOREIGN
    with _FOREIGN_LOCK:
        if _FOREIGN is None:
            pylog = logging.getLogger(_PYMODBUS_LOGGER)
            for f in list(pylog.filters):       # one filter only, also after a reload of this module
                if type(f).__name__ == "ForeignClientLog":
                    pylog.removeFilter(f)
            _FOREIGN = ForeignClientLog()
            pylog.addFilter(_FOREIGN)
        return _FOREIGN

OWNER = "modbus"
IR_BASE = 0
HR_OUT_BASE = 0
HR_MIRROR_BASE = 1000
_FC_READ_HOLDING, _FC_READ_INPUT = 3, 4


def dints_to_registers(dints: list[int]) -> list[int]:
    """DINT list -> 16-bit registers, low word first."""
    regs: list[int] = []
    for v in dints:
        u = int(v) & 0xFFFFFFFF
        regs.extend((u & 0xFFFF, u >> 16))
    return regs


def registers_to_dints(regs: list[int]) -> list[int]:
    """16-bit registers (low word first) -> signed DINT list."""
    return [m.to_int32((int(regs[i]) & 0xFFFF) | ((int(regs[i + 1]) & 0xFFFF) << 16))
            for i in range(0, len(regs) - 1, 2)]


class ModbusMirror:
    """Modbus TCP server exposing the InterfaceEngine images. start()/stop() are idempotent and join the thread."""

    def __init__(self, engine: InterfaceEngine, *, host: str = "127.0.0.1", port: int = 1502) -> None:
        self._engine = engine
        self.host = host
        self.port = int(port)
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: Any = None
        self._ready = threading.Event()
        self.error: str | None = None
        foreign_client_log()                 # a web request on this port is one warning, not an ERROR each time

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._server is not None

    def start(self, timeout: float = 5.0) -> None:
        if self.running:
            return
        self._ready.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, name="clcv-modbus", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self.stop()
            raise RuntimeError(f"Modbus server on {self.host}:{self.port} did not start within {timeout:g} s")
        if self.error:
            self._thread.join(timeout)
            self._thread = None
            raise RuntimeError(f"Modbus server on {self.host}:{self.port} failed: {self.error}")

    def stop(self, timeout: float = 5.0) -> None:
        loop, server, thread = self._loop, self._server, self._thread
        if loop is not None and server is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(server.shutdown(), loop).result(timeout)
            except Exception:  # noqa: BLE001 - shutting down; the join below is what matters
                log.warning("Modbus server shutdown raised", exc_info=True)
        if thread is not None:
            thread.join(timeout)
        self._thread = self._server = self._loop = None
        if self._engine.owner == OWNER:
            self._engine.detach(OWNER)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        except Exception as exc:  # noqa: BLE001 - reported through start()
            self.error = f"{type(exc).__name__}: {exc}"
            log.warning("Modbus server stopped: %s", self.error)
        finally:
            self._server = None
            self._ready.set()
            loop.close()

    async def _serve(self) -> None:
        regs = DataType.REGISTERS
        device = SimDevice(id=0, action=self._action, simdata=(
            [SimData(0, count=1, values=False, datatype=DataType.BITS)],
            [SimData(0, count=1, values=False, datatype=DataType.BITS)],
            [SimData(HR_OUT_BASE, count=2 * m.OUT_DINTS, values=0, datatype=regs),
             SimData(HR_MIRROR_BASE, count=2 * m.IN_DINTS, values=0, datatype=regs, readonly=True)],
            [SimData(IR_BASE, count=2 * m.IN_DINTS, values=0, datatype=regs)],
        ))
        server = ModbusTcpServer(device, address=(self.host, self.port))
        await server.serve_forever(background=True)
        self._server = server
        self._ready.set()
        await server.serving

    async def _action(self, function_code: int, start_address: int, address: int, count: int,
                      registers: list[int], set_values: list[int] | list[bool] | None) -> ExcCodes | None:
        """Called by pymodbus before every access: refresh the requested registers, or apply a write."""
        try:
            if set_values is None or function_code in (_FC_READ_HOLDING, _FC_READ_INPUT):
                if function_code == _FC_READ_INPUT:
                    source = dints_to_registers(self._engine.read_input())
                    for i in range(count):
                        registers[address - start_address + i] = source[address - IR_BASE + i]
                elif function_code == _FC_READ_HOLDING:
                    out = dints_to_registers(self._engine.output_image())
                    mirror = dints_to_registers(self._engine.read_input())
                    for i in range(count):
                        a = address + i
                        registers[a - start_address] = mirror[a - HR_MIRROR_BASE] if a >= HR_MIRROR_BASE \
                            else out[a - HR_OUT_BASE]
                return None
            if self._engine.owner not in (None, OWNER):
                return ExcCodes.DEVICE_FAILURE
            image = dints_to_registers(self._engine.output_image())
            for i, value in enumerate(set_values):
                image[address - HR_OUT_BASE + i] = int(value) & 0xFFFF
            self._engine.write_output(registers_to_dints(image), owner=OWNER)
            return None
        except PermissionError:
            return ExcCodes.DEVICE_FAILURE
        except Exception:  # noqa: BLE001 - never crash the server task on one request
            log.exception("Modbus request fc=%s address=%s failed", function_code, address)
            return ExcCodes.DEVICE_FAILURE

    def info(self) -> dict[str, Any]:
        return {"running": self.running, "host": self.host, "port": self.port, "error": self.error,
                "foreign_clients": foreign_client_log().summary(),
                "map": {"input_registers": "0-199 input assembly (low word first)",
                        "holding_registers": "0-63 output assembly; 1000-1199 input mirror (read-only)"}}
