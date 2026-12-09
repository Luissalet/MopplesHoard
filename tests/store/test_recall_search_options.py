"""The search options of the paged recall: phrase, prefix, substring, with_title, meta, locator prefixes, order_by,
terms, freshness and the count alone.

The seeded corpus of the equivalence test is searched with each option and paged through (also with a head shrunk
to a few candidates, so that pages run into the tail); a brute-force reading of the database is the oracle of what
phrase and substring must find. Small stores check each meaning on its own.
"""
import json
import re
import sqlite3
import time
import unicodedata

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.store import SubstringIndexNotReady, _paged, _substring, open_store
from mopple_hoard.store._records import instant
from mopple_hoard.store.routes import router
from test_recall_equivalence import AS_OF, FILTERS, build

GRANULARITIES = ("document", "passage")
WORD = re.compile(r"[^\W_]+")


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    path = tmp_path_factory.mktemp("options")
    store = build(path)
    store.build_substring_index()
    return store, path / "mopple.db"


def _key(hit):
    return hit["uri"], hit.get("chunk_uri")


def _whole(store, query, **kw):
    return store.recall_details(query, limit=100000, as_of=AS_OF, offset=0, **kw)


def _pages(store, query, size, **kw):
    hits, offset = [], 0
    while True:
        page = store.recall_details(query, limit=size, as_of=AS_OF, offset=offset, **kw)
        hits += page["hits"]
        offset += size
        if not page["has_more"]:
            return hits, page["total"]


def _fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c)).casefold()


def _visible(path, kw):
    """``({uri: (title, text, valid_from)}, {document: [(fragment uri, locator, text)]})`` the filter lets through."""
    from mopple_hoard.store._records import scope_values
    sphere, project, world = scope_values(kw.get("scope"))
    valid = instant(AS_OF)
    sql = """SELECT uri, title, text, valid_from FROM items WHERE sphere = ? AND project = ? AND world = ?
             AND silenced_at IS NULL AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)"""
    params = [sphere, project, world, valid, valid]
    if kw.get("kinds"):
        sql += " AND kind IN (%s)" % ", ".join("?" * len(kw["kinds"]))
        params += kw["kinds"]
    if kw.get("source_app"):
        sql += " AND origin_app = ?"
        params.append(kw["source_app"])
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        items = {uri: (title, text, day) for uri, title, text, day in conn.execute(sql, params)}
        fragments = {}
        for document, chunk, locator, text in conn.execute(
                "SELECT document_uri, uri, locator, text FROM chunks ORDER BY ordinal"):
            if document in items:
                fragments.setdefault(document, []).append((chunk, locator, text))
    return items, fragments


def _phrase_in(text, words):
    tokens = [_fold(word) for word in WORD.findall(text or "")]
    wanted = [_fold(word) for word in words]
    return any(tokens[at:at + len(wanted)] == wanted for at in range(len(tokens) - len(wanted) + 1))


def _substrings_in(fields, terms):
    folded = [_fold(field) for field in fields]
    return all(any(_fold(term) in field for field in folded) for term in terms)


def _oracle(path, kw, fits):
    """The documents and the passages whose own fields (an item's title or text, one fragment) fit."""
    items, fragments = _visible(path, kw)
    documents = {uri for uri, (title, text, _) in items.items()
                 if fits((title, text)) or any(fits((t,)) for _, _, t in fragments.get(uri, ()))}
    units = {(uri, None) for uri, (title, text, _) in items.items() if uri not in fragments and fits((title, text))}
    units |= {(uri, chunk) for uri, chunks in fragments.items() for chunk, _, text in chunks if fits((text,))}
    return documents, units


def _check_passages(answer, units):
    listed = {_key(hit) for hit in answer["hits"]}
    folded = {(other["uri"], other["chunk_uri"]) for hit in answer["hits"] for other in hit["also_in"]}
    per = {}
    for uri, _ in listed:
        per[uri] = per.get(uri, 0) + 1
    assert listed <= units
    assert all(unit in listed or unit in folded or per.get(unit[0], 0) == 2 for unit in units)


@pytest.mark.parametrize("query", ["harbour light", "the tide", "light north", "de la", "python error"])
def test_phrase_finds_the_words_one_after_the_other(corpus, query):
    store, path = corpus
    words = WORD.findall(query)
    for name, kw in FILTERS.items():
        documents, units = _oracle(path, kw, lambda fields: any(_phrase_in(field, words) for field in fields))
        found = _whole(store, query, match="phrase", **kw)
        assert {hit["uri"] for hit in found["hits"]} == documents and found["total"] == len(documents), (query, name)
        assert found["terms"] == {"used": words, "dropped": [], "too_short": []}
        _check_passages(_whole(store, query, match="phrase", granularity="passage", **kw), units)


