import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from mopple_hoard import embed


class FakeBackend:
    backend = "fake"
    model = "test-model"
    dim = 2

    def __init__(self):
        self.calls = []

    def embed(self, texts, *, kind):
        self.calls.append((texts, kind))
        return self.model, [[3, 4] for _ in texts]


def test_batching_and_query_shape():
    backend = FakeBackend()
    service = embed.EmbeddingService(backend)
    assert service.embed_status() == {
        "ok": True, "backend": "fake", "state": "configured", "ready": False,
        "model": "test-model", "dim": 2,
    }
    texts = [f"fragment {i}" for i in range(129)]
    assert service.embed_texts(texts) == {
        "ok": True, "model": "test-model", "dim": 2, "vectors": [[0.6, 0.8]] * 129,
        "normalized": True,
    }
    assert backend.calls == [(texts[:64], "document"), (texts[64:128], "document"), (texts[128:], "document")]
    assert service.embed_query("consulta", normalize=False) == {
        "ok": True, "model": "test-model", "dim": 2, "vector": [3.0, 4.0], "normalized": False,
    }
    assert backend.calls[-1] == (["consulta"], "query")
    assert service.embed_status()["ready"]
    assert service.embed_texts([])["dim"] == 2
    assert len(backend.calls) == 4


def test_unconfigured_embedder_reports_error(monkeypatch):
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    monkeypatch.delenv("MOPPLE_EMBED_MODEL", raising=False)
    for result in (embed.embed_status(), embed.embed_texts(["a"]), embed.embed_texts([]), embed.embed_query("a")):
        assert result["ok"] is False
        assert result["kind"] == "not_available"
        assert result["model"] == "" and result["dim"] == 0
        assert "MOPPLE_EMBED_MODEL" in result["error"]
        assert "vectors" not in result and "vector" not in result


def test_invalid_endpoint_is_rejected(monkeypatch):
    monkeypatch.setenv("MOPPLE_EMBED_URL", "http://invalid host/v1/embeddings")
    monkeypatch.setenv("MOPPLE_EMBED_MODEL", "test-model")
    status = embed.embed_status()
    assert status["kind"] == "not_available"
    assert status["model"] == "test-model" and status["dim"] == 0
    assert "HTTP(S) URL" in status["error"]


@pytest.mark.parametrize("kind,texts", [("passage", ["a"]), ("query", "a"), ("query", [123])])
def test_bad_input_never_calls_backend(kind, texts):
    backend = FakeBackend()
    assert embed.EmbeddingService(backend).embed_texts(texts, kind=kind)["kind"] == "client_error"
    assert backend.calls == []


@pytest.mark.parametrize(
    "model,vector",
    [("changed-model", [1, 2]), ("test-model", [1]), ("test-model", [1, float("inf")])],
)
def test_invalid_second_batch_does_not_return_partial_vectors(monkeypatch, model, vector):
    backend = FakeBackend()
    original = backend.embed

    def embed_batch(texts, *, kind):
        returned = original(texts, kind=kind)
        return returned if len(backend.calls) == 1 else (model, [vector])

    monkeypatch.setattr(backend, "embed", embed_batch)
    service = embed.EmbeddingService(backend)
    result = service.embed_texts(["test"] * 65)
    assert result["kind"] == "tool_error"
    assert result["model"] == "test-model" and result["dim"] == 2
    assert "vectors" not in result
    assert service.embed_status()["ready"] is False


@pytest.fixture
def http_backend():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), payload))
            if self.path == "/bad-status":
                self.send_error(503)
                return
            data = [
                {"index": i, "embedding": [int(text.split()[-1]), 1]}
                for i, text in reversed(list(enumerate(payload["input"])))
            ]
            if self.path == "/bad-index":
                data[0]["index"] = -1
            body = json.dumps({"model": "actual-v1", "data": data}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def test_configured_provider_over_live_http(monkeypatch, http_backend):
    url, requests = http_backend
    monkeypatch.setenv("MOPPLE_EMBED_URL", f"{url}/v1/embeddings")
    monkeypatch.setenv("MOPPLE_EMBED_MODEL", "alias")
    monkeypatch.delenv("MOPPLE_EMBED_DIM", raising=False)
    monkeypatch.setenv("MOPPLE_EMBED_API_KEY", "fixture-token")
    monkeypatch.setenv("MOPPLE_EMBED_QUERY_PREFIX", "query ")
    monkeypatch.setenv("MOPPLE_EMBED_DOCUMENT_PREFIX", "passage ")
    assert embed.embed_status()["dim"] == 0
    result = embed.embed_texts([str(i) for i in range(65)], normalize=False)
    assert result["vectors"] == [[i, 1] for i in range(65)]
    assert result["model"] == "actual-v1" and result["dim"] == 2
    assert requests == [
        ("/v1/embeddings", "Bearer fixture-token", {"model": "alias", "input": [f"passage {i}" for i in range(64)]}),
        ("/v1/embeddings", "Bearer fixture-token", {"model": "alias", "input": ["passage 64"]}),
    ]
    assert embed.embed_query("42", normalize=False)["vector"] == [42, 1]
    assert requests[-1][2]["input"] == ["query 42"]
    assert embed.embed_status() == {
        "ok": True, "backend": "http", "model": "actual-v1", "dim": 2, "state": "ready", "ready": True,
    }


@pytest.mark.parametrize("path,message", [("bad-status", "HTTP 503"), ("bad-index", "indices")])
def test_http_backend_errors(monkeypatch, http_backend, path, message):
    url, _ = http_backend
    monkeypatch.setenv("MOPPLE_EMBED_URL", f"{url}/{path}")
    monkeypatch.setenv("MOPPLE_EMBED_MODEL", "alias")
    monkeypatch.delenv("MOPPLE_EMBED_QUERY_PREFIX", raising=False)
    result = embed.embed_query("42")
    assert result["kind"] == "tool_error"
    assert message in result["error"]
    assert "vector" not in result


def test_query_cache_is_bounded_and_keeps_normalization_and_results_separate(monkeypatch):
    monkeypatch.setattr(embed, "_QUERY_CACHE_SIZE", 2)
    backend = FakeBackend()
    service = embed.EmbeddingService(backend)
    result = service.embed_query("a")
    result["vector"][0] = 100.0
    assert service.embed_query("a")["vector"] == [0.6, 0.8]
    assert service.embed_query("a", normalize=False)["vector"] == [3.0, 4.0]
    service.embed_query("a")
    service.embed_query("b")
    service.embed_query("a")
    assert backend.calls == [(["a"], "query"), (["a"], "query"), (["b"], "query")]
    assert service.embed_query("a", normalize=False)["vector"] == [3.0, 4.0]
    assert len(backend.calls) == 4


def test_query_cache_retries_failures_and_drops_an_obsolete_embedding_space(monkeypatch):
    backend = FakeBackend()
    service = embed.EmbeddingService(backend)
    with monkeypatch.context() as patch:
        def unavailable(texts, *, kind):
            raise embed.EmbeddingError("Temporary failure")

        patch.setattr(backend, "embed", unavailable)
        assert service.embed_query("a")["kind"] == "tool_error"
    assert service.embed_query("a")["model"] == "test-model"
    backend.model = "updated-model"
    assert service.embed_texts(["b"])["model"] == "updated-model"
    assert service.embed_query("a")["model"] == "updated-model"
    assert backend.calls == [(["a"], "query"), (["b"], "document"), (["a"], "query")]
