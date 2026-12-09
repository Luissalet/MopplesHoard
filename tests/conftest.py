import pytest


@pytest.fixture(autouse=True)
def _no_family_services(monkeypatch):
    """Tests never reach a hub that may be running on this computer."""
    monkeypatch.setenv("MOPPLE_FAMILY_EMBED", "0")
    monkeypatch.setenv("MOPPLE_EMBED_LOCAL", "0")
    monkeypatch.setenv("MOPPLE_SKILLS_KEEPER", "0")
    monkeypatch.setenv("MOPPLE_VECTOR_FILLER", "0")
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
