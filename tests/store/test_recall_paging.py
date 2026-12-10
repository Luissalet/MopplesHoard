"""Paged recall: ``match`` (any | all | text), ``order`` (relevance | recent), ``offset``, ``total`` and ``has_more``.

The seeded corpus of the equivalence test (items, documents with repeated passages, links, use marks, silencing,
validity, scopes) is searched with every combination; the depth of the ranked head is also shrunk so that the
pages run into the tail ordered by the text index. A brute-force reading of the database is the oracle of what
``all`` and ``text`` must find.
"""
import re
import sqlite3
import unicodedata
from collections import Counter

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.store import _paged, _passages, open_store
from mopple_hoard.store._recall import _filters
from mopple_hoard.store._records import instant, scope_values
from mopple_hoard.store.routes import router
from test_recall_equivalence import AS_OF, FILTERS, QUERIES, build

GRANULARITIES = ("document", "passage")
MATCHES = ("any", "all", "text")
ORDERS = ("relevance", "recent")
NEW_KEYS = {"match", "order", "offset", "total", "has_more"}
WORD = re.compile(r"[^\W_]+")


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    path = tmp_path_factory.mktemp("paged")
    return build(path), path / "mopple.db"


def _key(hit):
    return hit["uri"], hit.get("chunk_uri")


def _everything(store, query, **kw):
    return store.recall_details(query, limit=100000, as_of=AS_OF, offset=0, **kw)


def _paged_through(store, query, size, **kw):
    hits, offset, totals = [], 0, set()
    while True:
        page = store.recall_details(query, limit=size, as_of=AS_OF, offset=offset, **kw)
        assert page["offset"] == offset and len(page["hits"]) <= size
        assert page["has_more"] == (offset + len(page["hits"]) < page["total"])
        totals.add(page["total"])
        hits += page["hits"]
        offset += size
        if not page["has_more"]:
            assert offset >= page["total"]
            return hits, totals


def test_without_the_new_options_the_answer_is_the_classic_one(corpus):
    store, _ = corpus
    for granularity in GRANULARITIES:
        for query in ("harbour light north", "the", "zzz unknown"):
            classic = store.recall_details(query, limit=20, as_of=AS_OF, granularity=granularity)
            assert not NEW_KEYS & classic.keys()
            assert store.recall_details(query, limit=20, as_of=AS_OF, granularity=granularity,
                                        match=None, order=None, offset=None) == classic
            assert store.recall(query, limit=20, as_of=AS_OF, granularity=granularity) == classic["hits"]


@pytest.mark.parametrize("depth", [_paged.DEPTH, 5])
def test_pages_are_one_list_without_overlaps_or_gaps(corpus, monkeypatch, depth):
    store, _ = corpus
    monkeypatch.setattr(_paged, "DEPTH", depth)
    for granularity in GRANULARITIES:
        for match in MATCHES:
            for order in ORDERS:
                for query in ("the", "python error", "harbour light north", "zzz unknown"):
                    for name, kw in FILTERS.items():
                        options = dict(granularity=granularity, match=match, order=order, **kw)
                        whole = _everything(store, query, **options)
                        case = (depth, granularity, match, order, query, name)
                        assert whole["total"] == len(whole["hits"]) and not whole["has_more"], case
                        assert (whole["match"], whole["order"], whole["offset"]) == (match, order, 0)
                        keys = [_key(hit) for hit in whole["hits"]]
                        assert len(set(keys)) == len(keys), case
                        if granularity == "passage":
                            per = {}
                            for uri, _ in keys:
                                per[uri] = per.get(uri, 0) + 1
                            assert max(per.values(), default=0) <= 2, case
                        pages, totals = _paged_through(store, query, 7, **options)
                        assert totals == {whole["total"]}, case
                        assert pages == whole["hits"], case


def _fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


def _words(*texts):
    return {_fold(word) for text in texts for word in WORD.findall(text or "")}


