"""The tag vocabulary: a curated core with facets and aliases, and an open tail of whatever authors wrote."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from ._text import fold, stem, tag_form, words

_DATA = Path(__file__).resolve().parent / "_data" / "tags.json"
OPEN_FACET = "other"


class Vocabulary:
    def __init__(self, data: dict):
        self.facets: dict[str, str] = dict(data.get("facets") or {})
        self.tags: dict[str, dict] = {}
        self._alias: dict[str, str] = {}
        for tag, info in (data.get("tags") or {}).items():
            self.add(tag, info.get("facet") or OPEN_FACET, info.get("es") or "", info.get("aliases") or [])

    def add(self, tag: str, facet: str = OPEN_FACET, es: str = "", aliases=()) -> str:
        tag = tag_form(tag)
        if not tag:
            return ""
        self.tags[tag] = {"facet": facet, "es": es, "aliases": sorted({tag_form(a) for a in aliases if tag_form(a)})}
        for spelling in (tag, *self.tags[tag]["aliases"], tag_form(es)):
            if spelling:
                self._alias.setdefault(spelling, tag)
                self._alias.setdefault(stem(spelling), tag)
        return tag

    def canonical(self, tag) -> str:
        """The core tag an author's spelling stands for, or the spelling itself in tag form."""
        form = tag_form(tag)
        return self._alias.get(form) or self._alias.get(stem(form)) or form

    def facet(self, tag: str) -> str:
        return self.tags.get(tag, {}).get("facet", OPEN_FACET)

    def label(self, tag: str, lang: str = "en") -> str:
        info = self.tags.get(tag) or {}
        return (info.get("es") if lang == "es" else "") or tag

    def infer(self, *texts: str) -> list[str]:
        """Core tags named in free text, by any of their spellings (single words and hyphenated pairs)."""
        found: list[str] = []
        for text in texts:
            tokens = words(text)
            folded = fold(text)
            for i, token in enumerate(tokens):
                candidates = [token]
                if i + 1 < len(tokens):
                    candidates.append(f"{token}-{tokens[i + 1]}")
                for candidate in candidates:
                    tag = self._alias.get(candidate)
                    if tag and tag not in found:
                        found.append(tag)
            for spelling, tag in self._alias.items():
                if "-" in spelling and tag not in found and spelling.replace("-", " ") in folded:
                    found.append(tag)
        return found


@lru_cache(maxsize=1)
def vocabulary() -> Vocabulary:
    return Vocabulary(json.loads(_DATA.read_text(encoding="utf-8")))
