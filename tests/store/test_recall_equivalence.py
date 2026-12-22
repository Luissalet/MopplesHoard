"""Recall over a seeded corpus gives exactly the results recorded before its reads were batched.

``recall_equivalence.json`` holds, for every case (query, filter, granularity, limit), a digest of the hits in order
(uri and cited fragment) and a digest of the whole answer (scores, snippets, reasons), taken from the row-by-row
implementation over this same corpus. A change in which hits come back, in their order or in what they say changes
a digest. Rebuild the file only for a deliberate change of ranking, with ``python -m tests.store.test_recall_equivalence``.
"""
import hashlib
import json
import random
import sys
import tempfile
from itertools import count
from pathlib import Path

import pytest

from mopple_hoard import store as store_package
from mopple_hoard.hoard_link.artifacts import ArtifactRef
from mopple_hoard.store import _embeddings, open_store

WORDS = ("tide harbour north river stone light paper engine signal garden winter market bridge window letter "
         "music model error plan memory python the de la que como").split()
APPS = ("darwin", "faustus", "mopple")
KINDS = ("note", "source", "capture")
WORLD = {"world": "w1"}
AS_OF = "2026-12-01T00:00:00+00:00"
QUERIES = ("the", "de la que", "tide", "python error", "harbour light north", "winter garden plan", "zzz unknown",
           "memory model the")
FILTERS = {"all": {}, "app": {"kinds": ["source", "capture"], "source_app": "darwin"}, "world": {"scope": WORLD}}
LIMITS = (10, 50, 100)
GRANULARITIES = ("document", "passage")
GOLDEN = Path(__file__).with_name("recall_equivalence.json")


class Embedder:
    """Each word has a fixed direction and a text points along the sum of its words, so texts sharing words are near."""

    def _vector(self, text):
        vector = [0.0] * 8
        for word in text.lower().split():
            digest = hashlib.sha256(word.encode("utf-8")).digest()
            for i in range(8):
                vector[i] += digest[i] / 255 - 0.5
        return vector if any(vector) else [1.0] + [0.0] * 7

    def embed_texts(self, texts, *, kind):
        return {"ok": True, "model": "fixture", "dim": 8, "vectors": [self._vector(t) for t in texts]}

    def embed_query(self, text):
        return {"ok": True, "model": "fixture", "dim": 8, "vector": self._vector(text)}


def _fixed_uris(monkeypatch):
    """Fragment, edge and receipt uris from a counter instead of at random, so ties break the same way every run."""
    numbers = count()

    def local_uri(kind):
        return ArtifactRef("mopple", kind, f"{next(numbers):032x}").uri

    monkeypatch.setattr(store_package, "local_uri", local_uri)
    monkeypatch.setattr(_embeddings, "local_uri", local_uri)


def build(path):
    """Items, documents with repeated passages, links (some to outside references), use marks, silencing and
    validity across scopes, apps and kinds; with repeated texts, so equal scores have to be broken."""
    rng = random.Random(7)
    store = open_store(path, embedder=Embedder())
    groups = {"all": [], "world": []}
    texts = []
    for n in range(240):
        app, kind = APPS[n % 3], KINDS[(n // 3) % 3]
        uri = f"hoard://{app}/{kind}/i{n:03d}"
        text = texts[n // 2] if n % 13 == 0 and texts else " ".join(rng.choices(WORDS, k=rng.randint(2, 14)))
        texts.append(text)
        scope = WORLD if n % 5 == 0 else None
        year = 2016 + n % 11
        valid_to = f"{year + 1}-06-01" if n % 23 == 0 else None
        store.put_item(uri, kind, " ".join(text.split()[:3]), text=text, scope=scope,
                       valid_from=f"{year}-01-01", valid_to=valid_to)
        if n % 19 == 0:
            store.silence(uri, scope=scope)
        groups["world" if scope else "all"].append(uri)
    for n in range(50):
        uri = f"hoard://{APPS[n % 3]}/document/d{n:02d}"
        scope = WORLD if n % 4 == 0 else None
        pages = [texts[(n * 7 + page) % len(texts)] if page % 3 == 0 else " ".join(rng.choices(WORDS, k=rng.randint(3, 20)))
                 for page in range(rng.randint(2, 6))]
        store.add_document(uri, " ".join(rng.choices(WORDS, k=3)), None,
                           [{"locator": f"p{page}", "text": text} for page, text in enumerate(pages, 1)],
                           scope=scope, valid_from=f"{2018 + n % 9}-03-01")
        groups["world" if scope else "all"].append(uri)
    for n in range(320):
        group = groups["world" if n % 4 == 0 else "all"]
        source = rng.choice(group)
        target = f"hoard://elsewhere/thing/x{n % 9}" if n % 11 == 0 else rng.choice(group)
        if source == target:
            continue
        store.link(source, target, rng.choice(("cites", "about", "near")), scope=WORLD if n % 4 == 0 else None,
                   valid_from="2015-01-01", valid_to="2020-01-01" if n % 10 == 0 else None)
    for n in range(60):
        uri = rng.choice(groups["all"])
        store.log_usage("agent", uri, "helpful" if n % 3 else "unhelpful")
    return store


def _steady(value, places=6):
    """The same answer on every machine: the last digits of a score depend on the processor and the SQLite build. A
    similarity is worked out in single precision, whose seventh digit already changes: with thousands of them some
    always fall on the other side of a rounding to six."""
    if isinstance(value, float):
        return round(value, places)
    if isinstance(value, dict):
        return {k: _steady(v, 2 if k == "similarity" else 6) for k, v in value.items()}
    return [_steady(v) for v in value] if isinstance(value, (list, tuple)) else value


def _digest(value):
    return hashlib.sha256(json.dumps(_steady(value), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def cases(store):
    """``{case: {"order": digest of the hits in order, "answer": digest of the whole answer}}``."""
    found = {}
    for query in QUERIES:
        for name, kw in FILTERS.items():
            for granularity in GRANULARITIES:
                for limit in LIMITS:
                    answer = store.recall_details(query, limit=limit, as_of=AS_OF, granularity=granularity, **kw)
                    order = [[hit["uri"], hit.get("chunk_uri"), hit["locator"]] for hit in answer["hits"]]
                    found[f"{granularity}|{limit}|{name}|{query}"] = {"order": _digest(order), "answer": _digest(answer),
                                                                      "hits": len(order)}
    return found


@pytest.fixture(scope="module")
def recorded():
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_recall_answers_exactly_as_recorded(tmp_path, monkeypatch, recorded):
    _fixed_uris(monkeypatch)
    found = cases(build(tmp_path))
    assert found.keys() == recorded.keys()
    assert sum(case["hits"] for case in found.values()) > 4000                  # the corpus fills the large windows
    assert {k: v["order"] for k, v in found.items()} == {k: v["order"] for k, v in recorded.items()}
    assert found == recorded


if __name__ == "__main__":
    patched = pytest.MonkeyPatch()
    _fixed_uris(patched)
    with tempfile.TemporaryDirectory() as directory:
        GOLDEN.write_text(json.dumps(cases(build(Path(directory))), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    patched.undo()
    print("wrote", GOLDEN, file=sys.stderr)