def _oracle(path, scope=None, kinds=None, source_app=None):
    """``({visible uri: (words of title and text, valid_from)}, {document uri: [(fragment uri, words)]})``."""
    sphere, project, world = scope_values(scope)
    valid = instant(AS_OF)
    sql = """SELECT uri, title, text, valid_from FROM items WHERE sphere = ? AND project = ? AND world = ?
             AND silenced_at IS NULL AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)"""
    params = [sphere, project, world, valid, valid]
    if kinds:
        sql += " AND kind IN (%s)" % ", ".join("?" * len(kinds))
        params += kinds
    if source_app:
        sql += " AND origin_app = ?"
        params.append(source_app)
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        items = {uri: (_words(title, text), valid_from) for uri, title, text, valid_from in conn.execute(sql, params)}
        fragments = {}
        for document, chunk, text in conn.execute("SELECT document_uri, uri, text FROM chunks ORDER BY ordinal"):
            if document in items:
                fragments.setdefault(document, []).append((chunk, _words(text)))
    return items, fragments


def _fits(words, terms, match):
    return all(term in words for term in terms) if match == "all" else any(term in words for term in terms)


def _documents(items, fragments, terms, match):
    """The items whose own words, or the words of one of whose fragments, fit."""
    return {uri for uri, (words, _) in items.items()
            if _fits(words, terms, match) or any(_fits(w, terms, match) for _, w in fragments.get(uri, ()))}


@pytest.mark.parametrize("match", ["all", "text"])
def test_all_and_text_find_exactly_the_items_whose_words_match(corpus, match):
    store, path = corpus
    for query in QUERIES + ("harbour the light", "python ERROR", "de la"):
        terms = [_fold(term) for term in _paged.content_terms(query)]
        for name, kw in FILTERS.items():
            items, fragments = _oracle(path, **kw)
            documents = _documents(items, fragments, terms, match)
            found = _everything(store, query, match=match, **kw)
            assert {hit["uri"] for hit in found["hits"]} == documents, (query, name)
            assert found["total"] == len(documents)
            assert all({"signal": "text"} in hit["why"]["signals"] for hit in found["hits"])

            units = {(uri, None) for uri, (words, _) in items.items()
                     if uri not in fragments and _fits(words, terms, match)}
            units |= {(uri, chunk) for uri, chunks in fragments.items() for chunk, words in chunks
                      if _fits(words, terms, match)}
            answer = _everything(store, query, match=match, granularity="passage", **kw)
            passages = answer["hits"]
            assert answer["total"] == len(passages) <= len(units)
            listed = {_key(hit) for hit in passages}
            assert listed <= units, (query, name)
            folded = {(other["uri"], other["chunk_uri"]) for hit in passages for other in hit["also_in"]}
            per = {}
            for uri, _ in listed:
                per[uri] = per.get(uri, 0) + 1
            assert all(unit in listed or unit in folded or per.get(unit[0], 0) == 2 for unit in units), (query, name)


def test_any_keeps_every_text_match_and_adds_hits_by_meaning_or_links(corpus):
    store, path = corpus
    for query in QUERIES:
        terms = [_fold(term) for term in WORD.findall(query)]
        for name, kw in FILTERS.items():
            items, fragments = _oracle(path, **kw)
            texted = _documents(items, fragments, terms, "text")
            found = _everything(store, query, match="any", **kw)
            uris = {hit["uri"] for hit in found["hits"]}
            assert texted <= uris, (query, name)
            assert (found['total_text'], found['total_similar']) == (len(texted), len(uris - texted))
            for hit in found["hits"]:
                if hit["uri"] not in texted:
                    assert {s["signal"] for s in hit["why"]["signals"]} & {"vector", "graph"}
                    assert {"signal": "text"} not in hit["why"]["signals"]


