"""The words of a paged query: which of them count, and the text index expression each ``match`` looks them up with.

``any``, ``all`` and ``text`` look words up as whole tokens in the word indexes (``items_fts``, ``chunks_fts``);
``phrase`` looks for the words of the query one after the other; ``substring`` looks each content word up inside
any token, in the trigram indexes (``items_tri``, ``chunks_tri``, see ``_substring``). ``prefix`` makes every word
of ``all``, ``text`` and ``phrase`` match the start of a token (``word*``).
"""

from __future__ import annotations

import unicodedata

from ._recall import _TERMS

MATCHES = ("any", "all", "text", "phrase", "substring")
#: The matches ``prefix`` applies to and the ones ``with_title`` applies to.
PREFIXED = ("all", "text", "phrase")
TITLED = ("all", "phrase", "substring")
#: A trigram index finds nothing shorter than three characters.
SUBSTRING_MIN = 3
#: With ``prefix``, words shorter than this are matched whole.
PREFIX_MIN = 3
#: Words that do not count as content for ``all``, ``text`` and ``substring``, folded (no case, no accents).
STOPWORDS = frozenset("""
    a an and are as at be but by for from has have he her his i if in into is it its me my no not of on or our she so
    than that the their them then there these they this to was we were what when where which who why will with you
    your al algo como con de del el ella ellas ellos en era es esa ese eso esta este esto fue ha han hay la las le
    les lo los mas me mi mis muy nos o para pero por que se sin sobre su sus te tu un una unas uno unos y ya yo
""".split())
WORD_INDEXES = ("items_fts", "chunks_fts")
TRIGRAM_INDEXES = ("items_tri", "chunks_tri")


def fold(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c)).casefold()


def words(query: str) -> list[str]:
    """The words of ``query`` as the text index splits them, once each, at most 64."""
    return list(dict.fromkeys(_TERMS.findall(query)))[:64]


def content_terms(query: str) -> list[str]:
    """The content words of ``query``, in order and once each; all its words when none is a content word."""
    terms = words(query)
    return [term for term in terms if fold(term) not in STOPWORDS] or terms


class Text:
    """What one paged query looks for.

    ``expr`` is the text index query (None when there is nothing to look for), ``parts`` its terms one by one (the
    whole phrase is one part), ``indexes`` the item and fragment indexes it runs on, and ``used``, ``dropped`` and
    ``too_short`` the words that were looked for, left out as common words, and left out as shorter than a substring
    can be (``substring`` only)."""

    def __init__(self, query: str, match: str = "any", prefix: bool = False):
        self.match, self.prefix = match, prefix
        self.indexes = TRIGRAM_INDEXES if match == "substring" else WORD_INDEXES
        found = words(query)
        self.dropped, self.too_short = [], []
        if match == "any":
            self.used = found
        elif match == "phrase":
            # Every word, in order and repeated as written: a phrase keeps its common words.
            self.used = _TERMS.findall(query)[:64]
        else:
            self.used = content_terms(query)
            self.dropped = [word for word in found if word not in self.used]
        if match == "substring":
            self.too_short = [word for word in self.used if len(word) < SUBSTRING_MIN]
            self.used = [word for word in self.used if len(word) >= SUBSTRING_MIN]
            if self.too_short and not self.used:
                raise ValueError(f"match=substring needs a word of at least {SUBSTRING_MIN} characters")
        # A short prefix stands for thousands of words that the index merges one by one (seconds to minutes on a
        # large store): words shorter than PREFIX_MIN are matched whole.
        self.prefixed = [word for word in self.used if len(word) >= PREFIX_MIN] if prefix else []

        def star(word):
            return "*" if prefix and len(word) >= PREFIX_MIN else ""

        if not self.used:
            self.parts = []
        elif match == "phrase":
            self.parts = [" + ".join(f'"{word}"{star(word)}' for word in self.used) if self.prefixed
                          else '"' + " ".join(self.used) + '"']
        else:
            self.parts = [f'"{word}"{star(word)}' for word in self.used]
        joiner = " OR " if match in ("any", "text") else " AND "
        self.expr = joiner.join(self.parts) or None

    @classmethod
    def of_expression(cls, expr: str | None) -> "Text":
        """A text that runs a ready text index query on the word indexes."""
        text = cls("", "any")
        text.expr, text.parts = expr, [expr] if expr else []
        return text

    @property
    def substring(self) -> bool:
        return self.indexes == TRIGRAM_INDEXES

    def terms(self) -> dict:
        out = {"used": list(self.used), "dropped": list(self.dropped), "too_short": list(self.too_short)}
        if self.prefix:
            out["prefixed"] = list(self.prefixed)
        return out


def text_query(query: str, match: str) -> str | None:
    """The text index query for ``match`` (without prefixes), or None when the query has no words."""
    return Text(query, match).expr
