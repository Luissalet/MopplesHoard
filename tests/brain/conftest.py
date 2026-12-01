"""Every brain test runs against its own data dir and nothing plugged into the host."""
from __future__ import annotations

import pytest

from mopple_hoard.brain import db as brain_db
from mopple_hoard.brain import host


@pytest.fixture(autouse=True)
def _isolated_brain(tmp_path, monkeypatch):
    data = tmp_path / "mopple-data"
    data.mkdir()
    monkeypatch.setenv("MOPPLE_DATA_DIR", str(data))
    host.reset()
    brain_db.use_dir(None)
    try:
        from tests.brain import fake_memory
        fake_memory.reset(str(data))
    except ImportError:
        pass
    yield data
    brain_db.use_dir(None)
    host.reset()