@pytest.mark.parametrize("query", ["arbo", "ight", "ARB IGHT", "the ython", "ter rro"])
def test_substring_finds_every_word_inside_a_token(corpus, query):
    store, path = corpus
    terms = [word for word in _paged.content_terms(query) if len(word) >= 3]
    for name, kw in FILTERS.items():
        documents, units = _oracle(path, kw, lambda fields: _substrings_in(fields, terms))
        found = _whole(store, query, match="substring", **kw)
        assert {hit["uri"] for hit in found["hits"]} == documents and found["total"] == len(documents), (query, name)
        # Snippets come from the trigram index (a hit cited by meaning may show another passage).
        assert not documents or any(_fold(terms[0]) in _fold(hit["snippet"]) for hit in found["hits"]), (query, name)
        _check_passages(_whole(store, query, match="substring", granularity="passage", **kw), units)


@pytest.mark.parametrize("depth", [_paged.DEPTH, 5])
def test_every_new_option_pages_as_one_list(corpus, monkeypatch, depth):
    store, _ = corpus
    monkeypatch.setattr(_paged, "DEPTH", depth)
    cases = [
        ("harbour light", {"match": "phrase"}),
        ("harb lig", {"match": "all", "prefix": True}),
        ("harb lig", {"match": "text", "prefix": True}),
        ("harbour li", {"match": "phrase", "prefix": True}),
        ("arbo ight", {"match": "substring"}),
        ("harbour light", {"match": "all", "with_title": True}),
        ("tide", {"match": "text", "locator_prefix": ["p1", "p2"]}),
        ("tide", {"match": "any", "locator_prefix_not": ["p1"]}),
        ("tide", {"match": "text", "order": "recent", "order_by": "recorded_from"}),
        ("light", {"match": "text", "order": "recent", "order_by": "meta.missing"}),
    ]
    for query, options in cases:
        for granularity in GRANULARITIES:
            for order in ("relevance", "recent"):
                if "order_by" in options and order == "relevance":
                    continue
                kw = {"granularity": granularity, "order": order, **options}
                whole = _whole(store, query, **kw)
                assert whole["total"] == len(whole["hits"]) and not whole["has_more"], (query, kw)
                keys = [_key(hit) for hit in whole["hits"]]
                assert len(set(keys)) == len(keys)
                pages, total = _pages(store, query, 7, **kw)
                assert total == whole["total"] and pages == whole["hits"], (query, kw)


def test_prefix_matches_the_start_of_words(corpus):
    store, path = corpus
    items, fragments = _visible(path, {})
    for query, match in (("harb lig", "all"), ("harb lig", "text"), ("pyth", "all")):
        stems = [_fold(word) for word in WORD.findall(query)]

        def fits(fields):
            tokens = [{_fold(word) for word in WORD.findall(field or "")} for field in fields]
            joined = set().union(*tokens)
            starts = [any(token.startswith(stem) for token in joined) for stem in stems]
            return all(starts) if match == "all" else any(starts)

        documents = {uri for uri, (title, text, _) in items.items()
                     if fits((title, text)) or any(fits((t,)) for _, _, t in fragments.get(uri, ()))}
        found = _whole(store, query, match=match, prefix=True)
        assert {hit["uri"] for hit in found["hits"]} == documents, query
        whole_words = _whole(store, query, match=match)["total"]
        assert found["total"] > whole_words == 0


def test_terms_say_which_words_were_used(corpus):
    store, _ = corpus
    assert _whole(store, "the harbour of la luz", match="all")["terms"] == {
        "used": ["harbour", "luz"], "dropped": ["the", "of", "la"], "too_short": []}
    assert _whole(store, "the harbour", match="any")["terms"]["used"] == ["the", "harbour"]
    assert _whole(store, "the the tide", match="phrase")["terms"]["used"] == ["the", "the", "tide"]
    assert _whole(store, "go harbour of", match="substring")["terms"] == {
        "used": ["harbour"], "dropped": ["of"], "too_short": ["go"]}
    # Words shorter than three characters are matched whole under prefix: a short prefix costs too much.
    short = _whole(store, "de harb", match="all", prefix=True)
    assert short["terms"]["prefixed"] == ["harb"] and short["total"] == _whole(store, "de harbour", match="all")["total"]
    assert "prefixed" not in _whole(store, "harb", match="all")["terms"]
    two = _whole(store, "de la", match="phrase", prefix=True)
    assert two["terms"]["prefixed"] == [] and [h["uri"] for h in two["hits"]] == [
        h["uri"] for h in _whole(store, "de la", match="phrase")["hits"]]
    counted = store.recall_details("tide", limit=0, as_of=AS_OF, match="text", granularity="passage")
    assert counted["hits"] == [] and counted["total"] > 0 and counted["terms"]["used"] == ["tide"]


