import pytest


@pytest.fixture(autouse=True)
def _no_family_services(monkeypatch):
    """Tests never reach a hub that may be running on this computer."""
    monkeypatch.setenv("HOARD_HUB_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("MOPPLE_FAMILY_EMBED", "0")
    monkeypatch.setenv("MOPPLE_EMBED_LOCAL", "0")
    monkeypatch.setenv("MOPPLE_SKILLS_KEEPER", "0")
    monkeypatch.setenv("MOPPLE_VECTOR_FILLER", "0")
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")


@pytest.fixture(autouse=True)
def _free_brain():
    """An app pins the vault to its data; the next test starts without a pin."""
    yield
    from mopple_hoard.brain import host
    host.bind_data_dir(None)
