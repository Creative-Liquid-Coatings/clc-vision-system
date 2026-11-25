"""Built-in GigE Vision driver: loopback throughput and grab latency (reported, with loose bounds).

The emulator runs in this process, so the numbers are a floor: its Python sender shares the GIL with the receiver.
The lane report has the separate-process benchmark (research/.../lane-gige/bench_gige.py).
"""
import statistics
import time

import numpy as np

from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.gige.driver import GigEVisionDriver
from clcvision.acquisition.gige.emulator import GigEEmulator
from clcvision.model.camera import CameraProfile


def _measure(emu, grabs, packet_size, features):
    drv = GigEVisionDriver(interfaces=["127.0.0.1"], gvcp_port=emu.gvcp_port, discovery_timeout_s=0.3,
                           packet_size=packet_size)
    drv.discover()
    handle = drv.open(emu.serial)
    try:
        assert handle.apply_profile(CameraProfile(role="p", imaging_class="p", features=features)).ok
        handle.grab(5000)                                     # acquisition start
        latency, transfer = [], []
        start = time.perf_counter()
        for _ in range(grabs):
            t = time.perf_counter()
            frame = handle.grab(5000)
            latency.append((time.perf_counter() - t) * 1000)
            assert frame.status == FrameStatus.NON_PRODUCTION, frame.meta
            assert np.array_equal(frame.image, emu.expected_values(frame.frame_id)) or frame.image.ndim == 3
            transfer.append(frame.meta["transfer_ms"])
        wall = time.perf_counter() - start
        payload = emu.payload_size()
        return {"latency_ms": statistics.median(latency), "transfer_MBps": payload / 1e6 / (statistics.median(transfer)
                                                                                            / 1000 or 1e-3),
                "sustained_MBps": payload * grabs / 1e6 / wall, "loss": handle.stream_stats()["loss_percent"]}
    finally:
        handle.close()


def test_loopback_throughput_and_latency(record_property):
    with GigEEmulator(width=1920, height=1080, exposure_delay=False) as emu:
        std = _measure(emu, 8, 1440, {"ExposureTime": 100.0})
    with GigEEmulator(width=1920, height=1080, exposure_delay=False, link_mtu=9000) as emu:
        jumbo = _measure(emu, 8, 8192, {"ExposureTime": 100.0})
    for name, r in (("1440", std), ("8192", jumbo)):
        for key, value in r.items():
            record_property(f"gige_{name}_{key}", round(value, 2))
        print(f"GigE loopback 1920x1080 Mono8 packet {name}: median grab {r['latency_ms']:.1f} ms, "
              f"transfer {r['transfer_MBps']:.0f} MB/s, sustained {r['sustained_MBps']:.0f} MB/s")
    assert std["loss"] == 0.0 and jumbo["loss"] == 0.0
    assert std["latency_ms"] < 1500 and jumbo["latency_ms"] < 1500
    assert std["transfer_MBps"] > 5 and jumbo["transfer_MBps"] > std["transfer_MBps"] * 0.8
