"""Paths and port for this Mopple instance."""

import os
from dataclasses import dataclass
from pathlib import Path

from . import DEFAULT_PORT

DATA_DIR_ENV = "MOPPLE_DATA_DIR"
PORT_ENV = "MOPPLE_PORT"
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[1] / "data"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    port: int


def get_settings(data_dir: Path | str | None = None, port: int | None = None) -> Settings:
    """Resolve the instance settings without touching the data directory."""
    if data_dir is None:
        data_dir = os.environ.get(DATA_DIR_ENV) or DEFAULT_DATA_DIR
    if port is None:
        port = int(os.environ.get(PORT_ENV) or DEFAULT_PORT)
    return Settings(data_dir=Path(data_dir).resolve(), port=port)
