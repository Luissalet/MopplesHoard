import sys
import types

import pytest

from mopple_hoard import embed


class Engine:
    def __init__(self, model_name, cache_dir, threads):
        self.threads = threads
        self.model_name, self.cache_dir = model_name, cache_dir

    def embed(self, texts):
        return [[float(len(text)), 1.0, 0.0] for text in texts]


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=Engine))
    monkeypatch.setattr(embed, "find_spec", lambda name: object())
    monkeypatch.setenv("MOPPLE_EMBED_LOCAL", "1")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    monkeypatch.delenv("MOPPLE_EMBED_THREADS", raising=False)
    monkeypatch.setenv("MOPPLE_DATA_DIR", str(tmp_path))
    embed._local_provider.cache_clear()
    yield embed.provider()
    embed._local_provider.cache_clear()


def test_local_model_serves_documents_and_keeps_its_files_in_the_data_folder(local, tmp_path):
    assert local.embed_status()["backend"] == "local" and not local.embed_status()["ready"]
    result = local.embed_texts(["abc", "de"])
    assert result["ok"] and result["dim"] == 3 and result["model"] == embed.LOCAL_MODEL and len(result["vectors"]) == 2
    assert local._backend._engine.cache_dir == str(tmp_path / "models")
    assert local._backend._engine.threads == 4
    assert local.embed_status()["ready"]
    assert local.embed_query("abc")["ok"]


def test_a_query_never_waits_for_the_model_to_load(local, monkeypatch):
    started = []
    monkeypatch.setattr(local._backend, "warm", lambda: started.append(True))
    result = local.embed_query("abc")
    assert not result["ok"] and result["kind"] == "tool_error" and "still loading" in result["error"] and started


def test_a_model_that_cannot_load_is_reported(local, monkeypatch):
    def broken(model_name, cache_dir):
        raise OSError("no network")
    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=broken))
    result = local.embed_texts(["abc"])
    assert not result["ok"] and "could not be loaded" in result["error"]


def test_switch_and_endpoint_take_precedence(local, monkeypatch):
    monkeypatch.setenv("MOPPLE_EMBED_LOCAL", "0")
    assert embed.provider().embed_status()["backend"] == "none"
    monkeypatch.setenv("MOPPLE_EMBED_LOCAL", "1")
    monkeypatch.setenv("MOPPLE_EMBED_URL", "http://127.0.0.1:9/v1/embeddings")
    monkeypatch.setenv("MOPPLE_EMBED_MODEL", "remote")
    assert embed.provider().embed_status()["backend"] == "http"


@pytest.mark.parametrize("setting,expected", [("2", 2), ("0", None), ("bad", 4), ("-1", 4)])
def test_local_model_thread_setting(local, monkeypatch, setting, expected):
    monkeypatch.setenv("MOPPLE_EMBED_THREADS", setting)
    assert local.embed_texts(["abc"])["ok"]
    assert local._backend._engine.threads == expected


def test_an_instance_can_name_its_own_model_in_its_data_folder(local, tmp_path, monkeypatch):
    (tmp_path / "embed-model").write_text("measured/bilingual-model\n# chosen by measuring\n", encoding="utf-8")
    embed._local_provider.cache_clear()
    assert embed.provider().embed_texts(["abc"])["model"] == "measured/bilingual-model"
    monkeypatch.setenv("MOPPLE_EMBED_LOCAL_MODEL", "named/in-the-environment")
    assert embed.provider().embed_texts(["abc"])["model"] == "named/in-the-environment"
