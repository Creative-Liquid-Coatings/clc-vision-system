"""Assemble the real services into an AppContext (integration point owned by Jarvis).

Construction order: store -> audit -> library -> drivers/fleet -> programs -> station <-> challenges -> PLC.
The challenge service registers itself with the station; the PLC service starts its own threads (handshake
engine, virtual PLC, Modbus mirror) in start() and stops them in stop().
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .runtime.services import AppContext

log = logging.getLogger("clcvision")


@dataclass
class Runtime:
    """AppContext plus the parts that need an orderly start/stop."""
    ctx: AppContext
    store: Any = None
    housekeeper: Any = None
    started: bool = False
    extra_closers: list[Any] = field(default_factory=list)

    def start(self) -> None:
        if self.started:
            return
        start = getattr(self.ctx.plc, "start", None)
        if callable(start):
            start()
        if self.housekeeper is not None:
            self.housekeeper.start()            # evidence retention + free-space target, hourly
        self.started = True

    def stop(self) -> None:
        steps = [("housekeeping", getattr(self.housekeeper, "close", None)),
                 ("plc", getattr(self.ctx.plc, "stop", None)),
                 ("station", getattr(self.ctx.station, "close", None)),
                 ("cameras", getattr(self.ctx.fleet, "close_all", None))]
        steps += [(repr(c), getattr(c, "close", None)) for c in self.extra_closers]
        steps.append(("store", getattr(self.store, "close", None)))
        for name, fn in steps:
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001 - shutdown must continue
                    log.exception("error while stopping %s", name)
        self.started = False


def build_runtime(settings: Settings | None = None) -> Runtime:
    settings = settings or Settings.load()
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    from . import engine
    from .acquisition.registry import DriverRegistry
    from .fleet.service import FleetServiceImpl
    from .library import ImageLibraryImpl
    from .plc.service import PlcServiceImpl
    from .runtime.audit import AuditServiceImpl
    from .runtime.challenge import ChallengeServiceImpl
    from .runtime.programs import ProgramServiceImpl
    from .runtime.station import StationServiceImpl
    from .store.db import Store

    store = Store.for_settings(settings)
    audit = AuditServiceImpl(store)
    library = ImageLibraryImpl(settings.data_dir / "library", audit=audit)
    fleet = FleetServiceImpl(settings, registry=DriverRegistry(settings), audit=audit)
    programs = ProgramServiceImpl(store, audit, library, engine)
    station = StationServiceImpl(settings, fleet, programs, store, audit, engine, library)
    challenges = ChallengeServiceImpl(settings, store, audit, station, programs, fleet, library)
    plc = PlcServiceImpl(settings, station, programs, challenges=challenges)
    ctx = AppContext(fleet=fleet, programs=programs, station=station, challenges=challenges, plc=plc,
                     audit=audit, library=library, settings=settings, engine=engine)
    from .runtime.housekeeping import Housekeeper
    housekeeper = Housekeeper(settings.data_dir, store.result_classes, audit=audit)
    return Runtime(ctx=ctx, store=store, housekeeper=housekeeper)
