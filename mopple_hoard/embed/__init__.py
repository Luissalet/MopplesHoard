"""Embedding service using a configured HTTP endpoint.

Set MOPPLE_EMBED_URL to the full OpenAI-compatible embeddings endpoint and
MOPPLE_EMBED_MODEL to the requested model. MOPPLE_EMBED_DIM pins the expected
dimension. MOPPLE_EMBED_API_KEY and MOPPLE_EMBED_TIMEOUT_S are optional.
MOPPLE_EMBED_QUERY_PREFIX and MOPPLE_EMBED_DOCUMENT_PREFIX support asymmetric
models. Without a configured provider, calls return a structured error.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Sequence
from functools import lru_cache
from http.client import HTTPException
from threading import Lock
from typing import Protocol
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

__all__ = ["EmbeddingService", "embed_query", "embed_status", "embed_texts", "provider"]

BATCH_SIZE = 64


class EmbeddingError(ValueError):
    """The configured backend could not supply a valid batch."""


class Backend(Protocol):
    backend: str
    model: str
    dim: int

    def embed(self, texts: list[str], *, kind: str) -> tuple[str, list[list[float]]]: ...


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HTTPBackend:
    backend = "http"

    def __init__(
        self, url: str, model: str, dim: int, api_key: str, timeout: float,
        query_prefix: str, document_prefix: str,
    ):
        self.url = url
        self.model = model
        self.dim = dim
        self.api_key = api_key
        self.timeout = timeout
        self.prefixes = {"query": query_prefix, "document": document_prefix}
        self.opener = build_opener(_NoRedirect())

    def embed(self, texts: list[str], *, kind: str) -> tuple[str, list[list[float]]]:
        payload = {"model": self.model, "input": [self.prefixes[kind] + text for text in texts]}
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(self.url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                body = json.load(response)
        except HTTPError as exc:
            with exc:
                raise EmbeddingError(f"Embedding endpoint returned HTTP {exc.code}.") from exc
        except (OSError, HTTPException) as exc:
            raise EmbeddingError("Embedding endpoint is unreachable or timed out.") from exc
        except ValueError as exc:
            raise EmbeddingError("Embedding endpoint returned invalid JSON.") from exc

        if not isinstance(body, dict) or not isinstance(body.get("data"), list):
            raise EmbeddingError("Embedding endpoint returned no data array.")
        rows = body["data"]
        indices = [row.get("index") if isinstance(row, dict) else None for row in rows]
        if (
            len(rows) != len(texts)
            or any(type(index) is not int for index in indices)
            or set(indices) != set(range(len(texts)))
        ):
            raise EmbeddingError("Embedding endpoint returned invalid or incomplete indices.")
        ordered = sorted(rows, key=lambda row: row["index"])
        return body.get("model", self.model), [row.get("embedding") for row in ordered]


def _checked_vectors(vectors, count: int, dim: int, normalize: bool) -> list[list[float]]:
    if not isinstance(vectors, list) or len(vectors) != count:
        raise EmbeddingError("Embedding backend returned the wrong number of vectors.")
    out = []
    for vector in vectors:
        if not isinstance(vector, list) or not vector or (dim and len(vector) != dim):
            raise EmbeddingError("Embedding backend returned inconsistent vector dimensions.")
        try:
            if any(type(value) not in (float, int) for value in vector):
                raise ValueError
            values = [float(value) for value in vector]
        except (ValueError, OverflowError) as exc:
            raise EmbeddingError("Embedding backend returned a non-numeric vector.") from exc
        if not all(math.isfinite(value) for value in values):
            raise EmbeddingError("Embedding backend returned a non-finite vector.")
        if normalize:
            scale = max(abs(value) for value in values)
            if scale:
                values = [value / scale for value in values]
                length = math.hypot(*values)
                values = [value / length for value in values]
        out.append(values)
        dim = len(values)
    return out


class EmbeddingService:
    def __init__(
        self, backend: Backend | None, *, reason: str = "", model: str = "", dim: int = 0,
    ):
        self._backend = backend
        self._reason = reason
        self._space = (backend.model, backend.dim) if backend else (model, dim)
        self._ready = False
        self._lock = Lock()

    def _error(self, kind: str, error: str) -> dict:
        with self._lock:
            model, dim = self._space
        return {"ok": False, "kind": kind, "error": error, "model": model, "dim": dim}

    def embed_status(self) -> dict:
        if self._backend is None:
            return {
                **self._error("not_available", self._reason),
                "backend": "none", "state": "unconfigured", "ready": False,
            }
        with self._lock:
            model, dim = self._space
            ready = self._ready
        return {
            "ok": True, "backend": self._backend.backend, "model": model, "dim": dim,
            "state": "ready" if ready else "configured", "ready": ready,
        }

    def embed_texts(
        self, texts: Sequence[str], *, kind: str = "document", normalize: bool = True,
    ) -> dict:
        if self._backend is None:
            return self._error("not_available", self._reason)
        if isinstance(texts, (str, bytes)) or not isinstance(texts, Sequence) or any(
            not isinstance(text, str) for text in texts
        ):
            return self._error("client_error", "texts must be a sequence of strings.")
        if kind not in ("document", "query"):
            return self._error("client_error", "kind must be document or query.")
        if not texts:
            status = self.embed_status()
            return {
                "ok": True, "model": status["model"], "dim": status["dim"],
                "vectors": [], "normalized": normalize,
            }

        items = list(texts)
        model = ""
        dim = self._backend.dim
        vectors = []
        try:
            for start in range(0, len(items), BATCH_SIZE):
                batch = items[start:start + BATCH_SIZE]
                batch_model, batch_vectors = self._backend.embed(batch, kind=kind)
                if not isinstance(batch_model, str) or not batch_model.strip():
                    raise EmbeddingError("Embedding backend returned an invalid model name.")
                if model and model != batch_model:
                    raise EmbeddingError("Embedding model changed during the call. Retry the request.")
                checked = _checked_vectors(batch_vectors, len(batch), dim, normalize)
                model, dim = batch_model, len(checked[0])
                vectors.extend(checked)
        except EmbeddingError as exc:
            return self._error("tool_error", str(exc))

        with self._lock:
            self._space = (model, dim)
            self._ready = True
        return {"ok": True, "model": model, "dim": dim, "vectors": vectors, "normalized": normalize}

    def embed_query(self, text: str, *, normalize: bool = True) -> dict:
        result = self.embed_texts([text], kind="query", normalize=normalize)
        if result["ok"]:
            result["vector"] = result.pop("vectors")[0]
        return result


@lru_cache(maxsize=8)
def _configured_provider(
    url: str, model: str, dim: str, api_key: str, timeout: str,
    query_prefix: str, document_prefix: str,
) -> EmbeddingService:
    if not url or not model:
        return EmbeddingService(
            None, model=model,
            reason="Embeddings require MOPPLE_EMBED_URL and MOPPLE_EMBED_MODEL.",
        )
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or any(char.isspace() for char in url)
        ):
            raise ValueError
        parts.port
    except ValueError:
        return EmbeddingService(None, model=model, reason="MOPPLE_EMBED_URL must be an HTTP(S) URL.")
    try:
        dimension = int(dim or "0")
        timeout_s = float(timeout or "30")
        if dimension < 0 or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError
    except ValueError:
        return EmbeddingService(
            None, model=model,
            reason="Set MOPPLE_EMBED_DIM to a nonnegative integer and MOPPLE_EMBED_TIMEOUT_S to positive seconds.",
        )
    return EmbeddingService(HTTPBackend(
        url, model, dimension, api_key, timeout_s, query_prefix, document_prefix,
    ))


def provider() -> EmbeddingService:
    """Return the shared service for the current process configuration."""
    return _configured_provider(
        os.getenv("MOPPLE_EMBED_URL", "").strip(),
        os.getenv("MOPPLE_EMBED_MODEL", "").strip(),
        os.getenv("MOPPLE_EMBED_DIM", "").strip(),
        os.getenv("MOPPLE_EMBED_API_KEY", "").strip(),
        os.getenv("MOPPLE_EMBED_TIMEOUT_S", "").strip(),
        os.getenv("MOPPLE_EMBED_QUERY_PREFIX", ""),
        os.getenv("MOPPLE_EMBED_DOCUMENT_PREFIX", ""),
    )


def embed_texts(texts: Sequence[str], *, kind: str = "document", normalize: bool = True) -> dict:
    return provider().embed_texts(texts, kind=kind, normalize=normalize)


def embed_query(text: str, *, normalize: bool = True) -> dict:
    return provider().embed_query(text, normalize=normalize)


def embed_status() -> dict:
    return provider().embed_status()
