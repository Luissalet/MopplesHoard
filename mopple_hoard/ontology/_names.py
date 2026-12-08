"""From the names in a database to the words a person would use for them."""

from __future__ import annotations

import re
import unicodedata

#: Columns that say how a row is stored, not what it is about.
TECHNICAL = frozenset("""id uuid rowid created created_at updated updated_at deleted deleted_at modified modified_at
    inserted_at ts timestamp version revision hash sha sha256 checksum etag raw payload json data meta metadata blob
    sort_order position ordinal seq sequence""".split())
_SPLIT = re.compile(r"[^0-9a-zA-Z]+|(?<=[a-z0-9])(?=[A-Z])")
_SUFFIXES = (("ies", "y"), ("sses", "ss"), ("ches", "ch"), ("shes", "sh"), ("xes", "x"), ("s", ""))


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def words(name: str) -> list[str]:
    return [w.lower() for w in _SPLIT.split(str(name or "")) if w]


def singular(word: str) -> str:
    if len(word) <= 3 or word.endswith(("ss", "us", "is")):
        return word
    for suffix, replacement in _SUFFIXES:
        if word.endswith(suffix):
            return word[: len(word) - len(suffix)] + replacement
    return word


def table_term(table: str) -> str:
    """``order_items`` -> ``order item``."""
    parts = words(table)
    return " ".join([*parts[:-1], singular(parts[-1])]) if parts else str(table)


def column_term(column: str) -> str:
    """``customer_id`` -> ``customer``; ``due_date`` -> ``due date``."""
    parts = words(column)
    if len(parts) > 1 and parts[-1] in ("id", "uuid", "key", "fk"):
        parts = parts[:-1]
    return " ".join(parts)


def is_technical(column: str) -> bool:
    parts = words(column)
    return not parts or "_".join(parts) in TECHNICAL or (len(parts) == 1 and parts[0] in TECHNICAL)


def term_id(kind: str, name: str) -> str:
    return f"{kind}:{'-'.join(words(fold(name))) or 'unnamed'}"


def reference_target(column: str) -> str:
    """The table a column seems to point at by its name: ``customer_id`` -> ``customer``. Empty when it does not say."""
    parts = words(column)
    if len(parts) > 1 and parts[-1] in ("id", "uuid", "key", "fk"):
        return singular("_".join(parts[:-1]))
    return ""
