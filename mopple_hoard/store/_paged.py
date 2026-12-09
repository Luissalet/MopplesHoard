"""Recall that can be paged: every word required or text required, newest first, an offset and an exact count.

The classic recall (``_recall`` and ``_passages``) ranks a window sized from ``limit`` and lists its best ``limit``
hits; a larger window can reorder the first ones, so it cannot be paged. This module answers when the caller names
``match``, ``order`` or ``offset``, and builds one list that does not depend on ``limit`` or ``offset``:

* The head: the hybrid ranking of the classic recall (words, meaning, graph, pruning, trust and age), computed at a
  fixed depth of ``DEPTH`` candidates per signal, and ordered by score.
* The tail: every other item (or passage) whose text matches, in the order of the text index (rank, then uri).

``offset`` and ``limit`` cut that list, so consecutive pages neither overlap nor leave gaps, and ``total`` counts it.

``match``
    ``any``: the words of the query are OR'ed, as in the classic recall, and a hit found only by meaning or by a
    link is kept when the classic pruning keeps it (it can only come from the head).
    ``all``: every content word of the query must appear in the item's own text or title, or within one of its
    fragments (one fragment holding them all); meaning and links only reorder the head, they add nothing.
    ``text``: at least one content word must appear (OR); meaning and links only reorder, they add nothing.
    A content word is a word of the query (letters and digits, as the text index splits them) that is not in
    ``STOPWORDS``, compared without case or accents. A query made only of such words keeps them all.
``order``
    ``relevance``: head, then tail. ``recent``: the same set of hits, newest ``valid_from`` first, ties by uri (and,
    for passages, by the fragment's place in its document).
``total``
    The exact length of that list. With ``match=any`` the hits found only by meaning or links are the ones of the
    head, so ``total`` is exact for the list but does not count every item that is somewhat similar in meaning.

Hits outside the head have ``score`` 0.0: their place comes from the text index or from their date.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import threading
import unicodedata
from collections import Counter
from itertools import chain

from ..hoard_link.docs.vecmath import rrf

from . import _passages, _recall
from ._passages import _NO_FRAGMENTS
from ._recall import _TERMS, TRUST_PRIOR, TRUST_SPAN, VECTOR_FLOOR, VECTOR_RATIO, _decay, _filters, _trust
from ._records import keyed, payloads

MATCHES = ("any", "all", "text")
ORDERS = ("relevance", "recent")
#: Candidates per signal of the ranked head: the window the classic recall uses for its largest page (100).
DEPTH = 400
#: Words that do not count as content for ``match=all`` and ``match=text``, folded (no case, no accents).
STOPWORDS = frozenset("""
    a an and are as at be but by for from has have he her his i if in into is it its me my no not of on or our she so
    than that the their them then there these they this to was we were what when where which who why will with you
    your al algo como con de del el ella ellas ellos en era es esa ese eso esta este esto fue ha han hay la las le
    les lo los mas me mi mis muy nos o para pero por que se sin sobre su sus te tu un una unas uno unos y ya yo
