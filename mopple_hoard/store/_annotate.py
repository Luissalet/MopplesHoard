"""Two opt-in additions to a recall answer: counts of the whole result by facet, and the words each hit matched.

``facet_counts`` aggregates the set the paged recall counts in ``total`` (every matching item, or every listed
passage) by ``origin_app`` and ``kind`` in one query over the items: ``{facet: {value: count}}``, whose counts add up
to ``total``. A passage counts for its document's app and kind.

``matched`` names, for each hit, the words of the query found in the text the hit cites (its fragment, or the item's
title and text; with ``with_title`` the document's title too) and the words of that text they matched: as whole
words, as the start of a word (``prefix``) or inside a word (``substring``), compared without case or accents the way
the text indexes compare them. A hit found only by meaning or by a link matches none.
"""

from __future__ import annotations

import json

from ._query_text import fold
from ._recall import _TERMS

FACETS = ("origin_app", "kind")
#: Words of the cited text listed per hit at most (the distinct forms, in the order they appear).
MAX_WORDS = 12


def check_facets(value) -> tuple:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)) or not value or not all(name in FACETS for name in value):
        raise ValueError("facets must be a nonempty list of: " + ", ".join(FACETS))
    return tuple(dict.fromkeys(value))


def facet_counts(conn, weights: dict, names) -> dict:
    """``{facet: {value: count}}`` for ``{item uri: how many hits it stands for}``, most first then by value."""
    out = {name: {} for name in names}
    if not names:
        return out
    if weights:
        rows = conn.execute("""
            SELECT i.origin_app, i.kind, SUM(k.value) FROM json_each(?) AS k
            CROSS JOIN items AS i ON i.uri = k.key GROUP BY 1, 2""", (json.dumps(weights),)).fetchall()
        for app, kind, count in rows:
            for name, value in (("origin_app", app), ("kind", kind)):
                if name in out:
                    out[name][value] = out[name].get(value, 0) + count
    return {name: dict(sorted(found.items(), key=lambda pair: (-pair[1], pair[0]))) for name, found in out.items()}


def _matcher(text):
    """``[(query word, folded, how)]`` with how ``word``, ``prefix`` or ``inside``."""
    how = "inside" if text.substring else None
    prefixed = set(text.prefixed)
    return [(word, fold(word), how or ("prefix" if word in prefixed else "word")) for word in dict.fromkeys(text.used)]


def _found(body, matcher):
    terms, forms = [], []
    tokens = list(dict.fromkeys(_TERMS.findall(body)))
    folded = [(token, fold(token)) for token in tokens]
    for word, key, how in matcher:
        hit = False
        for token, low in folded:
            if low == key or (how == "prefix" and low.startswith(key)) or (how == "inside" and key in low):
                hit = True
                if token not in forms and len(forms) < MAX_WORDS:
                    forms.append(token)
        if hit:
            terms.append(word)
    return terms, forms


def matched(conn, hits, text, *, with_title=False) -> None:
    """Add ``matched_terms`` and ``matched_words`` to each hit (two reads for the whole page)."""
    matcher = _matcher(text)
    for hit in hits:
        hit["matched_terms"], hit["matched_words"] = [], []
    if not matcher or not hits:
        return
    signals = lambda hit: {s.get("signal") for s in hit.get("why", {}).get("signals", [])}  # noqa: E731
    worded = [hit for hit in hits if "text" in signals(hit)]
    items = {row[0]: row for row in conn.execute(
        "SELECT i.uri, i.title, i.text FROM json_each(?) AS k CROSS JOIN items AS i ON i.uri = k.value",
        (json.dumps(sorted({hit["uri"] for hit in worded})),))}
    pairs = sorted({(hit["uri"], hit["locator"]) for hit in worded if hit.get("locator")})
    fragments = {(row[0], row[1]): row[2] for row in conn.execute("""
        SELECT c.document_uri, c.locator, c.text FROM json_each(?) AS k
        CROSS JOIN chunks AS c ON c.document_uri = json_extract(k.value, '$[0]')
                              AND c.locator = json_extract(k.value, '$[1]')""", (json.dumps(pairs),))}
    for hit in worded:
        item = items.get(hit["uri"])
        if item is None:
            continue
        if hit.get("locator") and (hit["uri"], hit["locator"]) in fragments:
            body = fragments[(hit["uri"], hit["locator"])] + ("\n" + (item[1] or "") if with_title else "")
        else:
            body = f"{item[1] or ''}\n{item[2] or ''}"
        hit["matched_terms"], hit["matched_words"] = _found(body, matcher)