def test_wrong_option_values_are_refused(corpus):
    store, _ = corpus
    for wrong in ({"match": "phrase", "prefix": "yes"}, {"match": "any", "prefix": True},
                  {"match": "substring", "prefix": True}, {"match": "text", "with_title": True},
                  {"match": "any", "with_title": True}, {"meta": []}, {"meta": {}}, {"meta": {"a\"b": 1}},
                  {"meta": {"k": None}}, {"meta": {"k": [1, [2]]}}, {"meta": {"k": float("nan")}},
                  {"meta": {"k": []}}, {"locator_prefix": "p1"}, {"locator_prefix": []},
                  {"locator_prefix_not": [""]}, {"locator_prefix": [3]}, {"order_by": "valid_from"},
                  {"order": "recent", "order_by": "title"}, {"order": "recent", "order_by": "meta."},
                  {"order": "recent", "order_by": "meta.a'b"}, {"freshness": "yes"}, {"match": "phrase", "with_title": 1}):
        with pytest.raises(ValueError):
            store.recall_details("harbour", **wrong)
    with pytest.raises(ValueError, match="3 characters"):
        store.recall_details("go to", match="substring")


DOC = "hoard://mopple/document/manual"
NOTE = "hoard://mopple/note/n"


@pytest.fixture
def small(tmp_path):
    store = open_store(tmp_path)
    store.put_item(f"{NOTE}1", "note", "Facturas", text="las facturas de la luz", valid_from="2021-01-01",
                   meta={"type": "bill", "year": 2021, "paid": True, "last_seen": "2024-05-01"})
    store.put_item(f"{NOTE}2", "note", "Multiagent", text="a multiagent system for the harbour",
                   valid_from="2022-01-01", meta={"type": "paper", "year": 2022, "paid": False})
    store.put_item(f"{NOTE}3", "note", "Light", text="the light of the harbour", valid_from="2023-01-01",
                   meta={"type": "bill", "year": "2021", "last_seen": "2025-01-01"})
    store.put_item(f"{NOTE}4", "note", "Lighthouse", text="harbour light keepers", valid_from="2020-01-01",
                   meta={"last_seen": 5})
    store.add_document(DOC, "Harbour guide", None,
                       [{"locator": "layer:1", "text": "the light at night"},
                        {"locator": "a#2", "text": "harbour light rules"},
                        {"locator": "p3", "text": "nothing here"}], valid_from="2024-01-01")
    return store


def _uris(answer):
    return [hit["uri"] for hit in answer["hits"]]


def test_phrase_needs_the_order_and_keeps_common_words(small):
    assert sorted(_uris(small.recall_details("harbour light", match="phrase"))) == [DOC, f"{NOTE}4"]
    assert _uris(small.recall_details("light harbour", match="phrase")) == []
    assert _uris(small.recall_details("light of the harbour", match="phrase")) == [f"{NOTE}3"]
    assert sorted(_uris(small.recall_details("light harbour", match="all"))) == sorted([DOC, f"{NOTE}3", f"{NOTE}4"])
    assert sorted(_uris(small.recall_details("harb lig", match="phrase", prefix=True))) == [DOC, f"{NOTE}4"]


def test_prefix_finds_longer_words(small):
    assert _uris(small.recall_details("factura", match="all")) == []
    assert _uris(small.recall_details("factura", match="all", prefix=True)) == [f"{NOTE}1"]
    assert _uris(small.recall_details("factura zzz", match="text", prefix=True)) == [f"{NOTE}1"]


