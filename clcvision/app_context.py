"""Assemble the real services into an AppContext (integration point owned by Jarvis).

Construction order matters: store -> audit -> library -> drivers/fleet -> programs -> station <-> challenges -> PLC.
Station and challenge service reference each other, so the challenge service is attached after construction.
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
    """AppContext plus the background parts that need an orderly start/stop."""
    ctx: AppContext
    closers: list[Any] = field(default_factory=list)

    def start(self) -> None:
        for part in (self.ctx.plc,):
            start = getattr(part, "start", None)
            if callable(start):
                start()

    def stop(self) -> None:
        for part in [self.ctx.plc, *self.closers]:
            stop = getattr(part, "stop", None) or getattr(part, "close", None)
            if callable(stop):
                try:
                    stop()
                except Exception:  # noqa: BLE001 - shutdown must continue
                    log.exception("error while stopping %r", part)
        try:
            self.ctx.fleet.close_all()
        except Exception:  # noqa: BLE001
            log.exception("error while closing cameras")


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

    store = Store(settings.data_dir / "clcvision.db")
    audit = AuditServiceImpl(store)
    library = ImageLibraryImpl(settings.data_dir / "library", audit=audit)
    registry = DriverRegistry(settings)
    fleet = FleetServiceImpl(settings, registry=registry, audit=audit)
    programs = ProgramServiceImpl(store, audit, library=library, engine=engine)
    station = StationServiceImpl(settings, fleet, programs, store, audit, engine, library)
    challenges = ChallengeServiceImpl(settings, store, audit, station, programs, fleet, library=library)
    if hasattr(station, "challenges"):
        station.challenges = challenges
    plc = PlcServiceImpl(settings, station, programs)
    ctx = AppContext(fleet=fleet, programs=programs, station=station, challenges=challenges, plc=plc,
                     audit=audit, library=library, settings=settings, engine=engine)
    return Runtime(ctx=ctx, closers=[store])
