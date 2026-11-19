"""Runtime settings. Everything is overridable by environment variables (CLCV_*)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Per-user default (on this PC: C:\Users\W4-E9\code\clc-vision-data); override with CLCV_DATA.
DEFAULT_DATA_DIR = str(Path.home() / "code" / "clc-vision-data")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8780
    station_id: str = "station-1"
    legacy_base_url: str = "http://127.0.0.1:8765"
    modbus_port: int = 1502

    @staticmethod
    def load() -> "Settings":
        env = os.environ
        return Settings(
            data_dir=Path(env.get("CLCV_DATA", DEFAULT_DATA_DIR)),
            host=env.get("CLCV_HOST", "127.0.0.1"),
            port=int(env.get("CLCV_PORT", "8780")),
            station_id=env.get("CLCV_STATION", "station-1"),
            legacy_base_url=env.get("CLCV_LEGACY", "http://127.0.0.1:8765"),
            modbus_port=int(env.get("CLCV_MODBUS_PORT", "1502")),
        )

    def path(self, *parts: str) -> Path:
        """Path inside the data directory; parent folders are created."""
        p = self.data_dir.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