def test_without_any_matching_word_all_and_text_give_nothing(corpus):
    store, _ = corpus
    assert _everything(store, "zzz unknown", match="any")["hits"]           # meaning still finds neighbours
    for match in ("all", "text"):
        for granularity in GRANULARITIES:
            for order in ORDERS:
                found = store.recall_details("zzz unknown", limit=10, as_of=AS_OF, match=match, order=order,
                                             granularity=granularity)
                assert (found["hits"], found["total"], found["has_more"]) == ([], 0, False)
    # "tide" appears, "zzz" does not: all needs both, text needs one.
    assert _everything(store, "tide zzz", match="all")["total"] == 0
    tide = _everything(store, "tide", match="text")["total"]
    assert _everything(store, "tide zzz", match="text")["total"] == tide > 0


@pytest.mark.parametrize("match", MATCHES)
def test_recent_lists_the_same_hits_newest_first_with_ties_by_uri(corpus, match):
    store, path = corpus
    for query in QUERIES:
        for name, kw in FILTERS.items():
            items, _ = _oracle(path, **kw)
            recent = _everything(store, query, match=match, order="recent", **kw)
            relevant = _everything(store, query, match=match, order="relevance", **kw)
            assert sorted(_key(h) for h in recent["hits"]) == sorted(_key(h) for h in relevant["hits"])
            assert recent["total"] == relevant["total"]
            order = [(items[hit["uri"]][1], hit["uri"]) for hit in recent["hits"]]
            assert all(a[0] > b[0] or (a[0] == b[0] and a[1] < b[1]) for a, b in zip(order, order[1:])), (query, name)
            for granularity in GRANULARITIES:
                listed = _everything(store, query, match=match, order="recent", granularity=granularity, **kw)
                dates = [items[hit["uri"]][1] for hit in listed["hits"]]
                if granularity == "document":
                    assert dates == sorted(dates, reverse=True)


def test_the_passage_candidates_by_words_are_those_of_the_classic_recall(corpus):
    store, _ = corpus
    with store._transaction() as conn:
        for query in QUERIES:
            fts = _paged.text_query(query, "any")
            for name, kw in FILTERS.items():
                kinds = tuple(kw["kinds"]) if "kinds" in kw else None
                where, params = _filters(scope_values(kw.get("scope")), kinds, instant(AS_OF), kw.get("source_app"))
                units = _paged._matching_units(conn, fts, where, params, True)
                for count, cap in ((40, 4), (400, 4), (7, 1)):
                    classic = _passages._lexical_match(conn, fts, where, params, count, cap)
                    taken = _paged._units_lexical(units, count, cap)
                    assert list(taken) == list(classic), (query, name, count)
                    assert all((taken[key]["fts_rowid"], taken[key]["rank"]) == (classic[key]["fts_rowid"],
                                                                              classic[key]["rank"]) for key in taken)


def test_a_count_alone_and_a_page_past_the_end(corpus):
    store, _ = corpus
    for granularity in GRANULARITIES:
        total = _everything(store, "harbour", match="text", granularity=granularity)["total"]
        counted = store.recall_details("harbour", limit=0, as_of=AS_OF, match="text", granularity=granularity)
        assert (counted["hits"], counted["total"], counted["has_more"]) == ([], total, total > 0)
        past = store.recall_details("harbour", limit=5, as_of=AS_OF, match="text", offset=total + 3,
                                    granularity=granularity)
        assert (past["hits"], past["total"], past["has_more"]) == ([], total, False)


def test_content_words_leave_out_common_words_without_case_or_accents():
    assert _paged.content_terms("the harbour of la luz") == ["harbour", "luz"]
    assert _paged.content_terms("MÁS Él que Tide") == ["Tide"]
    assert _paged.content_terms("de la que") == ["de", "la", "que"]        # only common words: all of them count
    assert _paged.content_terms("¿?") == []
    assert _paged.text_query("the tide", "any") == '"the" OR "tide"'
    assert _paged.text_query("the tide", "text") == '"tide"'
    assert _paged.text_query("python and error", "all") == '"python" AND "error"'
    assert _paged.text_query("...", "all") is None
    assert {"the", "de", "la", "que", "mas", "el", "and", "y"} <= _paged.STOPWORDS


DOC_SPLIT, DOC_ONE, NOTE = "hoard://mopple/document/split", "hoard://mopple/document/one", "hoard://mopple/note/n"


