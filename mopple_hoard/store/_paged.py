"""Recall that can be paged: every word required or text required, newest first, an offset and an exact count.

The classic recall (``_recall`` and ``_passages``) ranks a window sized from ``limit`` and lists its best ``limit``
hits; a larger window can reorder the first ones, so it cannot be paged. This module answers when the caller names
``match``, ``order``, ``offset`` or one of the other paged options, and builds one list that does not depend on
``limit`` or ``offset``:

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
    ``phrase``: the words of the query, common ones included, one after the other within one field or fragment.
    ``substring``: every content word of three characters or more appears inside a token, in the title or text
    of the item or within one fragment (the trigram index of ``_substring``).
    A content word is a word of the query (letters and digits, as the text index splits them) that is not in
    ``STOPWORDS``, compared without case or accents. A query made only of such words keeps them all.
``order``
    ``relevance``: head, then tail. ``recent``: the same set of hits, newest first by ``order_by`` (``valid_from``
    unless named), ties by uri (and, for passages, by the fragment's place in its document).
``total``
    The exact length of that list. With ``match=any`` the hits found only by meaning or links are the ones of the
    head, so ``total`` is exact for the list but does not count every item that is somewhat similar in meaning.

``Options`` holds the rest: ``prefix`` (each word matches the start of a token), ``with_title`` (a document's title
counts as part of each of its fragments), ``meta`` (equality on top-level keys of the item's ``meta``),
``locator_prefix`` and ``locator_prefix_not`` (fragments kept or left out by the start of their locator) and
``order_by``. Hits outside the head have ``score`` 0.0: their place comes from the text index or from their date.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass
from itertools import chain

from ..hoard_link.docs.vecmath import rrf

from . import _annotate, _passages, _recall
from ._passages import _NO_FRAGMENTS
from ._query_text import MATCHES, PREFIXED, STOPWORDS, TITLED, Text, content_terms, text_query  # noqa: F401
from ._query_text import fold as _fold  # noqa: F401
from ._recall import TRUST_PRIOR, TRUST_SPAN, VECTOR_FLOOR, VECTOR_RATIO, _decay, _filters, _trust
from ._records import keyed, payloads

ORDERS = ("relevance", "recent")
#: Dates ``order: "recent"`` can sort by, besides ``meta.<key>``.
ORDER_BY = ("valid_from", "recorded_from")
#: Candidates per signal of the ranked head: the window the classic recall uses for its largest page (100).
DEPTH = 400
#: Keys of ``meta``, values per key, and locator prefixes a paged recall takes at most.
MAX_META_KEYS, MAX_VALUES = 16, 50
_META_KEY = re.compile(r"^[\w.:\- ]{1,64}$")


@dataclass(frozen=True)
class Options:
    """The paged options besides ``match``, ``order`` and ``offset``, checked."""
    prefix: bool = False
    with_title: bool = False
    meta: tuple = ()
    locator_prefix: tuple = ()
    locator_prefix_not: tuple = ()
    order_by: str = "valid_from"


OPTIONS = Options()


def _flag(value, name):
    if value is not None and type(value) is not bool:
        raise ValueError(f"{name} must be true or false")
    return bool(value)


def _meta_key(key, name):
    if not isinstance(key, str) or not _META_KEY.match(key):
        raise ValueError(f"{name} must be 1 to 64 letters, digits, spaces or _ . : -")
    return key


def _scalar(value, name):
    if isinstance(value, bool) or (isinstance(value, str) and "\x00" not in value):
        return value
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    raise ValueError(f"{name} values must be strings, numbers or booleans")


def _prefixes(value, name):
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)) or not value or len(value) > MAX_VALUES:
        raise ValueError(f"{name} must be a list of 1 to {MAX_VALUES} nonempty strings")
    if not all(isinstance(item, str) and item and "\x00" not in item for item in value):
        raise ValueError(f"{name} must be a list of 1 to {MAX_VALUES} nonempty strings")
    return tuple(dict.fromkeys(value))


def options(match, order, *, prefix=None, with_title=None, meta=None, locator_prefix=None, locator_prefix_not=None,
            order_by=None) -> Options:
    """The checked ``Options`` for a paged recall with ``match`` and ``order``; a wrong value raises ValueError."""
    prefix, with_title = _flag(prefix, "prefix"), _flag(with_title, "with_title")
    if prefix and match not in PREFIXED:
        raise ValueError("prefix applies to match " + ", ".join(PREFIXED))
    if with_title and match not in TITLED:
        raise ValueError("with_title applies to match " + ", ".join(TITLED))
    checked = ()
    if meta is not None:
        if not isinstance(meta, dict) or not meta or len(meta) > MAX_META_KEYS:
            raise ValueError(f"meta must be an object of 1 to {MAX_META_KEYS} keys")
        for key, wanted in meta.items():
            _meta_key(key, "meta keys")
            values = wanted if isinstance(wanted, (list, tuple)) else [wanted]
            if not values or len(values) > MAX_VALUES:
                raise ValueError(f"meta lists must hold 1 to {MAX_VALUES} values")
            checked += ((key, tuple(_scalar(value, "meta") for value in values)),)
    if order_by is not None:
        if not isinstance(order_by, str) or not (order_by in ORDER_BY or (
                order_by.startswith("meta.") and _META_KEY.match(order_by[5:]))):
            raise ValueError("order_by must be valid_from, recorded_from or meta.<key>")
        if order != "recent":
            raise ValueError("order_by applies to order recent")
    return Options(prefix, with_title, checked, _prefixes(locator_prefix, "locator_prefix"),
                   _prefixes(locator_prefix_not, "locator_prefix_not"), order_by or "valid_from")


def _path(key):
    return f'$."{key}"'


def _with_meta(where, params, meta):
    """``where`` with the equalities of ``meta`` on the item's ``meta`` JSON (alias ``i``)."""
    if not meta:
        return where, params
    clauses, params = [], list(params)
    for key, values in meta:
        path, alternatives = _path(key), []
        for value in values:
            if isinstance(value, bool):
                alternatives.append(f"json_type(i.meta, '{path}') = '{'true' if value else 'false'}'")
            elif isinstance(value, str):
                alternatives.append(f"json_extract(i.meta, '{path}') = ?")
                params.append(value)
            else:
                alternatives.append(f"(json_type(i.meta, '{path}') IN ('integer', 'real') "
                                    f"AND json_extract(i.meta, '{path}') = ?)")
                params.append(value)
        clauses.append("(" + " OR ".join(alternatives) + ")")
    return where + " AND " + " AND ".join(clauses), params


