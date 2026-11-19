"""PlcService implementation: the web/diagnostics face of the PLC interface (lane 10 sections 2.6 and 4.1).

Owns the InterfaceEngine scan thread, the virtual PLC and the Modbus mirror. snapshot() is what the diagnostics
page shows: both assemblies decoded, heartbeat ages, owner/connection, not-ready reasons in words, the fault
queue with corrective actions, and the last 50 timeline events. virtual_plc() exposes the safe simulation
actions; nothing here can force an output or bypass the station's gating.
"""
from __future__ import annotations

import logging
from typing import Any

from ..runtime.services import ServiceError
from . import map as m
from .export import export_all
from .interface import InterfaceEngine
import os

from .modbus import ModbusMirror
from .virtual import VirtualPLC

log = logging.getLogger(__name__)

ACTIONS = ("start", "stop", "heartbeat_on", "heartbeat_off", "load", "trigger", "ack", "reset", "fault_reset",
           "challenge", "inhibit", "release_inhibit", "test_mode", "offline", "buffer", "auto_ack", "command",
           "reset_counters", "abort")


class PlcServiceImpl:
    """PlcService Protocol implementation."""

    def __init__(self, settings: Any, station: Any, programs: Any, interface: InterfaceEngine | None = None, *,
                 challenges: Any = None, modbus_host: str | None = None) -> None:
        self._settings = settings
        self.interface = interface or InterfaceEngine(station, programs, challenges)
        self.virtual = VirtualPLC(self.interface)
        port = int(getattr(settings, "modbus_port", 0) or 0)
        # CLCV_MODBUS_HOST: where the PLC connects. 127.0.0.1 (default) accepts this PC only; for a real PLC set the
        # address of the network card on the PLC network (or 0.0.0.0) and allow only the PLC through the firewall.
        host = modbus_host or os.environ.get("CLCV_MODBUS_HOST", "127.0.0.1")
        self.modbus = ModbusMirror(self.interface, host=host, port=port) if port > 0 else None
        self._started = False

    def start(self) -> None:
        """Start the interface scan and the Modbus mirror. A busy Modbus port is reported, not fatal."""
        if self._started:
            return
        self.interface.start()
        if self.modbus is not None:
            try:
                self.modbus.start()
            except RuntimeError as exc:
                log.warning("Modbus mirror not started: %s", exc)
        self._started = True

    def stop(self) -> None:
        self.virtual.stop()
        if self.modbus is not None:
            self.modbus.stop()
        self.interface.stop()
        self._started = False

    def snapshot(self) -> dict[str, Any]:
        out_raw = self.interface.output_image()
        in_raw = self.interface.read_input()
        decoded_in = m.decode_input(in_raw)
        diag = self.interface.diagnostics()
        owner = diag["owner"]
        mask = decoded_in["NotReadyReasons"]
        return {
            "interface_version": f"16#{m.INTERFACE_VERSION:04X}",
            "owner": owner,
            "connection": owner or "none",
            "plc_heartbeat_ok": diag["plc_heartbeat_ok"],
            "heartbeat_ages_ms": {"plc": diag["plc_heartbeat_age_ms"], "vision": diag["vision_heartbeat_age_ms"]},
            "output": m.decode_output(out_raw),
            "input": decoded_in,
            "output_raw": out_raw,
            "input_raw": in_raw,
            "not_ready_mask": mask,
            "not_ready": [{"bit": b, "text": t} for b, t in m.NOT_READY_BITS.items() if (mask >> b) & 1],
            "offline_reason": {"code": decoded_in["OfflineReason"],
                               "text": m.OFFLINE_REASONS.get(decoded_in["OfflineReason"], "?")},
            "faults": diag["faults"],
            "fault_code": m.fault(decoded_in["FaultCode"]).to_dict() if decoded_in["FaultCode"] else None,
            "warning": diag["warning"],
            "queue_depth": diag["queue_depth"],
            "missed_triggers": diag["missed_triggers"],
            "buffer_overruns": diag["buffer_overruns"],
            "timeline": self.interface.timeline.recent(50),
            "virtual_plc": self.virtual.state(),
            "modbus": self.modbus.info() if self.modbus is not None else {"running": False, "port": 0,
                                                                         "error": "disabled (modbus_port = 0)"},
            "scan_running": self._started,
        }

    def virtual_plc(self, action: str, **kw: Any) -> dict[str, Any]:
        """Safe simulation actions (lane 10 section 2.6.5). Returns the virtual PLC state after the action."""
        v = self.virtual
        if action == "start":
            v.start(threaded=True)
        elif action == "stop":
            v.stop()
        elif action in ("heartbeat_on", "heartbeat_off"):
            v.heartbeat(action == "heartbeat_on")
        elif action == "load":
            if "number" not in kw:
                raise ServiceError("bad-request", "load needs a program number.", "Enter the program number.")
            v.load(int(kw["number"]), kw.get("signature"))
        elif action == "trigger":
            v.trigger(kw.get("part_seq"), kw.get("variant"))
        elif action == "ack":
            v.ack()
        elif action == "reset":
            v.reset()
        elif action == "fault_reset":
            v.fault_reset()
        elif action == "challenge":
            v.challenge(kw.get("part"), bool(kw.get("enable", True)))
        elif action in ("inhibit", "release_inhibit"):
            v.inhibit(action == "inhibit" and bool(kw.get("on", True)))
        elif action in ("test_mode", "offline", "buffer"):
            flag = {"test_mode": "TestMode", "offline": "SetOffline", "buffer": "BufferResultsEnable"}[action]
            v.set_flag(flag, bool(kw.get("on", True)))
        elif action == "auto_ack":
            v.set_auto_ack(bool(kw.get("on", True)))
        elif action == "command":
            v.command(int(kw.get("code", 0)), list(kw.get("params") or []))
        elif action in ("reset_counters", "abort"):
            v.pulse({"reset_counters": "ResetCounters", "abort": "AbortInspection"}[action])
        else:
            raise ServiceError("unknown-action", f"Unknown virtual PLC action '{action}'.",
                               "Use one of: " + ", ".join(ACTIONS))
        return v.state()

    def fault_table(self) -> list[dict[str, Any]]:
        return [f.to_dict() for f in m.FAULT_CODES]

    def command_table(self) -> list[dict[str, Any]]:
        return [{"code": c.code, "name": c.name, "params": c.params, "returns": c.returns, "notes": c.notes}
                for c in m.COMMAND_CODES.values()]

    def tag_export(self) -> dict[str, str]:
        return export_all()
