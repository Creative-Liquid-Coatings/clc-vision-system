"""PlcService implementation: the web/diagnostics face of the PLC interface (lane 10 sections 2.6 and 4.1).

Owns the InterfaceEngine scan thread, the virtual PLC and the Modbus mirror. snapshot() is what the diagnostics
page shows: both assemblies decoded, heartbeat ages, owner/connection, not-ready reasons in words, the fault
queue with corrective actions, and the last 50 timeline events. virtual_plc() drives the PLC test panel
(Test mode only); nothing here can force an output or bypass the station's gating.
"""
from __future__ import annotations

import logging
import threading
import time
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
        self._station = station
        self.interface = interface or InterfaceEngine(station, programs, challenges)
        self.virtual = VirtualPLC(self.interface)
        port = int(getattr(settings, "modbus_port", 0) or 0)
        # CLCV_MODBUS_HOST: where the PLC connects. 127.0.0.1 (default) accepts this PC only; for a real PLC set the
        # address of the network card on the PLC network (or 0.0.0.0) and allow only the PLC through the firewall.
        host = modbus_host or os.environ.get("CLCV_MODBUS_HOST", "127.0.0.1")
        self.modbus = ModbusMirror(self.interface, host=host, port=port) if port > 0 else None
        self._started = False
        add = getattr(station, "add_listener", None)
        if callable(add):
            add(self._on_station_event)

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

    # ------------------------------------------------------------------ PLC test panel (Test mode only)
    def _panel_running(self) -> bool:
        r = getattr(self.virtual, "running", False)
        return bool(r() if callable(r) else r)

    def _station_mode(self) -> str:
        mode = getattr(self._station, "mode", None)
        if isinstance(mode, str):
            return mode
        try:
            return str((self._station.status() or {}).get("mode", ""))
        except Exception:  # noqa: BLE001
            return ""

    def _on_station_event(self, event: str, payload: dict[str, Any]) -> None:
        """Production mode: the PLC test panel stops by itself, so it can never drive production or keep the line
        PLC out (one owner at a time). Called on the trigger thread: the stop runs on its own short thread."""
        if event != "status" or str((payload or {}).get("mode", "")) != "production" or not self._panel_running():
            return
        threading.Thread(target=self._stop_panel_for_production, name="clcv-panel-stop", daemon=True).start()

    def _stop_panel_for_production(self) -> None:
        try:
            if self._panel_running():
                self.virtual.stop()
                self.interface.timeline.add("ENG", "owner", None, "PLC test panel stopped: station in Production mode")
                log.info("PLC test panel stopped: the station switched to Production mode")
        except Exception:  # noqa: BLE001 - never break the station's status events
            log.exception("could not stop the PLC test panel")

    def virtual_plc(self, action: str, **kw: Any) -> dict[str, Any]:
        """PLC test panel actions (lane 10 section 2.6.5), Test mode only. Returns the panel state after the action."""
        if action != "stop" and self._station_mode() == "production":
            raise ServiceError("test-panel-production", "The PLC test panel works in Test mode only.",
                               "Switch the station to Test mode on the Run page, or let the line PLC drive the station.")
        v = self.virtual
        message = ""
        if action == "start":
            v.start(threaded=True)
            message = "PLC test panel running: it owns the PLC outputs and sends the PLC heartbeat."
        elif action == "stop":
            v.stop()
            message = "PLC test panel stopped: the PLC outputs are released."
        elif action in ("heartbeat_on", "heartbeat_off"):
            v.heartbeat(action == "heartbeat_on")
            message = "PLC heartbeat on." if action == "heartbeat_on" else \
                "PLC heartbeat off: the station goes NOT READY (PLC heartbeat lost)."
        elif action == "load":
            if "number" not in kw:
                raise ServiceError("bad-request", "Enter the program number to load.", "Type it in the Program box.")
            v.load(int(kw["number"]), kw.get("signature"))
            message = self._wait_outcome("load", self._load_wait_s(),
                                         f"Load of No.{int(kw['number']):03d} requested; the answer is in the "
                                         "handshake trace.")
        elif action == "trigger":
            message, ok = self._panel_trigger(kw.get("part_seq"), kw.get("variant"))
            out_ok = ok
        elif action == "ack":
            v.ack()
            message = "Result acknowledged."
        elif action == "reset":
            v.reset()
            message = "Power-up reset: every pending request is cleared."
        elif action == "fault_reset":
            v.fault_reset()
            message = "Fault reset sent."
        elif action == "challenge":
            v.challenge(kw.get("part"), bool(kw.get("enable", True)))
            message = (f"Challenge requested for {str(kw.get('part')).strip()}." if kw.get("enable", True)
                       else "Challenge mode off.")
        elif action in ("inhibit", "release_inhibit"):
            on = action == "inhibit" and bool(kw.get("on", True))
            v.inhibit(on)
            message = "Triggers inhibited (TriggerEnable off)." if on else "Triggers enabled."
        elif action in ("test_mode", "offline", "buffer"):
            flag = {"test_mode": "TestMode", "offline": "SetOffline", "buffer": "BufferResultsEnable"}[action]
            on = bool(kw.get("on", True))
            v.set_flag(flag, on)
            message = {"TestMode": "PLC test mode", "SetOffline": "Set offline",
                       "BufferResultsEnable": "Buffered results"}[flag] + (" on." if on else " off.")
        elif action == "auto_ack":
            v.set_auto_ack(bool(kw.get("on", True)))
        elif action == "command":
            v.command(int(kw.get("code", 0)), list(kw.get("params") or []))
        elif action in ("reset_counters", "abort"):
            v.pulse({"reset_counters": "ResetCounters", "abort": "AbortInspection"}[action])
        else:
            raise ServiceError("unknown-action", f"Unknown PLC test panel action '{action}'.",
                               "Use one of: " + ", ".join(ACTIONS))
        out = dict(v.state())
        if message:
            out["message"] = message
        if action == "trigger":
            out["ok"] = out_ok                 # the panel shows a refusal as a warning, not a green "done"
        elif action == "load":
            out["ok"] = bool(getattr(v, "outcome", lambda w: {"ok": True})("load").get("ok", True))
        return out

    # ------------------------------------------------------------------ PLC test panel: Trigger (QA4-B m7)
    TRIGGER_RESULT_WAIT_S = 20.0

    def _blockers(self) -> list[int]:
        """Not-ready bits of the PLC input now (acquisition in progress is normal, not a blocker)."""
        mask = int(m.decode_input(self.interface.read_input())["NotReadyReasons"])
        return [b for b in m.NOT_READY_BITS if (mask >> b) & 1 and b != m.NR_ACQUIRING]

    def _why_not_ready(self, bits: list[int]) -> str:
        """The PLC not-ready bits in words, with the station's own reasons (text and action) behind them."""
        words = [m.NOT_READY_BITS[b] for b in bits]
        try:
            reasons = list((self._station.status() or {}).get("not_ready_reasons") or [])
        except Exception:  # noqa: BLE001 - the bits alone still say why
            reasons = []
        said = "; ".join(str(r.get("text") or "").rstrip(". ") + (f" ({str(r.get('action')).rstrip('. ')})"
                                                                     if r.get("action") else "")
                         for r in reasons[:3] if isinstance(r, dict) and r.get("text"))
        out = "the station is not ready for the PLC: " + (", ".join(words) if words else "not ready")
        if m.NR_TRIGGER_ENABLE in bits:
            out += " - press Enable (Line) to release TriggerEnable"
        if m.NR_HEARTBEAT in bits:
            out += " - turn the PLC heartbeat on"
        return out + (f". {said}" if said else "")

    def _panel_trigger(self, part_seq: Any, variant: Any) -> tuple[str, bool]:
        """Trigger from the PLC test panel. The station is in Test mode here, so a part the station refuses only
        because Production needs challenge parts (a camera not verified yet) is sent as a TEST part: PLC test mode is
        switched on and the message says so. Any other refusal is said in plain words with the station's reasons.
        An accepted trigger waits for the result (bounded) and says the verdict."""
        v = self.virtual
        note = ""
        before = self._blockers()
        outputs = (v.state().get("outputs") or {}) if hasattr(v, "state") else {}
        if (before and set(before) <= {m.NR_CHALLENGE} and self._station_mode() == "test"
                and not outputs.get("TestMode")):
            v.set_flag("TestMode", True)
            note = ("The station is in Test mode, so the part was sent as a TEST part: PLC test mode is now on "
                    "(challenge parts are needed for Production only). ")
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and m.NR_CHALLENGE in self._blockers():
                time.sleep(0.02)
            before = self._blockers()
        results_before = len((v.state() or {}).get("results") or [])
        seq = v.trigger(part_seq, variant)
        fallback = f"Part {seq} triggered; the result is in the handshake trace."
        got = self._wait_outcome("trigger", 1.0, fallback)
        outcome = v.outcome("trigger") if callable(getattr(v, "outcome", None)) else {"done": False, "ok": True}
        if outcome.get("done") and not outcome.get("ok"):
            if before and "is it ready" in got:
                got = f"Part {seq} was not inspected: {self._why_not_ready(before)}."
            return note + got, False
        if not outcome.get("done"):
            return note + got, True
        verdict = self._wait_result(seq, results_before)
        return note + (verdict or got), True

    def _wait_result(self, seq: int, results_before: int) -> str | None:
        """The panel's result for part seq in words, once the station has presented it (bounded wait)."""
        if getattr(self.virtual, "_thread", None) is None:
            return None
        deadline = time.monotonic() + self.TRIGGER_RESULT_WAIT_S
        while time.monotonic() < deadline:
            st = self.virtual.state() or {}
            for rec in st.get("results") or []:
                if rec.get("part_seq") == seq and len(st.get("results") or []) > results_before:
                    from ..model.status import TotalStatus
                    try:
                        total = TotalStatus(int(rec.get("total_code") or 0)).name.replace("_", " ")
                    except ValueError:
                        total = f"code {rec.get('total_code')}"
                    kind = "TEST result" if rec.get("is_test") else "result"
                    tail = "" if st.get("auto_ack") else " Press Ack result to let the next part through."
                    return (f"Part {seq} triggered and inspected: {total} ({kind}, "
                            f"inspection #{rec.get('inspection_id')}, {rec.get('cycle_ms')} ms) - the PLC reads {rec.get('verdict')}; the picture is in "
                            f"Image history.{tail}")
            time.sleep(0.05)
        return (f"Part {seq} triggered: the station took the picture, but no result within "
                f"{self.TRIGGER_RESULT_WAIT_S:g} s - see the handshake trace and the Run screen.")

    def _load_wait_s(self) -> float:
        return float(getattr(self.virtual, "_load_timeout", 1.0) or 1.0) + 0.5

    def _wait_outcome(self, what: str, wait_s: float, fallback: str) -> str:
        """The Load / Trigger outcome in words (QA3-B #17: failures showed only in the trace). Waits while the panel's
        own scan thread finishes the handshake (bounded); without that thread the fallback text is returned."""
        fn = getattr(self.virtual, "outcome", None)
        if not callable(fn):
            return fallback
        threaded = getattr(self.virtual, "_thread", None) is not None
        deadline = time.monotonic() + (max(0.0, wait_s) if threaded else 0.0)
        while True:
            got = fn(what)
            if got.get("done"):
                return str(got.get("text") or fallback)
            if time.monotonic() >= deadline:
                return fallback
            time.sleep(0.02)

    def fault_table(self) -> list[dict[str, Any]]:
        return [f.to_dict() for f in m.FAULT_CODES]

    def command_table(self) -> list[dict[str, Any]]:
        return [{"code": c.code, "name": c.name, "params": c.params, "returns": c.returns, "notes": c.notes}
                for c in m.COMMAND_CODES.values()]

    def tag_export(self) -> dict[str, str]:
        return export_all()