@pytest.fixture
def small(tmp_path):
    store = open_store(tmp_path)
    store.put_item(f"{NOTE}-title", "note", "Harbour", text="north light", valid_from="2021-01-01")
    store.put_item(f"{NOTE}-song", "note", "Song", text="Canción del puerto", valid_from="2022-01-01")
    store.put_item(f"{NOTE}-hidden", "note", "Hidden", text="harbour light", valid_from="2021-01-01")
    store.silence(f"{NOTE}-hidden")
    store.add_document(DOC_SPLIT, "Log", None, [{"locator": "p1", "text": "harbour only"},
                                                {"locator": "p2", "text": "light only"}], valid_from="2023-01-01")
    store.add_document(DOC_ONE, "Book", None, [{"locator": "p1", "text": "the harbour and its light"},
                                               {"locator": "p2", "text": "harbour light"},
                                               {"locator": "p3", "text": "harbour   light"}], valid_from="2020-01-01")
    for n in range(9):
        store.put_item(f"{NOTE}-tie{n}", "note", "Beacon", text="beacon", valid_from="2020-06-01")
    for n in range(3):
        store.put_item(f"{NOTE}-new{n}", "note", "Beacon", text="beacon tower", valid_from=f"2024-0{n + 1}-01")
    return store


def _uris(answer):
    return [hit["uri"] for hit in answer["hits"]]


def test_all_needs_every_word_in_the_item_or_in_one_fragment(small):
    found = small.recall_details("harbour light", limit=50, match="all")
    assert found["mode"] == "text" and found["vector_status"] == "no_model"
    assert sorted(_uris(found)) == sorted([f"{NOTE}-title", DOC_ONE]) and found["total"] == 2
    assert sorted(_uris(small.recall_details("harbour light", limit=50, match="text"))) == sorted(
        [f"{NOTE}-title", DOC_ONE, DOC_SPLIT])
    assert _uris(small.recall_details("cancion PUERTO", limit=5, match="all")) == [f"{NOTE}-song"]
    passages = small.recall_details("harbour light", limit=50, match="all", granularity="passage")
    assert sorted((h["uri"], h["chunk_uri"] is None) for h in passages["hits"]) == sorted(
        [(f"{NOTE}-title", True), (DOC_ONE, False), (DOC_ONE, False)])
    # p2 and p3 hold the same text once spaces are folded: they are one hit, and the count follows the list.
    assert passages["total"] == 3 and all(hit["also_in"] == [] for hit in passages["hits"])
    assert sorted(h["locator"] for h in passages["hits"] if h["uri"] == DOC_ONE)[0] == "p1"
    roomy = small.recall_details("harbour light", limit=50, match="all", granularity="passage", per_document=3)
    assert roomy["total"] == 3 == len(roomy["hits"])
    split = small.recall_details("harbour light", limit=50, match="text", granularity="passage", per_document=1)
    assert sorted(_uris(split)) == sorted([f"{NOTE}-title", DOC_ONE, DOC_SPLIT]) and split["total"] == 3


@pytest.mark.parametrize("repeat", [False, True])
def test_passage_pages_keep_the_cap_with_and_without_repeated_texts(tmp_path, repeat):
    store = open_store(tmp_path)
    for d in range(6):
        store.add_document(f"hoard://mopple/document/d{d}", f"Doc {d}", None,
                           [{"locator": f"p{n}", "text": f"anchor {d} {n}" if not (repeat and n == 0) else "anchor"}
                            for n in range(d + 1)], valid_from=f"202{d}-01-01")
    for n in range(4):
        store.put_item(f"{NOTE}{n}", "note", "Anchor", text=f"anchor note {n}", valid_from="2019-01-01")
    for order in ORDERS:
        for per_document in (1, 2, 3):
            options = dict(match="text", order=order, per_document=per_document, granularity="passage", as_of=AS_OF)
            whole = store.recall_details("anchor", limit=1000, offset=0, **options)
            assert whole["total"] == len(whole["hits"]), (order, per_document)
            per = Counter(hit["uri"] for hit in whole["hits"])
            assert max(per.values()) <= per_document
            if repeat:
                # The six copies of "anchor" (the first fragment of each document) are one hit naming the others.
                copies = [hit for hit in whole["hits"] if hit["snippet"] == "anchor"]
                assert len(copies) == 1 and len(copies[0]["also_in"]) == 5
            else:
                assert whole["total"] == 4 + sum(min(d + 1, per_document) for d in range(6))
            pages = []
            for offset in range(0, whole["total"], 2):
                pages += store.recall_details("anchor", limit=2, offset=offset, **options)["hits"]
            assert pages == whole["hits"]