def _sort_sql(order_by):
    """The SQL value (alias ``i``) ``order: "recent"`` sorts by; NULL when a meta key holds no text."""
    if order_by in ORDER_BY:
        return f"i.{order_by}"
    path = _path(order_by[5:])
    return f"CASE WHEN json_type(i.meta, '{path}') = 'text' THEN json_extract(i.meta, '{path}') END"


def _sort_value(row, order_by):
    """``_sort_sql`` for an item row read whole, '' when it has none (it sorts last)."""
    if order_by in ORDER_BY:
        return row[order_by] or ""
    try:
        value = json.loads(row["meta"]).get(order_by[5:])
    except (TypeError, ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def _locator_sql(prefixes):
    return "(" + " OR ".join("substr(c.locator, 1, ?) = ?" for _ in prefixes) + ")"


def _locator_params(prefixes):
    return [value for prefix in prefixes for value in (len(prefix), prefix)]


def _tuples(conn):
    """A cursor that gives plain tuples: building a ``Row`` per match costs as much as reading it."""
    cursor = conn.cursor()
    cursor.row_factory = None
    return cursor


class _Lookup:
    """Where the words of one paged query are looked for, and what a hit must pass besides them."""

    def __init__(self, conn, text, where, params, options=OPTIONS):
        self.conn, self.text, self.where, self.params = conn, text, where, list(params)
        self.expr = text.expr
        self.items_index, self.chunks_index = text.indexes
        clauses, self.chunk_params = [], []
        if options.locator_prefix:
            clauses.append(_locator_sql(options.locator_prefix))
            self.chunk_params += _locator_params(options.locator_prefix)
        if options.locator_prefix_not:
            clauses.append("NOT " + _locator_sql(options.locator_prefix_not))
            self.chunk_params += _locator_params(options.locator_prefix_not)
        self.chunk_sql = " AND ".join(clauses)
        self.chunk_and = f" AND {self.chunk_sql}" if clauses else ""
        self.chunk_where = f" WHERE {self.chunk_sql}" if clauses else ""
        # With locator_prefix only the fragments named count: the own text of an item has no locator.
        self.own = not options.locator_prefix
        self.with_title = options.with_title and bool(text.parts)
        self.sort = _sort_sql(options.order_by)
        self.order_by = options.order_by
        self.plain = not text.substring and not clauses and not self.with_title
        self.snippet_expr = " OR ".join(text.parts) if self.with_title else self.expr
        self._titled = None

    @classmethod
    def of(cls, conn, fts, where, params):
        return cls(conn, Text.of_expression(fts), where, params)

    def titled(self):
        """``[(document uri, fragment uri, fragment rowid, ordinal, rank)]`` of the fragments that match together
        with the title of their document (``with_title``), for the documents the filter lets through.

        For each document whose title holds some of the parts of the query, the parts each of its fragments holds
        are read (one text index query per part, never one per combination of parts), and a fragment matches when
        it and the title hold them all between them. These fragments have rank 0: they come after the fragments
        the text index ranks."""
        if self._titled is not None:
            return self._titled
        self._titled = []
        if not self.with_title:
            return self._titled
        conn, index, parts = self.conn, self.items_index, self.text.parts
        everything = set(range(len(parts)))
        held = {}
        for number, part in enumerate(parts):
            for (uri,) in conn.execute(f"""
                    SELECT i.uri FROM {index} CROSS JOIN items AS i ON i.rowid = {index}.rowid
                    WHERE {index} MATCH ? AND {self.where}
                      AND EXISTS (SELECT 1 FROM chunks AS own WHERE own.document_uri = i.uri)""",
                                   ("{title} : (" + part + ")", *self.params)):
                held.setdefault(uri, set()).add(number)
        if not held:
            return self._titled
        documents = json.dumps(sorted(held))
        # Documents whose title holds every part: all of their fragments.
        whole = json.dumps(sorted(uri for uri, numbers in held.items() if numbers == everything))
        fragments = {row[2]: tuple(row) for row in conn.execute(f"""
            SELECT c.document_uri, c.uri, c.rowid, c.ordinal, 0.0 FROM json_each(?) AS k
            CROSS JOIN chunks AS c ON c.document_uri = k.value{self.chunk_where}""", (whole, *self.chunk_params))}
        chunks, holds = self.chunks_index, {}
        for number, part in enumerate(parts):
            if all(number in numbers for numbers in held.values()):
                continue                                 # every title holds it: no fragment needs it
            for row in conn.execute(f"""
                    SELECT c.document_uri, c.uri, c.rowid, c.ordinal, 0.0
                    FROM {chunks} CROSS JOIN chunks AS c ON c.rowid = {chunks}.rowid
                    WHERE {chunks} MATCH ? AND +c.document_uri IN (SELECT value FROM json_each(?)){self.chunk_and}""",
                                   (part, documents, *self.chunk_params)):
                holds.setdefault(row[2], (tuple(row), set()))[1].add(number)
        for rowid, (row, numbers) in holds.items():
            if rowid not in fragments and numbers | held[row[0]] == everything:
                fragments[rowid] = row
        self._titled = sorted(fragments.values(), key=lambda row: (row[0], row[3]))
        return self._titled

    def fragment_rows(self, ranked):
        """``[(document uri, fragment uri, rank, ordinal, fragment rowid)]`` of every fragment that matches (with
        the title of its document, under ``with_title``), any document; rank 0 unless ``ranked``."""
        index = self.chunks_index
        rank = f"bm25({index})" if ranked else "0"
        rows = _tuples(self.conn).execute(f"""
            SELECT c.document_uri, c.uri, {rank}, c.ordinal, {index}.rowid
            FROM {index} CROSS JOIN chunks AS c ON c.rowid = {index}.rowid
            WHERE {index} MATCH ?{self.chunk_and}""", (self.expr, *self.chunk_params)).fetchall()
        if self.with_title:
            known = {row[4] for row in rows}
            rows += [(document, chunk, rank_ if ranked else 0, ordinal, rowid)
                     for document, chunk, rowid, ordinal, rank_ in self.titled() if rowid not in known]
        return rows

    def fragment_documents(self):
        """The documents (any) one of whose fragments matches."""
        if self.with_title:
            return list(dict.fromkeys(row[0] for row in self.fragment_rows(False)))
        index = self.chunks_index
        return [row[0] for row in self.conn.execute(f"""
            SELECT DISTINCT c.document_uri FROM {index} CROSS JOIN chunks AS c ON c.rowid = {index}.rowid
            WHERE {index} MATCH ?{self.chunk_and}""", (self.expr, *self.chunk_params))]

    def passing_fragments(self, uris):
        """Those of the fragment ``uris`` the locator options let through."""
        if not self.chunk_sql:
            return set(uris)
        return {row[0] for row in keyed(self.conn, "chunks", uris, self.chunk_sql, self.chunk_params, "c.uri", "c")}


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
    """``[(key, date)]`` newest first, ties by key."""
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


def _snippets(conn, index, column, expr, rowids, tokens):
    """``{rowid: snippet}`` of a text index for the given rows."""
    found = {}
    for begin in range(0, len(rowids), 500):
        part = rowids[begin:begin + 500]
        found.update(conn.execute(f"""
            SELECT rowid, snippet({index}, {column}, '', '', ' … ', {tokens}) FROM {index}
            WHERE {index} MATCH ? AND rowid IN ({','.join('?' * len(part))})
        """, (expr, *part)).fetchall())
    return found


#: A trigram is one character wide: a snippet of the trigram index needs more of them than of words.
_TRIGRAM_SNIPPET = 64


# ---- documents ---------------------------------------------------------------------------------------------------

def _document_matches(lk):
    """``{uri: date to sort by}`` of every item the filter lets through whose own text, or one of whose fragments,
    matches."""
    if lk.expr is None:
        return {}
    conn, index = lk.conn, lk.items_index
    found = {}
    if lk.own:
        found = dict(conn.execute(f"""
            SELECT i.uri, {lk.sort} FROM {index} CROSS JOIN items AS i ON i.rowid = {index}.rowid
            WHERE {index} MATCH ? AND {lk.where}""", (lk.expr, *lk.params)).fetchall())
    # Fragments are read without their documents, and each document is checked against the filter once afterwards:
    # joining every matching fragment to its document costs more than reading the fragments.
    documents = [uri for uri in lk.fragment_documents() if uri not in found]
    found.update(tuple(row) for row in keyed(conn, "items", documents, lk.where, lk.params, f"i.uri, {lk.sort}", "i"))
    return found


def _scan_documents(lk, count):
    """``(matches, lexical, best fragments, labels)`` of a ranked query, reading the text indexes once.

    ``matches`` is what ``_document_matches`` answers and the next two what ``_lexical_documents`` answers for
    ``count``; ``labels`` is ``{uri: (origin app, kind)}`` of every match, which the facets count. Asking for the
    whole set and for its best rows separately reads every match of a common word twice."""
    if lk.expr is None:
        return {}, {}, {}, {}
    conn, index = lk.conn, lk.items_index
    matches, labels, own = {}, {}, {}
    if lk.own:
        for uri, day, rowid, rank, app, kind in _tuples(conn).execute(f"""
                SELECT i.uri, {lk.sort}, {index}.rowid, bm25({index}, 4.0, 1.0), i.origin_app, i.kind
                FROM {index} CROSS JOIN items AS i ON i.rowid = {index}.rowid
                WHERE {index} MATCH ? AND {lk.where}""", (lk.expr, *lk.params)):
            matches[uri], labels[uri], own[uri] = day, (app, kind), (rank, rowid)
    best = {}
    for document, chunk, rank, ordinal, rowid in lk.fragment_rows(True):
        place = (rank, ordinal)
        if document not in best or place < best[document][0]:
            best[document] = (place, chunk, rowid)
    for uri, day, app, kind in keyed(conn, "items", [uri for uri in best if uri not in matches], lk.where, lk.params,
                                     f"i.uri, {lk.sort}, i.origin_app, i.kind", "i"):
        matches[uri], labels[uri] = day, (app, kind)
    items = {uri: {"uri": uri, "fts_rowid": own[uri][1], "rank": own[uri][0]}
             for uri in heapq.nsmallest(count, own, key=lambda uri: (own[uri][0], uri))}
    chunks = {uri: {"uri": uri, "chunk_uri": best[uri][1], "fts_rowid": best[uri][2], "rank": best[uri][0][0]}
              for uri in heapq.nsmallest(count, (uri for uri in best if uri in matches),
                                         key=lambda uri: (best[uri][0][0], uri))}
    return (matches, *_merge_lexical(items, chunks, count), labels)


def _label_counts(labels, names):
    """``_annotate.facet_counts`` for labels already read."""
    counts = {name: {} for name in names}
    for label, count in Counter(labels).items():
        if label[1] != "history":
            for name, value in zip(_annotate.FACETS, label):
                if name in counts:
                    counts[name][value] = counts[name].get(value, 0) + count
    return {name: dict(sorted(counts[name].items(), key=lambda pair: (-pair[1], pair[0]))) for name in names}


def _newest(pairs, count):
    """The first ``count`` of ``[(key, date)]`` newest first, ties by key, without sorting all of them."""
    if count <= 0:
        return []
    if len(pairs) > count:
        cutoff = heapq.nlargest(count, (day for _, day in pairs))[-1]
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


def _merge_lexical(items, chunks, count):
    lexical = dict(items)
    for uri, row in chunks.items():
        if uri not in lexical or row["rank"] < lexical[uri]["rank"]:
            lexical[uri] = row
    ranking = sorted(lexical, key=lambda uri: (lexical[uri]["rank"], uri))[:count]
    return {uri: lexical[uri] for uri in ranking}, chunks


def _lexical_documents(lk, count):
    """``_recall._lexical_match`` for this lookup: ``(best rows by words, best fragment row of each document)``,
    the first ``count`` documents by their best rank, of their own text or of any of their fragments, then uri."""
    if lk.plain:
        return _recall._lexical_match(lk.conn, lk.expr, lk.where, lk.params, count)
    conn, index = lk.conn, lk.items_index
    items = {}
    if lk.own:
        items = _recall._unique_hits(conn.execute(f"""
            SELECT i.uri, {index}.rowid AS fts_rowid, bm25({index}, 4.0, 1.0) AS rank
            FROM {index} CROSS JOIN items AS i ON i.rowid = {index}.rowid
            WHERE {index} MATCH ? AND {lk.where}
            ORDER BY rank, i.uri LIMIT ?""", (lk.expr, *lk.params, count)), count)
    pieces = lk.fragment_rows(True)
    allowed = {row[0] for row in keyed(conn, "items", {piece[0] for piece in pieces}, lk.where, lk.params,
                                       "i.uri", "i")}
    chunks = {}
    for document, chunk, rank, _, rowid in sorted((piece for piece in pieces if piece[0] in allowed),
                                                  key=lambda piece: (piece[2], piece[0], piece[3])):
        if document not in chunks:
            chunks[document] = {"uri": document, "chunk_uri": chunk, "fts_rowid": rowid, "rank": rank}
            if len(chunks) >= count:
                break
    return _merge_lexical(items, chunks, count)


def _documents_lexical_for(lk, uris):
    """``(rows by words, best fragment rows)`` as ``_lexical_documents`` gives them, for these uris only: a uri
    is in the first when its own text or one of its fragments matches."""
    uris = list(dict.fromkeys(uris))
    if lk.expr is None or not uris:
        return {}, {}
    conn, items_index, chunks_index = lk.conn, lk.items_index, lk.chunks_index
    own = {row[0]: row[1] for row in keyed(conn, "items", uris, columns="t.rowid, t.uri")} if lk.own else {}
    pieces = {row[0]: (row[1], row[2], row[3]) for row in conn.execute(f"""
        SELECT c.rowid, c.document_uri, c.uri, c.ordinal FROM json_each(?) AS k
        CROSS JOIN chunks AS c ON c.document_uri = k.value{lk.chunk_where}""", (json.dumps(uris), *lk.chunk_params))}
    lexical, chunks = {}, {}
    for rowid, rank in _fts_ranks(conn, items_index, lk.expr, own, f"bm25({items_index}, 4.0, 1.0)").items():
        lexical[own[rowid]] = {"uri": own[rowid], "fts_rowid": rowid, "rank": rank}
    found = _fts_ranks(conn, chunks_index, lk.expr, pieces, f"bm25({chunks_index})")
    if lk.with_title:
        for _, _, rowid, _, rank in lk.titled():
            if rowid in pieces and rowid not in found:
                found[rowid] = rank
    for rowid in sorted(found, key=lambda rowid: (found[rowid], pieces[rowid][0], pieces[rowid][2])):
        uri, chunk_uri, _ = pieces[rowid]
        chunks.setdefault(uri, {"uri": uri, "chunk_uri": chunk_uri, "fts_rowid": rowid, "rank": found[rowid]})
    return _merge_lexical(lexical, chunks, len(uris))


def _dense_documents(lk, dense):
    """The hits by meaning whose cited passage the locator options let through."""
    if not lk.chunk_sql:
        return dense
    passing = lk.passing_fragments({chunk for chunk, _ in dense.values() if chunk})
    return {uri: found for uri, found in dense.items() if (found[0] in passing if found[0] else lk.own)}


def _document_snippets(lk, hits, page, lexical, lexical_chunks, shown):
    """Snippets of the trigram index for the hits whose cited text was found by words (``_recall._hits`` reads the
    word index, where a substring does not match)."""
    if not lk.text.substring or lk.expr is None:
        return
    lexical_place = {uri: place for place, uri in enumerate(lexical)}
    dense_place = {uri: place for place, uri in enumerate(shown)}
    rows = {True: [], False: []}
    for hit, uri in zip(hits, page):
        if uri not in lexical:
            continue
        cited = _recall._cited(uri, lexical, lexical_chunks, shown, lexical_place, dense_place)
        if uri in lexical_chunks:
            if cited == lexical_chunks[uri]["chunk_uri"]:
                rows[True].append((hit, lexical_chunks[uri]["fts_rowid"]))
        elif cited is None:
            rows[False].append((hit, lexical[uri]["fts_rowid"]))
    for fragment, index, column in ((True, lk.chunks_index, 0), (False, lk.items_index, -1)):
        found = _snippets(lk.conn, index, column, lk.snippet_expr, [rowid for _, rowid in rows[fragment]],
                          _TRIGRAM_SNIPPET)
        for hit, rowid in rows[fragment]:
            hit["snippet"] = found.get(rowid) or hit["snippet"]


def search_documents(conn, query, scope, kinds, valid, limit, offset, source_app, query_vector, status, match, order,
                     options=OPTIONS, text=None, facets=()):
    text = Text(query, match, options.prefix) if text is None else text
    terms = text.terms()
    if not query.strip() or kinds == ():
        return _answer([], 0, offset, match, order, "text",
                       "available" if query_vector is not None else status, 0, terms=terms, total_text=0, total_similar=0)
    where, params = _filters(scope, kinds, valid, source_app)
    where, params = _with_meta(where, params, options.meta)
    lk = _Lookup(conn, text, where, params, options)
    window = offset + limit
    rows, trust, weights = {}, {}, {}
    lexical, lexical_chunks, dense, graph, head, texted, mode, pruned = {}, {}, {}, {}, [], set(), "text", 0
    # Every item whose text matches: their number, their dates, and whether a candidate of the head has text.
    ranked, labels = order == "relevance" or match == "any", None
    if not ranked:
        matches = _document_matches(lk)
    else:
        matches, lexical, lexical_chunks, labels = _scan_documents(lk, DEPTH)
        dense, compatible = _recall._dense(conn, query_vector, where, params, DEPTH)
        dense = _dense_documents(lk, dense)
        if query_vector is not None and not compatible:
            status = "no_compatible_vectors"
        mode = "hybrid" if compatible else "text"
        seeds = rrf([list(lexical), list(dense)])
        # A hit by a link cites no passage: with locator_prefix every hit must cite one that passes.
        graph = _recall._graph(conn, seeds, scope, valid, where, params, DEPTH) if compatible and lk.own else {}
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
        if len(page) < limit and window > len(head) and lk.expr is not None:
            deeper, _ = _lexical_documents(lk, len(head) + window)
            tail = [uri for uri in deeper if uri not in scores]
            start = max(0, offset - len(head))
            page += tail[start:start + limit - len(page)]
    else:
        dated = [*((uri, day or "") for uri, day in matches.items()),
                 *((uri, _sort_value(rows[uri], lk.order_by)) for uri in extra)]
        page = [uri for uri, _ in _newest(dated, window)[offset:window]]

    # Hits whose text matches beyond the text window of the head get their best rows by words here.
    missing = [uri for uri in page if uri in matches and uri not in lexical]
    if missing and lk.expr is not None:
        lexical, lexical_chunks = dict(lexical), dict(lexical_chunks)
        more, more_chunks = _documents_lexical_for(lk, missing)
        lexical.update(more)
        lexical_chunks.update(more_chunks)
    _weigh(conn, page, valid, rows, trust, weights)
    shown = {uri: dense[uri] for uri in dense if uri in scores}
    hits = _recall._hits(conn, [(uri, scores.get(uri, 0.0)) for uri in page], lexical, lexical_chunks, shown, graph,
                         lk.snippet_expr, rows, trust, weights, mode, status, query_vector)
    _document_snippets(lk, hits, page, lexical, lexical_chunks, shown)
    extra_facets = {}
    if facets and labels is not None:
        extra_facets["facets"] = _label_counts(
            [*labels.values(), *((rows[uri]["origin_app"], rows[uri]["kind"]) for uri in extra)], facets)
    elif facets:
        extra_facets["facets"] = _annotate.facet_counts(conn, dict.fromkeys([*matches, *extra], 1), facets)
    return _answer(hits, total, offset, match, order, mode, status, pruned, terms=terms,
                   total_text=len(matches), total_similar=len(extra), **extra_facets)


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
    """``{key: (rank, date to sort by, ordinal, rowid, same key)}`` for every passage the filter lets through whose
    text matches: each fragment, and each item without fragments. The rank is 0 unless ``ranked``.

    ``fts`` is a ``_Lookup`` (which then holds the filter) or a text index query on the word indexes."""
    lk = fts if isinstance(fts, _Lookup) else _Lookup.of(conn, fts, where, params)
    if lk.expr is None:
        return {}
    index = lk.items_index
    item_rank = f"bm25({index}, 4.0, 1.0)" if ranked else "0"
    items = conn.execute(f"""
        SELECT i.uri, {item_rank}, {lk.sort}, {index}.rowid, i.recorded_from
        FROM {index} CROSS JOIN items AS i ON i.rowid = {index}.rowid
        WHERE {index} MATCH ? AND {lk.where} AND {_NO_FRAGMENTS}""", (lk.expr, *lk.params)).fetchall() if lk.own else []
    # As in _document_matches: fragments first, then each of their documents checked against the filter once.
    pieces = lk.fragment_rows(ranked)
    dates = {uri: day or "" for uri, day in keyed(conn, "items", {piece[0] for piece in pieces}, lk.where, lk.params,
                                                   f"i.uri, {lk.sort}", "i")}
    pieces = [piece for piece in pieces if piece[0] in dates]
    same = _keys_of(conn, {("item", uri, stamp): rowid for uri, _, _, rowid, stamp in items}, "items")
    same.update(_keys_of(conn, {("chunk", chunk): rowid for _, chunk, _, _, rowid in pieces}, "chunks"))
    units = {(uri, ""): (rank, day or "", -1, rowid, same[("item", uri, stamp)])
             for uri, rank, day, rowid, stamp in items}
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


def _dense_passages(lk, dense):
    """The passages found by meaning that the locator options let through."""
    if not lk.chunk_sql:
        return dense
    passing = lk.passing_fragments({chunk for _, chunk in dense if chunk})
    return {key: similarity for key, similarity in dense.items()
            if (key[1] in passing if key[1] else lk.own)}


def _worded_snippets(lk, hits, keys, worded):
    """Give each hit found by words the snippet of its passage around those words."""
    if not lk.text.substring:
        _passages._worded_snippets(lk.conn, lk.snippet_expr, hits, keys, worded)
        return
    if lk.expr is None:
        return
    pairs = [(hit, worded[key]) for hit, key in zip(hits, keys) if key in worded]
    for index, column, fragment in ((lk.chunks_index, 0, True), (lk.items_index, -1, False)):
        own = [(hit, row) for hit, row in pairs if bool(row["chunk_uri"]) == fragment]
        found = _snippets(lk.conn, index, column, lk.snippet_expr, [row["fts_rowid"] for _, row in own],
                          _TRIGRAM_SNIPPET)
        for hit, row in own:
            hit["snippet"] = found.get(row["fts_rowid"]) or hit["snippet"]


def search_passages(conn, query, scope, kinds, valid, limit, offset, source_app, query_vector, status, match, order,
                    per_document, options=OPTIONS, text=None, facets=()):
    text = Text(query, match, options.prefix) if text is None else text
    terms = text.terms()
    if not query.strip() or kinds == ():
        return _answer([], 0, offset, match, order, "text",
                       "available" if query_vector is not None else status, 0, granularity="passage", terms=terms)
    where, params = _filters(scope, kinds, valid, source_app)
    where, params = _with_meta(where, params, options.meta)
    lk = _Lookup(conn, text, where, params, options)
    rows, trust, weights = {}, {}, {}
    lexical, dense, head, texted, mode, pruned = {}, {}, [], set(), "text", 0
    ranked = order == "relevance" or match == "any"
    # Every matching passage is read once: the count and the place of each in the list need them all, and the
    # best of them by words are the text candidates of the head.
    units = _matching_units(conn, lk, where, params, ranked)
    if ranked:
        # As in the classic passage recall: candidates may hold twice the cap of each document.
        lexical = _units_lexical(units, DEPTH, 2 * per_document)
        dense, compatible = _passages._dense(conn, query_vector, where, params, DEPTH, 2 * per_document)
        dense = _dense_passages(lk, dense)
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
    repeated = {key for key, count in Counter(same.values()).items() if count > 1 and key is not None}
    # Without repeated texts the length of the list is known without walking it: every passage is its own group,
    # and a document gives min(its passages, per_document) hits. Then only the start of the list is put in order.
    lazy = not repeated
    if order == "relevance":
        sequence = chain((key for key, _ in head),
                         _in_order([((units[key][0], key), key) for key in units if key not in scores], lazy))
    else:
        dated = [(key, data[1], data[2]) for key, data in units.items()]
        dated += [((uri, chunk), _sort_value(rows[uri], lk.order_by), fragments[chunk]["ordinal"] if chunk else -1)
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
            folded = same[key]
            if folded in repeated:
                if folded in placed:
                    continue
                placed.add(folded)
                for member in shared[folded]:
                    if taken.get(member[0], 0) < per_document:
                        taken[member[0]] = taken.get(member[0], 0) + 1
                        listed.append((member, shared[folded]))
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
    _worded_snippets(lk, hits, keys, worded)
    extra_facets = {}
    if facets:
        # The whole list counts per document: min(passages, per_document) without repeated texts, else as listed.
        weights = ({uri: min(count, per_document) for uri, count in Counter(key[0] for key in same).items()} if lazy
                   else dict(Counter(key[0] for key, _ in listed)))
        extra_facets["facets"] = _annotate.facet_counts(conn, weights, facets)
    return _answer(hits, total, offset, match, order, mode, status, pruned, granularity="passage", terms=terms,
                   **extra_facets)
