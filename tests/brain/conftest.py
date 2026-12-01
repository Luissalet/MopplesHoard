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


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    """Run ``async def`` tests on a fresh event loop (no async plugin needed)."""
    import asyncio
    import inspect

    if not inspect.iscoroutinefunction(pyfuncitem.obj):
        return None
    names = pyfuncitem._fixtureinfo.argnames
    kwargs = {name: pyfuncitem.funcargs[name] for name in names}
    asyncio.run(pyfuncitem.obj(**kwargs))
    return True
