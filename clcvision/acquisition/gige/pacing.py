"""Packet pacing for GigE Vision streams: the inter-packet delay (GevSCPD) that keeps a camera's frame burst within what
this PC's receive path takes, chosen automatically.

Why (lane CAM2, real Cognex CIC 12 MP on an Intel I219 at 1 Gbit/s, 2026-11-25): a full-rate 12 MB burst (8755 packets
in ~100 ms) overruns the network card's receive ring when the PC is busy; the card drops packets (its
ReceivedDiscardedPackets counter equalled the missing packets exactly) and the camera has to send them again. Pacing
spreads the burst; the price is transfer time (frame on the wire = packets x (packet + delay)).

Rule (plan()):
* the link rate comes from the network card (1 Gbit/s), the frame from PayloadSize and the packet size;
* the target share of the link starts at DEFAULT_SHARE (a small margin leaves room for re-sent packets and the control
  channel); when the frame is bigger than half the socket receive buffer the target also keeps the queue within it;
* the delay in camera clock ticks (GevTimestampTickFrequency) = target packet time - packet time at line rate.
Pacer adapts the share at run time: frames that needed many re-sent packets or came incomplete step it down (more
delay, never below MIN_SHARE); a long run of clean frames steps it back up. A profile that sets GevSCPD itself wins.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

WIRE_OVERHEAD = 38          # bytes per packet on the wire besides the IP packet: Ethernet header 14, FCS 4,
                            # preamble 8, inter-frame gap 12
IP_UDP = 28
DEFAULT_SHARE = 0.95
SHARES = (0.95, 0.85, 0.75, 0.65, 0.55)
MIN_SHARE = SHARES[-1]
BAD_RECOVERED = 0.02        # a frame that needed more than 2 % of its packets again counts as a bad frame
STEP_DOWN_AFTER = 2         # bad frames in a row before more delay (an incomplete frame steps at once)
STEP_UP_AFTER = 30          # clean frames in a row before less delay


def packets_per_frame(payload_size: int, packet_size: int, extended: bool = False) -> int:
    data = max(1, int(packet_size) - IP_UDP - (20 if extended else 8))
    return -(-max(1, int(payload_size)) // data) + 2          # + leader and trailer


def plan(*, link_mbps: float | None, packet_size: int, payload_size: int, tick_hz: float | None,
         rcvbuf: int | None = None, share: float = DEFAULT_SHARE, receiver_mbps: float | None = None) -> dict[str, Any]:
    """The GevSCPD value for one stream. Returns {"ticks", "share", "target_mbps", "frame_wire_ms",
    "frame_ms_full_rate", "packets", "reason"}; ticks None when the facts are missing (nothing is written)."""
    packets = packets_per_frame(payload_size, packet_size)
    out: dict[str, Any] = {"ticks": None, "share": round(share, 3), "packets": packets, "target_mbps": None,
                           "frame_wire_ms": None, "frame_ms_full_rate": None, "reason": ""}
    if not link_mbps or link_mbps <= 0 or not tick_hz or tick_hz <= 0:
        out["reason"] = "link speed or camera clock unknown: the camera keeps its own packet delay"
        return out
    link_bps = float(link_mbps) * 1e6 / 8.0
    wire = int(packet_size) + WIRE_OVERHEAD
    t_line = wire / link_bps
    target = link_bps * max(MIN_SHARE, min(1.0, share))
    why = f"{share:.0%} of the {link_mbps / 1000:g} Gbit/s link"
    frame = packets * wire
    if rcvbuf and frame > rcvbuf * 0.5 and receiver_mbps:
        # keep the queue the receiver cannot take at once within half of the socket buffer
        rx = float(receiver_mbps) * 1e6 / 8.0
        limit = rx / max(0.05, 1.0 - (rcvbuf * 0.5) / frame)
        if limit < target:
            target = limit
            why = f"the receiver's {receiver_mbps:g} Mbit/s with a {rcvbuf // (1024 * 1024)} MiB socket buffer"
    t_packet = wire / target
    delay_s = max(0.0, t_packet - t_line)
    ticks = int(round(delay_s * float(tick_hz)))
    out.update(ticks=ticks, target_mbps=round(target * 8 / 1e6, 1), frame_wire_ms=round(packets * t_packet * 1000, 1),
               frame_ms_full_rate=round(packets * t_line * 1000, 1),
               reason=f"{ticks} ticks ({delay_s * 1e6:.1f} us) between packets: {why}")
    return out


@dataclass
class Pacer:
    """Run-time pacing state of one camera (device.GigECamera). observe() after every frame; True = re-plan."""
    share: float = DEFAULT_SHARE
    bad_run: int = 0
    good_run: int = 0
    steps: list[dict[str, Any]] = field(default_factory=list)
    last_plan: dict[str, Any] = field(default_factory=dict)
    locked: bool = False          # the profile sets GevSCPD itself

    def observe(self, *, complete: bool, packets: int, recovered: int, missing: int = 0) -> bool:
        if self.locked:
            return False
        frac = (recovered + missing) / max(1, packets)
        bad = (not complete) or frac > BAD_RECOVERED
        if bad:
            self.good_run = 0
            self.bad_run += 1
            if (not complete or self.bad_run >= STEP_DOWN_AFTER) and self.share > MIN_SHARE:
                return self._step(+1, f"{'incomplete frame' if not complete else f'{frac:.1%} of packets re-sent'}")
            return False
        self.bad_run = 0
        self.good_run += 1
        if self.good_run >= STEP_UP_AFTER and self.share < SHARES[0]:
            return self._step(-1, f"{self.good_run} clean frames")
        return False

    def _step(self, direction: int, why: str) -> bool:
        i = min(range(len(SHARES)), key=lambda k: abs(SHARES[k] - self.share))
        j = max(0, min(len(SHARES) - 1, i + direction))
        if j == i:
            return False
        old, self.share = self.share, SHARES[j]
        self.bad_run = self.good_run = 0
        self.steps.append({"from": old, "to": self.share, "why": why})
        del self.steps[:-20]
        return True

    def view(self) -> dict[str, Any]:
        return {"mode": "profile" if self.locked else "auto", "share": self.share, "steps": list(self.steps[-5:]),
                **{k: v for k, v in self.last_plan.items() if k != "share"}}
