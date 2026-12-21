"""The names the memory knows, and where they appear in a text.

A name belongs to a *known thing*: a person, a place, an object, a project... that may have an address in several apps
(a contact, an entity of the vault, a character). Items that share a name (or an alias of several words) in compatible
scopes are one thing. Titles of other items count too when they are long enough to be a name of their own.
"""

from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
from collections import defaultdict

from ..hoard_link.fam_related import STOPWORDS

#: Kinds whose title is the name of something, the one that names the thing best first.
NAMED = ("entity", "person", "people", "contact", "character", "company", "organization", "place", "location", "thing", "object",
         "product", "project", "world", "event", "concept")
#: Kinds that are records of the memory itself, or whose title says nothing (a subject line, a turn of a chat).
SILENT = ("brain-record", "migration-record", "migration", "history", "refresh-status", "vault-trash-file", "message", "turn",
          "session", "chunk", "skill", "case", "email", "thread", "expense", "claim", "fact", "log")
MAX_TITLES = 20_000
FRESH_S = 20.0
WORD = re.compile(r"[^\W_]+", re.UNICODE)
_GAP = re.compile(r"[\s\-'’.·,&/]{0,3}")


def fold(text) -> str:
    raw = unicodedata.normalize("NFKD", str(text or "").lower())
    return "".join(ch for ch in raw if not unicodedata.combining(ch))


def key_of(name) -> tuple[str, ...]:
    return tuple(fold(m.group()) for m in WORD.finditer(str(name or "")))


def _aliases(meta):
    try:
        meta = json.loads(meta or "{}")
        found = meta.get("aliases")
        if found is None and isinstance(meta.get("row"), dict):
            found = meta["row"].get("aliases")
        found = json.loads(found) if isinstance(found, str) else found
        return [str(a) for a in found or [] if isinstance(a, str) and a.strip()]
    except (ValueError, AttributeError):
        return []


