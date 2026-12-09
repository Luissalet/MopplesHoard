"""The rule for an importer's ``meta``: short fields to filter and sort by, never a second copy of a text.

An item's text and its fragments hold what can be read and searched; ``meta`` travels in every answer that names the
item (recall, the item page, the feed), so a long text there doubles the store and every answer. ``short_meta``
keeps a value only while each string in it is at most ``MAX_META_TEXT`` characters (strings inside lists and objects
included: a longer one is left out with its key, or from its list); ``long_values`` names, for a test or a check of
a store, the places of ``meta`` that break the rule.
"""

from __future__ import annotations

MAX_META_TEXT = 300
_DROP = object()


def _short(value):
    if isinstance(value, str):
        return value if len(value) <= MAX_META_TEXT else _DROP
    if isinstance(value, dict):
        return {key: kept for key, item in value.items() if (kept := _short(item)) is not _DROP}
    if isinstance(value, (list, tuple)):
        return [kept for item in value if (kept := _short(item)) is not _DROP]
    return value


def short_meta(meta: dict) -> dict:
    """``meta`` without the strings longer than ``MAX_META_TEXT`` (and the keys or list entries holding them)."""
    return _short(meta)


def long_values(meta, path="meta") -> list[str]:
    """The paths (``meta.key[0].key``) of the strings longer than ``MAX_META_TEXT`` in ``meta``."""
    if isinstance(meta, str):
        return [path] if len(meta) > MAX_META_TEXT else []
    if isinstance(meta, dict):
        return [found for key, item in meta.items() for found in long_values(item, f"{path}.{key}")]
    if isinstance(meta, (list, tuple)):
        return [found for number, item in enumerate(meta) for found in long_values(item, f"{path}[{number}]")]
    return []