def test_substring_waits_for_its_index_then_finds_parts_of_words(small):
    assert small.substring_index_status() == {"state": "absent"}
    with pytest.raises(SubstringIndexNotReady) as raised:
        small.recall_details("agent", match="substring")
    assert raised.value.status["state"] in ("building", "ready")
    deadline = time.monotonic() + 30
    while small.substring_index_status()["state"] != "ready" and time.monotonic() < deadline:
        time.sleep(0.05)
    status = small.substring_index_status()
    assert status["state"] == "ready" and status["rows_done"] == status["rows_total"] == 8
    found = small.recall_details("AGENT", match="substring")
    assert _uris(found) == [f"{NOTE}2"] and "multiagent" in found["hits"][0]["snippet"].lower()
    assert _uris(small.recall_details("agent", match="all")) == []
    # Writes after the build are indexed by the triggers: new, rewritten and removed rows.
    small.put_item(f"{NOTE}5", "note", "Agents", text="reagents", valid_from="2020-01-01")
    small.put_item(f"{NOTE}2", "note", "Multi", text="no more", valid_from="2022-01-01")
    assert _uris(small.recall_details("agent", match="substring")) == [f"{NOTE}5"]
    small.add_document(DOC, "Harbour guide", None, [{"locator": "p1", "text": "nightly agenda"}],
                       valid_from="2024-01-01")
    passages = small.recall_details("agen", match="substring", granularity="passage")
    assert sorted(_key(hit) for hit in passages["hits"])[0][0] == DOC
    assert {hit["uri"] for hit in passages["hits"]} == {DOC, f"{NOTE}5"}
    assert _uris(small.recall_details("ight rules", match="substring")) == []
    assert small.build_substring_index()["state"] == "ready"