class Names:
    """The index of one store, read again when the store has changed (looked at every :data:`FRESH_S` seconds)."""

    def __init__(self, store):
        self.store, self._lock = store, threading.Lock()
        self._mark, self._looked = None, 0.0
        self.things: list[dict] = []
        self.of_uri: dict[str, int] = {}
        self._first: dict[str, list] = {}

    def refresh(self, force=False):
        with self._lock:
            now = time.monotonic()
            if not force and self._mark is not None and now - self._looked < FRESH_S:
                return self
            with self.store._transaction() as conn:
                mark = tuple(conn.execute("SELECT count(*), max(rowid), max(recorded_from) FROM items").fetchone())
                if mark != self._mark:
                    self._build(conn)
            self._mark, self._looked = mark, now
        return self

    def _build(self, conn):
        marks = ", ".join(f"'{k}'" for k in NAMED)
        named = conn.execute(f"""SELECT uri, kind, title, origin_app, meta, sphere, project, world FROM items
                                 WHERE kind IN ({marks}) AND silenced_at IS NULL AND title != ''""").fetchall()
        marks = ", ".join(f"'{k}'" for k in (*NAMED, *SILENT))
        titled = conn.execute(f"""SELECT uri, kind, title, origin_app, NULL AS meta, sphere, project, world FROM items
                                  WHERE kind NOT IN ({marks}) AND silenced_at IS NULL AND length(title) BETWEEN 10 AND 90
                                  ORDER BY rowid DESC LIMIT {MAX_TITLES}""").fetchall()
        things, by_name = [], {}
        rank = {kind: i for i, kind in enumerate(NAMED)}
        for row in sorted(named, key=lambda r: (rank[r["kind"]], r["uri"])):
            names = [row["title"], *_aliases(row["meta"])]
            keys = [(n, key_of(n)) for n in names]
            keys = [(n, k) for n, k in keys if k]
            if not keys:
                continue
            space = (row["project"], row["world"])
            home = None
            for n, k in keys:                       # the title, or an alias long enough to tell
                if k != keys[0][1] and len(k) < 2:
                    continue
                for at in by_name.get(k, ()):
                    other = things[at]
                    if (space in other["spaces"] or ("", "") in (space, *other["spaces"])) and (len(k) > 1 or k == other["key"]):
                        home = at
                        break
                if home is not None:
                    break
            if home is None:
                home = len(things)
                things.append({"name": row["title"], "key": keys[0][1], "names": {}, "uris": [], "spaces": set(), "strong": True})
            thing = things[home]
            thing["uris"].append({"uri": row["uri"], "app": row["origin_app"], "kind": row["kind"], "title": row["title"]})
            thing["spaces"].add(space)
            for n, k in keys:
                thing["names"].setdefault(k, n)
                if home not in by_name.setdefault(k, []):
                    by_name[k].append(home)
        for row in titled:
            key = key_of(row["title"])
            telling = [w for w in key if w not in STOPWORDS and len(w) > 2 and not w.isdigit()]
            if not 2 <= len(key) <= 9 or len(telling) < 2:
                continue
            at = next(iter(by_name.get(key, ())), None)
            if at is None:
                at = len(things)
                things.append({"name": row["title"], "key": key, "names": {key: row["title"]}, "uris": [], "strong": False,
                               "spaces": {(row["project"], row["world"])}})
                by_name[key] = [at]
            things[at]["uris"].append({"uri": row["uri"], "app": row["origin_app"], "kind": row["kind"], "title": row["title"]})
        first = defaultdict(list)
        for key, homes in by_name.items():
            if len(key) == 1 and (len(key[0]) < 3 or key[0] in STOPWORDS or key[0].isdigit()):
                continue
            first[key[0]].append((key, homes))
        for entries in first.values():
            entries.sort(key=lambda entry: -len(entry[0]))
        self.things, self._first = things, dict(first)
        self.of_uri = {address["uri"]: at for at, thing in enumerate(things) for address in thing["uris"]}

    def thing(self, uri):
        at = self.of_uri.get(uri)
        return self.things[at] if at is not None else None

    def find(self, text, *, space=None, limit=40) -> list[dict]:
        """``[{"thing", "spans": [[start, end], ...]}]`` in the order they appear. ``space`` is ``(project, world)`` of the
        text: a short name that several things share belongs to the one of that space, or to none. Names of people, places
        and things count also inside the title of a work, which is looked for apart."""
        text = str(text or "")
        words = [(m.start(), m.end(), fold(m.group())) for m in WORD.finditer(text)]
        found = [*self._walk(text, words, space, limit, True), *self._walk(text, words, space, limit, False)]
        return sorted(found, key=lambda entry: entry["spans"][0][0])[:limit]

    def _walk(self, text, words, space, limit, strong):
        found, i = {}, 0
        while i < len(words):
            hit = None
            for key, homes in self._first.get(words[i][2], ()):
                homes = [h for h in homes if self.things[h]["strong"] is strong]
                if not homes:
                    continue
                size = len(key)
                if i + size > len(words) or any(words[i + n][2] != key[n] for n in range(1, size)):
                    continue
                if any(not _GAP.fullmatch(text, words[i + n][1], words[i + n + 1][0]) for n in range(size - 1)):
                    continue
                at = self._choose(key, homes, text[words[i][0]:words[i][0] + 1], space)
                if at is not None:
                    hit = (at, size)
                    break
            if hit is None:
                i += 1
                continue
            at, size = hit
            entry = found.get(at)
            if entry is None:
                if len(found) >= limit:
                    break
                entry = found[at] = {"thing": self.things[at], "spans": []}
            entry["spans"].append([words[i][0], words[i + size - 1][1]])
            i += size
        return list(found.values())

    def _choose(self, key, homes, initial, space):
        if len(key) == 1:
            # A one-word name is written with a capital, unless whoever gave the alias wrote it in lower case.
            homes = [h for h in homes if initial.isupper() or initial.isdigit() or self.things[h]["names"].get(key, "X")[:1].islower()]
        if len(homes) > 1 and space is not None:
            homes = [h for h in homes if space in self.things[h]["spaces"]] or [h for h in homes if ("", "") in self.things[h]["spaces"]]
        return homes[0] if len(homes) == 1 or (homes and len(key) > 1) else None
