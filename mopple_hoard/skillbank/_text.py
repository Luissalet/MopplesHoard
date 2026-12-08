"""Text folding, tokens and slugs shared by parsing, tagging and ranking."""

from __future__ import annotations

import re
import unicodedata

_STOP = frozenset("""
a an the is are was were be been to of in on for with and or not no it this that these those i you we they my your
our their me us them do does did can could should would will how what when where which who why please help need
want make made get use using used from at as by if then than into about over some any all more most very just also
un una unos unas el la los las lo de del al en con por para y o ni que como cuando donde cual quien es son era ser
estar esta este estos estas eso esa mi tu su mis tus sus nos me te se le les hay tengo tiene quiero necesito hacer
haz hazme ayuda ayudame puedo puede sobre entre sin mas muy ya tambien algo alguna alguno cada todo toda todos
""".split())
_TOKEN = re.compile(r"[a-z0-9]+(?:[+#]+)?")
_SLUG = re.compile(r"[^a-z0-9]+")


def fold(text) -> str:
    """Lowercase without accents."""
    text = unicodedata.normalize("NFKD", str(text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def stem(token: str) -> str:
    if len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def words(text) -> list[str]:
    """Ordered content tokens: folded, without stopwords, plural-insensitive."""
    return [stem(t) for t in _TOKEN.findall(fold(text)) if len(t) > 1 and t not in _STOP]


def tokens(text) -> frozenset[str]:
    return frozenset(words(text))


def slugify(text, limit: int = 80) -> str:
    return _SLUG.sub("-", fold(text)).strip("-")[:limit].strip("-")


def tag_form(text) -> str:
    """The canonical spelling of a tag: folded, words joined with hyphens."""
    return slugify(text, 48)


def containment(a: frozenset, b: frozenset) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def jaccard(a: frozenset, b: frozenset) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)