def test_a_build_cut_short_goes_on_where_it_was(small, monkeypatch):
    monkeypatch.setattr(_substring, "BATCH", 2)
    # A build that stopped after indexing two items: its tables, triggers and state are there.
    with small._transaction(write=True) as conn:
        _substring._create(conn)
        conn.execute("INSERT INTO text_indexes(name, state, rows_total) VALUES ('substring', 'building', 8)")
        conn.execute("INSERT INTO items_tri(rowid, title, text) SELECT rowid, title, text FROM items LIMIT 2")
    assert small.substring_index_status()["state"] == "building"
    with pytest.raises(SubstringIndexNotReady):
        small.recall_details("agent", match="substring")
    small.build_substring_index()
    with sqlite3.connect(small.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM items_tri").fetchone()[0] == 5
        assert conn.execute("SELECT COUNT(*) FROM chunks_tri").fetchone()[0] == 3
    assert _uris(small.recall_details("agent", match="substring")) == [f"{NOTE}2"]


def test_with_title_lets_the_title_count_in_each_fragment(small):
    # "guide" is only in the title, "rules" only in the second fragment.
    assert _uris(small.recall_details("guide rules", match="all")) == []
    assert _uris(small.recall_details("guide rules", match="all", with_title=True)) == [DOC]
    passages = small.recall_details("guide rules", match="all", with_title=True, granularity="passage")
    assert [hit["locator"] for hit in passages["hits"]] == ["a#2"] and passages["total"] == 1
    every = small.recall_details("harbour guide", match="phrase", with_title=True, granularity="passage",
                                 per_document=5)
    assert sorted(hit["locator"] for hit in every["hits"]) == ["a#2", "layer:1", "p3"]
    assert _uris(small.recall_details("guid rule", match="all", prefix=True, with_title=True)) == [DOC]
    small.build_substring_index()
    assert _uris(small.recall_details("uid ules", match="substring", with_title=True)) == [DOC]
    assert _uris(small.recall_details("uid ules", match="substring")) == []
    # A note's title already counts: notes have no fragments.
    assert _uris(small.recall_details("lighthouse keepers", match="all", with_title=True)) == [f"{NOTE}4"]


def test_meta_filters_by_top_level_keys(small):
    def found(meta, query="harbour light facturas", **kw):
        return sorted(_uris(small.recall_details(query, match="text", limit=50, meta=meta, **kw)))

    assert found({"type": "bill"}) == [f"{NOTE}1", f"{NOTE}3"]
    assert found({"type": ["paper", "bill"]}) == [f"{NOTE}1", f"{NOTE}2", f"{NOTE}3"]
    assert found({"year": 2021}) == [f"{NOTE}1"]                   # the number, not the string "2021"
    assert found({"year": "2021"}) == [f"{NOTE}3"]
    assert found({"paid": True}) == [f"{NOTE}1"]
    assert found({"paid": False}) == [f"{NOTE}2"]
    assert found({"year": 1}) == [] and found({"paid": 1}) == []
    assert found({"type": "bill", "year": 2021}) == [f"{NOTE}1"]
    assert found({"type": "bill"}, granularity="passage") == [f"{NOTE}1", f"{NOTE}3"]
    assert small.recall_details("harbour", match="any", meta={"type": "none"})["total"] == 0


def test_locator_prefixes_keep_or_leave_out_fragments(small):
    def passages(**kw):
        answer = small.recall_details("light", match="text", granularity="passage", per_document=5, **kw)
        return sorted((hit["uri"], hit["locator"]) for hit in answer["hits"])

    everything = passages()
    assert (DOC, "layer:1") in everything and (f"{NOTE}3", None) in everything
    assert passages(locator_prefix=["layer:"]) == [(DOC, "layer:1")]
    assert passages(locator_prefix_not=["layer:", "a#"]) == [p for p in everything if p[0] != DOC]
    assert passages(locator_prefix=["layer:", "a#"], locator_prefix_not=["a#"]) == [(DOC, "layer:1")]
    documents = small.recall_details("rules", match="text", locator_prefix_not=["a#"])
    assert documents["total"] == 0
    cited = small.recall_details("light", match="text", locator_prefix=["a#"])
    assert _uris(cited) == [DOC] and cited["hits"][0]["locator"] == "a#2"


def test_order_by_sorts_newest_first_by_the_date_named(small):
    def recent(order_by, query="harbour light facturas"):
        return _uris(small.recall_details(query, match="text", order="recent", order_by=order_by, limit=50))

    assert recent("valid_from") == [DOC, f"{NOTE}3", f"{NOTE}2", f"{NOTE}1", f"{NOTE}4"]
    assert recent(None) == recent("valid_from")
    # Items without the key (or with a value that is not text) come last, ties by uri.
    assert recent("meta.last_seen") == [f"{NOTE}3", f"{NOTE}1", DOC, f"{NOTE}2", f"{NOTE}4"]
    small.put_item(f"{NOTE}2", "note", "Multiagent", text="a multiagent system for the harbour",
                   valid_from="2022-01-01")
    assert recent("recorded_from")[0] == f"{NOTE}2"
    passages = small.recall_details("light", match="text", order="recent", order_by="meta.last_seen",
                                    granularity="passage", per_document=5, limit=50)
    assert _uris(passages)[0] == f"{NOTE}3"


def test_freshness_names_the_newest_item_and_the_last_import(small, tmp_path):
    (tmp_path / "refresh-state.json").write_text(json.dumps({"version": 1, "sources": {
        "mopple": {"last_ok": "2026-12-01T00:00:00+00:00",
                   "last_run": {"finished": "2026-12-02T00:00:00+00:00", "ok": False, "error": "secret detail"}},
        "mopple-extra": {"last_ok": None, "last_run": {"finished": "2026-12-03T00:00:00+00:00", "ok": True}},
        "other": {"last_ok": "2026-01-01T00:00:00+00:00"}}}), encoding="utf-8")
    answer = small.recall_details("harbour", match="text")
    fresh = answer["freshness"]["mopple"]
    newest = max(small.get_item(f"{NOTE}{n}")["recorded_from"] for n in range(1, 5))
    assert fresh["last_recorded"] == max(newest, small.get_item(DOC)["recorded_from"])
    assert fresh["imports"] == [
        {"importer": "mopple", "last_ok": "2026-12-01T00:00:00+00:00", "finished": "2026-12-02T00:00:00+00:00",
         "ok": False},
        {"importer": "mopple-extra", "last_ok": None, "finished": "2026-12-03T00:00:00+00:00", "ok": True}]
    assert "secret" not in json.dumps(answer["freshness"])
    assert set(small.recall_details("harbour", match="text", source_app="nobody")["freshness"]) == {"nobody"}
    assert small.recall_details("harbour", match="text", source_app="nobody")["freshness"]["nobody"] == {
        "last_recorded": None, "imports": []}
    classic = small.recall_details("harbour")
    assert "freshness" not in classic and "terms" not in classic
    assert small.recall_details("harbour", freshness=True)["freshness"]["mopple"]["last_recorded"]
    assert "freshness" not in small.recall_details("harbour", match="text", freshness=False)
    (tmp_path / "refresh-state.json").write_text("not json", encoding="utf-8")
    assert small.recall_details("harbour", match="text")["freshness"]["mopple"]["imports"] == []


def test_freshness_uses_the_apps_the_refresh_recorded(small, tmp_path):
    from mopple_hoard.store import _freshness
    (tmp_path / "refresh-state.json").write_text(json.dumps({"version": 1, "sources": {
        "hub": {"apps": ["agora"], "last_ok": "2026-12-04T00:00:00+00:00",
                "last_run": {"finished": "2026-12-04T00:00:00+00:00", "ok": True, "error": "C:/private/path"}},
        "data-files-photos": {"apps": ["atlas", "daguerre", "nightingale"], "last_ok": None,
                              "last_run": {"finished": "2026-12-05T00:00:00+00:00", "ok": False,
                                           "error": "secret detail"}},
        "mopple-renamed": {"apps": ["agora"], "last_ok": None},            # its name no longer decides
        "mopple-old": {"last_ok": "2026-11-01T00:00:00+00:00"}}}), encoding="utf-8")
    with small._transaction() as conn:
        fresh = _freshness.freshness(conn, tmp_path, ["agora", "nightingale", "mopple", "hub"],
                                     ("personal", "", ""))
    assert [run["importer"] for run in fresh["agora"]["imports"]] == ["hub", "mopple-renamed"]
    assert fresh["nightingale"]["imports"] == [{"importer": "data-files-photos", "last_ok": None,
                                                "finished": "2026-12-05T00:00:00+00:00", "ok": False}]
    assert [run["importer"] for run in fresh["mopple"]["imports"]] == ["mopple-old"]   # old state: by its name
    assert fresh["hub"]["imports"] == []
    assert "secret" not in json.dumps(fresh) and "private" not in json.dumps(fresh)
    answer = small.recall_details("harbour", match="text", source_app="agora")
    assert [run["importer"] for run in answer["freshness"]["agora"]["imports"]] == ["hub", "mopple-renamed"]


def test_the_http_route_takes_every_option(small):
    app = FastAPI()
    app.state.store = small
    app.include_router(router)
    with TestClient(app) as client:
        def post(**body):
            return client.post("/api/store/recall", json={"query": "harbour light", **body})

        counted = post(match="all", limit=0).json()
        assert counted["hits"] == [] and counted["total"] == 3
        assert _uris(post(match="phrase").json()) == _uris(small.recall_details("harbour light", match="phrase"))
        assert _uris(post(query="factura", match="all", prefix=True).json()) == [f"{NOTE}1"]
        assert sorted(_uris(post(query="light facturas", match="text", meta={"type": "bill"}).json())) == [
            f"{NOTE}1", f"{NOTE}3"]
        assert _uris(post(match="text", locator_prefix=["a#"]).json()) == [DOC]
        assert post(match="text", order="recent", order_by="meta.last_seen").json()["hits"][0]["uri"] == f"{NOTE}3"
        assert post(query="guide rules", match="all", with_title=True).json()["total"] == 1
        assert post(match="all").json()["terms"]["used"] == ["harbour", "light"]
        assert client.get("/api/store/substring_index").json() == {"state": "absent"}
        waiting = post(query="agent", match="substring")
        assert waiting.status_code == 503 and waiting.headers["Retry-After"] == "5"
        assert waiting.json()["detail"]["substring_index"]["state"] in ("building", "ready")
        small.build_substring_index()
        assert client.post("/api/store/substring_index").json()["state"] == "ready"
        assert _uris(post(query="agent", match="substring").json()) == [f"{NOTE}2"]
        for wrong in ({"match": "words"}, {"prefix": "yes"}, {"match": "any", "prefix": True}, {"meta": [1]},
                      {"meta": {"k": None}}, {"locator_prefix": "a"}, {"order_by": "valid_from"},
                      {"freshness": "no"}, {"query": "go", "match": "substring"}):
            assert post(**wrong).status_code == 422, wrong


def test_the_ensured_schema_is_created_on_open_and_an_old_version_5_row_is_accepted(tmp_path):
    open_store(tmp_path).put_item(f"{NOTE}1", "note", "Lamp")
    path = tmp_path / "mopple.db"
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'items_origin_recorded'").fetchone()
        conn.execute("DROP TABLE revision_edges")
        conn.execute("DELETE FROM store_migrations WHERE version = 6")
        conn.execute("INSERT INTO store_migrations(version) VALUES (5)")
    reopened = open_store(tmp_path)
    assert reopened.get_item(f"{NOTE}1")["title"] == "Lamp"
    with sqlite3.connect(path) as conn:
        assert [row[0] for row in conn.execute("SELECT version FROM store_migrations ORDER BY version")] == [1, 2, 3, 4, 6]
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'revision_edges'").fetchone()
        conn.execute("INSERT INTO store_migrations(version) VALUES (7)")
    with pytest.raises(RuntimeError, match="newer version"):
        open_store(tmp_path)