""".split())


def _fold(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c)).casefold()


def content_terms(query: str) -> list[str]:
    """The content words of ``query``, in order and once each; all its words when none is a content word."""
    terms = list(dict.fromkeys(_TERMS.findall(query)))[:64]
    return [term for term in terms if _fold(term) not in STOPWORDS] or terms


def text_query(query: str, match: str) -> str | None:
    """The text index query for ``match``, or None when the query has no words."""
    terms = list(dict.fromkeys(_TERMS.findall(query)))[:64] if match == "any" else content_terms(query)
    if not terms:
        return None
    return (" AND " if match == "all" else " OR ").join(f'"{term}"' for term in terms)


def _answer(hits, total, offset, match, order, mode, status, pruned, **extra):
    return {"hits": hits, "mode": mode, "vector_status": status, "pruned": pruned, **extra,
            "match": match, "order": order, "offset": offset, "total": total, "has_more": offset + len(hits) < total}


def _weigh(conn, uris, valid, rows, trust, weights):
    """Add the item rows, trust and weight (trust by use and age) of ``uris`` not yet known."""
    fresh = [uri for uri in dict.fromkeys(uris) if uri not in weights]
    if not fresh:
        return
    trust.update(_trust(conn, fresh))
    rows.update((row["uri"], row) for row in keyed(conn, "items", [uri for uri in fresh if uri not in rows]))
    weights.update((uri, (1.0 + TRUST_SPAN * (trust[uri]["value"] - TRUST_PRIOR))
                    * _decay(rows[uri]["valid_from"], valid)) for uri in fresh)


def _in_order(entries, lazy):
    """The values of ``[(sort key, value)]`` by sort key (unique): all sorted at once, or, when ``lazy``, taken one
    by one from a heap, so that reading only the start does not sort the rest."""
    if not lazy:
        return [value for _, value in sorted(entries)]

    def taken():
        heapq.heapify(entries)
        while entries:
            yield heapq.heappop(entries)[1]
    return taken()


def _newest_first(pairs):
    """``[(key, valid_from)]`` newest first, ties by key."""
    return sorted(sorted(pairs, key=lambda pair: pair[0]), key=lambda pair: pair[1], reverse=True)


def _kept(ranking, texted, dense_similarity, graph, match):
    """The ranked candidates that stay in the head: with ``any`` the classic pruning of weak hits found only by
    meaning (a candidate whose text matches stays, even below the text window); otherwise text is required."""
    if match != "any":
        return [(key, score) for key, score in ranking if key in texted]
    best = max(dense_similarity.values(), default=0.0)
    floor = max(VECTOR_FLOOR, VECTOR_RATIO * best)
    return [(key, score) for key, score in ranking
            if key in texted or key in graph or dense_similarity.get(key, 0.0) >= floor]


# ---- documents ---------------------------------------------------------------------------------------------------

def _document_matches(conn, fts, where, params):
    """``{uri: valid_from}`` of every item the filter lets through whose own text, or one of whose fragments,
    matches ``fts``."""
    if fts is None:
        return {}
    found = dict(conn.execute(f"""
        SELECT i.uri, i.valid_from FROM items_fts CROSS JOIN items AS i ON i.rowid = items_fts.rowid
        WHERE items_fts MATCH ? AND {where}""", (fts, *params)).fetchall())
    # Fragments are read without their documents, and each document is checked against the filter once afterwards:
    # joining every matching fragment to its document costs more than reading the fragments.
    documents = [row[0] for row in conn.execute("""
        SELECT DISTINCT c.document_uri FROM chunks_fts CROSS JOIN chunks AS c ON c.rowid = chunks_fts.rowid
        WHERE chunks_fts MATCH ?""", (fts,)) if row[0] not in found]
    found.update(tuple(row) for row in keyed(conn, "items", documents, where, params, "i.uri, i.valid_from", "i"))
    return found


def _newest(pairs, count):
    """The first ``count`` of ``[(key, valid_from)]`` newest first, ties by key, without sorting all of them."""
    if count <= 0:
        return []
    if len(pairs) > count:
        cutoff = heapq.nlargest(count, (valid_from for _, valid_from in pairs))[-1]
        pairs = [pair for pair in pairs if pair[1] >= cutoff]
    return _newest_first(pairs)[:count]


def _fts_ranks(conn, index, fts, rowids, rank):
    """``{text index rowid: rank}`` for those of ``rowids`` that match ``fts``, in one pass over the matches.

    The unary ``+`` keeps the rowid list out of the text index's plan: given the list, the index evaluates the match
    once per rowid, which costs milliseconds each for a common word; this way it is evaluated once."""
    rowids = list(rowids)
    if fts is None or not rowids:
        return {}
    return dict(conn.execute(f"""SELECT rowid, {rank} FROM {index}
                                 WHERE {index} MATCH ? AND +rowid IN (SELECT value FROM json_each(?))""",
                             (fts, json.dumps(rowids))).fetchall())


def _documents_lexical_for(conn, fts, uris):
    """``(rows by words, best fragment rows)`` as ``_recall._lexical_match`` gives them, for these uris only: a uri
    is in the first when its own text or one of its fragments matches ``fts``."""
    uris = list(dict.fromkeys(uris))
    if fts is None or not uris:
        return {}, {}
    own = {row[0]: row[1] for row in keyed(conn, "items", uris, columns="t.rowid, t.uri")}
    pieces = {row[0]: (row[1], row[2], row[3]) for row in conn.execute("""
        SELECT c.rowid, c.document_uri, c.uri, c.ordinal FROM json_each(?) AS k
        CROSS JOIN chunks AS c ON c.document_uri = k.value""", (json.dumps(uris),))}
    lexical, chunks = {}, {}
    for rowid, rank in _fts_ranks(conn, "items_fts", fts, own, "bm25(items_fts, 4.0, 1.0)").items():
        lexical[own[rowid]] = {"uri": own[rowid], "fts_rowid": rowid, "rank": rank}
    found = _fts_ranks(conn, "chunks_fts", fts, pieces, "bm25(chunks_fts)")
    for rowid in sorted(found, key=lambda rowid: (found[rowid], pieces[rowid][0], pieces[rowid][2])):
        uri, chunk_uri, _ = pieces[rowid]
        chunks.setdefault(uri, {"uri": uri, "chunk_uri": chunk_uri, "fts_rowid": rowid, "rank": found[rowid]})
    for uri, row in chunks.items():
        if uri not in lexical or row["rank"] < lexical[uri]["rank"]:
            lexical[uri] = row
    return lexical, chunks


def search_documents(conn, query, scope, kinds, valid, limit, offset, source_app, query_vector, status, match, order):
    if not query.strip() or kinds == ():
        return _answer([], 0, offset, match, order, "text",
                       "available" if query_vector is not None else status, 0)
    where, params = _filters(scope, kinds, valid, source_app)
    fts = text_query(query, match)
    window = offset + limit
    rows, trust, weights = {}, {}, {}
    lexical, lexical_chunks, dense, graph, head, texted, mode, pruned = {}, {}, {}, {}, [], set(), "text", 0
    # Every item whose text matches: their number, their dates, and whether a candidate of the head has text.
    matches = _document_matches(conn, fts, where, params)
    if order == "relevance" or match == "any":
        if fts is not None:
            lexical, lexical_chunks = _recall._lexical_match(conn, fts, where, params, DEPTH)
        dense, compatible = _recall._dense(conn, query_vector, where, params, DEPTH)
        if query_vector is not None and not compatible:
            status = "no_compatible_vectors"
        mode = "hybrid" if compatible else "text"
        seeds = rrf([list(lexical), list(dense)])
        graph = _recall._graph(conn, seeds, scope, valid, where, params, DEPTH) if compatible else {}
        ranking = rrf([list(lexical), list(dense), list(graph)], weights=[1.0, 1.0, 0.5])
        texted = {uri for uri, _ in ranking if uri in matches}
        kept = _kept(ranking, texted, {uri: similarity for uri, (_, similarity) in dense.items()}, graph, match)
        pruned = len(ranking) - len(kept)
        _weigh(conn, [uri for uri, _ in kept], valid, rows, trust, weights)
        head = sorted(((uri, score * weights[uri]) for uri, score in kept), key=lambda pair: (-pair[1], pair[0]))
    scores = dict(head)
    # Hits of the head without text (match=any only): the rest of the list is every item whose text matches.
    extra = [uri for uri, _ in head if uri not in texted]
    total = len(matches) + len(extra)
    if order == "relevance":
        page = [uri for uri, _ in head[offset:window]]
        if len(page) < limit and window > len(head) and fts is not None:
            deeper, _ = _recall._lexical_match(conn, fts, where, params, len(head) + window)
            tail = [uri for uri in deeper if uri not in scores]
            start = max(0, offset - len(head))
            page += tail[start:start + limit - len(page)]
    else:
        dated = [*matches.items(), *((uri, rows[uri]["valid_from"]) for uri in extra)]
        page = [uri for uri, _ in _newest(dated, window)[offset:window]]

    # Hits whose text matches beyond the text window of the head get their best rows by words here.
    missing = [uri for uri in page if uri in matches and uri not in lexical]
    if missing and fts is not None:
        lexical, lexical_chunks = dict(lexical), dict(lexical_chunks)
        more, more_chunks = _documents_lexical_for(conn, fts, missing)
        lexical.update(more)
        lexical_chunks.update(more_chunks)
    _weigh(conn, page, valid, rows, trust, weights)
    shown = {uri: dense[uri] for uri in dense if uri in scores}
    hits = _recall._hits(conn, [(uri, scores.get(uri, 0.0)) for uri in page], lexical, lexical_chunks, shown, graph,
                         fts, rows, trust, weights, mode, status, query_vector)
    return _answer(hits, total, offset, match, order, mode, status, pruned)


# ---- passages ----------------------------------------------------------------------------------------------------

def _same_key(text):
    """A short key of the text a passage shows, with its whitespace folded as ``_passages._same_text`` folds it, or
    None when empty: passages with the same key are one hit.

    ``" ".join(text.split())`` is that folding, several times faster than its expression; a text with no whitespace
    but single spaces inside (``isprintable`` rejects every other kind) is already folded and is kept as it is."""
    if not (text and text.isprintable() and "  " not in text and text[0] != " " and text[-1] != " "):
        text = " ".join((text or "").split())
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).digest() if text else None


#: ``{database path: {stamp: same key}}``. Folding needs the key of every matching passage, and reading every text
#: again for each query is most of its cost, so the keys are kept. A stamp names one content for good: a fragment is
#: never rewritten (a new revision of a document gives new fragment uris), and an item rewritten gets a new
#: ``recorded_from``.
_KEYS: dict[str, dict] = {}
_KEYS_LOCK = threading.Lock()
_KEYS_LIMIT = 300_000


def _keys_of(conn, stamps, table):
    """``{stamp: same key}`` for ``{stamp: rowid of table}``, reading only the texts not seen before."""
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    with _KEYS_LOCK:
        known = _KEYS.setdefault(path, {})
        found = {stamp: known[stamp] for stamp in stamps if stamp in known}
    missing = {rowid: stamp for stamp, rowid in stamps.items() if stamp not in found}
    if missing:
        fresh = {missing[rowid]: _same_key(text) for rowid, text in conn.execute(
            f"SELECT rowid, text FROM {table} WHERE rowid IN (SELECT value FROM json_each(?))",
            (json.dumps(list(missing)),))}
        with _KEYS_LOCK:
            if len(known) + len(fresh) > _KEYS_LIMIT:
                known.clear()
            known.update(fresh)
        found.update(fresh)
    return found


def _matching_units(conn, fts, where, params, ranked):
    """``{key: (rank, valid_from, ordinal, fts_rowid, same key)}`` for every passage the filter lets through whose
    text matches ``fts``: each fragment, and each item without fragments. The rank is 0 unless ``ranked``."""
    if fts is None:
        return {}
    item_rank, chunk_rank = ("bm25(items_fts, 4.0, 1.0)", "bm25(chunks_fts)") if ranked else ("0", "0")
    items = conn.execute(f"""
        SELECT i.uri, {item_rank}, i.valid_from, items_fts.rowid, i.recorded_from
        FROM items_fts CROSS JOIN items AS i ON i.rowid = items_fts.rowid
        WHERE items_fts MATCH ? AND {where} AND {_NO_FRAGMENTS}""", (fts, *params)).fetchall()
    # As in _document_matches: fragments first, then each of their documents checked against the filter once.
    pieces = conn.execute(f"""
        SELECT c.document_uri, c.uri, {chunk_rank}, c.ordinal, chunks_fts.rowid
        FROM chunks_fts CROSS JOIN chunks AS c ON c.rowid = chunks_fts.rowid
        WHERE chunks_fts MATCH ?""", (fts,)).fetchall()
    dates = dict(tuple(row) for row in keyed(conn, "items", {piece[0] for piece in pieces}, where, params,
                                             "i.uri, i.valid_from", "i"))
    pieces = [piece for piece in pieces if piece[0] in dates]
    same = _keys_of(conn, {("item", uri, stamp): rowid for uri, _, _, rowid, stamp in items}, "items")
    same.update(_keys_of(conn, {("chunk", chunk): rowid for _, chunk, _, _, rowid in pieces}, "chunks"))
    units = {(uri, ""): (rank, valid_from, -1, rowid, same[("item", uri, stamp)])
             for uri, rank, valid_from, rowid, stamp in items}
    units.update(((document, chunk), (rank, dates[document], ordinal, rowid, same[("chunk", chunk)]))
                 for document, chunk, rank, ordinal, rowid in pieces)
    return units


def _units_lexical(units, count, per_document):
    """What ``_passages._lexical_match`` answers, taken from ``units`` (ranked): the first ``count`` passages by
    rank, at most ``per_document`` fragments of each document, ties broken as there."""
    items = sorted((key for key in units if not key[1]), key=lambda key: (units[key][0], key[0]))[:count]
    chunks, taken = [], {}
    for key in sorted((key for key in units if key[1]), key=lambda key: (units[key][0], key[0], units[key][2])):
        if taken.get(key[0], 0) >= per_document:
            continue
        chunks.append(key)
        taken[key[0]] = taken.get(key[0], 0) + 1
        if len(chunks) >= count:
            break
    ranking = sorted(items + chunks, key=lambda key: (units[key][0], key))[:count]
    return {key: {"uri": key[0], "chunk_uri": key[1] or None, "fts_rowid": units[key][3], "rank": units[key][0]}
            for key in ranking}


def search_passages(conn, query, scope, kinds, valid, limit, offset, source_app, query_vector, status, match, order,
                    per_document):
    if not query.strip() or kinds == ():
        return _answer([], 0, offset, match, order, "text",
                       "available" if query_vector is not None else status, 0, granularity="passage")
    where, params = _filters(scope, kinds, valid, source_app)
    fts = text_query(query, match)
    rows, trust, weights = {}, {}, {}
    lexical, dense, head, texted, mode, pruned = {}, {}, [], set(), "text", 0
    ranked = order == "relevance" or match == "any"
    # Every matching passage is read once: the count and the place of each in the list need them all, and the
    # best of them by words are the text candidates of the head.
    units = _matching_units(conn, fts, where, params, ranked)
    if ranked:
        # As in the classic passage recall: candidates may hold twice the cap of each document.
        lexical = _units_lexical(units, DEPTH, 2 * per_document)
        dense, compatible = _passages._dense(conn, query_vector, where, params, DEPTH, 2 * per_document)
        if query_vector is not None and not compatible:
            status = "no_compatible_vectors"
        mode = "hybrid" if compatible else "text"
        ranking = rrf([list(lexical), list(dense)])
        texted = {key for key, _ in ranking if key in units}
        kept = _kept(ranking, texted, dense, {}, match)
        pruned = len(ranking) - len(kept)
        _weigh(conn, [uri for (uri, _), _ in kept], valid, rows, trust, weights)
        head = sorted(((key, score * weights[key[0]]) for key, score in kept), key=lambda pair: (-pair[1], pair[0]))
    scores = dict(head)
    extra = [key for key, _ in head if key not in units]

    # Passages of the head without text (match=any only) need their own text, date and place.
    fragments = {row["uri"]: row for row in keyed(conn, "chunks", [chunk for _, chunk in extra if chunk])}
    _weigh(conn, [uri for uri, _ in extra], valid, rows, trust, weights)
    same = {key: data[4] for key, data in units.items()}
    for uri, chunk in extra:
        same[(uri, chunk)] = _same_key(fragments[chunk]["text"] if chunk else rows[uri]["text"])
    # Passages with the same text are one group, placed where its first member is; each document lists at most
    # per_document passages, as in the classic passage recall, over the whole list.
    repeated = {text for text, count in Counter(same.values()).items() if count > 1 and text is not None}
    # Without repeated texts the length of the list is known without walking it: every passage is its own group,
    # and a document gives min(its passages, per_document) hits. Then only the start of the list is put in order.
    lazy = not repeated
    if order == "relevance":
        sequence = chain((key for key, _ in head),
                         _in_order([((units[key][0], key), key) for key in units if key not in scores], lazy))
    else:
        dated = [(key, data[1], data[2]) for key, data in units.items()]
        dated += [((uri, chunk), rows[uri]["valid_from"], fragments[chunk]["ordinal"] if chunk else -1)
                  for uri, chunk in extra]
        newest = {day: place for place, day in enumerate(sorted({day for _, day, _ in dated}, reverse=True))}
        sequence = _in_order([((newest[day], key[0], ordinal), key) for key, day, ordinal in dated], lazy)
    window = offset + limit
    listed, taken = [], {}
    if lazy:
        total = sum(min(count, per_document) for count in Counter(key[0] for key in same).values())
        for key in sequence:
            if len(listed) >= window:
                break
            if taken.get(key[0], 0) < per_document:
                taken[key[0]] = taken.get(key[0], 0) + 1
                listed.append((key, (key,)))
    else:
        sequence = list(sequence)
        shared, placed = {}, set()
        for key in sequence:
            if same[key] in repeated:
                shared.setdefault(same[key], []).append(key)
        for key in sequence:
            text = same[key]
            if text in repeated:
                if text in placed:
                    continue
                placed.add(text)
                for member in shared[text]:
                    if taken.get(member[0], 0) < per_document:
                        taken[member[0]] = taken.get(member[0], 0) + 1
                        listed.append((member, shared[text]))
                        break
            elif taken.get(key[0], 0) < per_document:
                taken[key[0]] = taken.get(key[0], 0) + 1
                listed.append((key, (key,)))
        total = len(listed)
    page = listed[offset:offset + limit]

    members = {key for _, group in page for key in group}
    rows.update((row["uri"], row) for row in keyed(conn, "items", {uri for uri, _ in members} - rows.keys()))
    fragments.update((row["uri"], row)
                     for row in keyed(conn, "chunks", {c for _, c in members if c} - fragments.keys()))
    _weigh(conn, [uri for (uri, _), _ in page], valid, rows, trust, weights)
    sources = payloads(conn, [*(rows[uri] for (uri, _), _ in page), *(fragments[c] for (_, c), _ in page if c)])
    shown = {key: dense[key] for key in dense if key in scores}
    worded = dict(lexical)
    for key, _ in page:
        if key in units and key not in worded:
            worded[key] = {"uri": key[0], "chunk_uri": key[1] or None, "fts_rowid": units[key][3]}
    hits, keys = [], []
    for key, group in page:
        cited = {"score": scores.get(group[0], 0.0),
                 "members": [(member, fragments[member[1]] if member[1] else None) for member in group]}
        hits.append(_passages._hit(conn, key, fragments[key[1]] if key[1] else None, cited, rows, sources, worded,
                                   shown, query_vector, mode, status, trust, weights))
        keys.append(key)
    _passages._worded_snippets(conn, fts, hits, keys, worded)
    return _answer(hits, total, offset, match, order, mode, status, pruned, granularity="passage")