def test_folding_follows_rewritten_items_and_new_document_revisions(tmp_path):
    store = open_store(tmp_path)
    store.put_item(f"{NOTE}a", "note", "A", text="lamp oil")
    store.put_item(f"{NOTE}b", "note", "B", text="lamp wick")
    store.add_document("hoard://mopple/document/manual", "Manual", None, [{"locator": "p1", "text": "lamp glass"}])

    def passages():
        return store.recall_details("lamp", limit=10, match="text", granularity="passage")

    assert passages()["total"] == 3
    store.put_item(f"{NOTE}b", "note", "B", text="lamp  oil")              # now the same text as A, spaces apart
    folded = passages()
    assert folded["total"] == 2 and sorted(len(hit["also_in"]) for hit in folded["hits"]) == [0, 1]
    store.add_document("hoard://mopple/document/manual", "Manual", None, [{"locator": "p1", "text": "lamp oil"}])
    assert passages()["total"] == 1
    store.put_item(f"{NOTE}a", "note", "A", text="lamp shade")
    assert passages()["total"] == 2


def test_recent_breaks_ties_by_uri_across_pages(small):
    for order in ORDERS:
        whole = small.recall_details("beacon", limit=100, as_of=AS_OF, match="text", order=order, offset=0)
        assert whole["total"] == 12
        pages = []
        for offset in range(0, 12, 4):
            page = small.recall_details("beacon", limit=4, as_of=AS_OF, match="text", order=order, offset=offset)
            assert page["has_more"] == (offset + 4 < 12)
            pages += page["hits"]
        assert pages == whole["hits"]
    recent = _uris(small.recall_details("beacon", limit=100, order="recent", match="all"))
    assert recent == [f"{NOTE}-new2", f"{NOTE}-new1", f"{NOTE}-new0"] + sorted(f"{NOTE}-tie{n}" for n in range(9))


def test_wrong_values_are_refused(small):
    for wrong in ({"match": "some"}, {"match": "ALL"}, {"match": 1}, {"order": "newest"}, {"order": 0},
                  {"offset": -1}, {"offset": 1.5}, {"offset": True}, {"offset": "2"}):
        with pytest.raises(ValueError):
            small.recall_details("beacon", **wrong)


def test_the_http_route_pages_and_refuses_wrong_values(small):
    app = FastAPI()
    app.state.store = small
    app.include_router(router)
    with TestClient(app) as client:
        classic = client.post("/api/store/recall", json={"query": "beacon"})
        assert classic.status_code == 200 and not NEW_KEYS & classic.json().keys()
        first = client.post("/api/store/recall", json={"query": "beacon", "limit": 5, "match": "all",
                                                       "order": "recent", "offset": 0}).json()
        second = client.post("/api/store/recall", json={"query": "beacon", "limit": 10, "match": "all",
                                                        "order": "recent", "offset": 5}).json()
        assert (first["total"], first["has_more"], second["has_more"]) == (12, True, False)
        assert [h["uri"] for h in first["hits"] + second["hits"]] == _uris(
            small.recall_details("beacon", limit=12, match="all", order="recent"))
        for wrong in ({"match": "some"}, {"order": "old"}, {"offset": -1}, {"offset": 1.5}, {"offset": "2"},
                      {"offset": True}):
            assert client.post("/api/store/recall", json={"query": "beacon", **wrong}).status_code == 422, wrong
