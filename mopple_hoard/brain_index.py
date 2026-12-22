"""The vault's notes and entities as items of the memory, so a search, a card or a dossier finds them too.

The vault keeps being the source: a note is a Markdown file and an entity a row of ``brain.db``. This module copies
what a search needs (title, text, aliases, tags, links) to ``hoard://mopple/note/<path>`` and
``hoard://mopple/entity/<id>`` and follows every change: at the start, after each write through the app and every few
minutes for the files edited outside it. A note or an entity that is gone leaves the memory with it.
"""

from __future__ import annotations

import logging
import threading
from hashlib import sha256
from pathlib import Path

from .hoard_link.fam_materials import uri_of
from .store._records import dump

log = logging.getLogger("mopple.brain_index")

NOTE, ENTITY = "hoard://mopple/note/", "hoard://mopple/entity/"
#: Vault files the engine writes by itself: the entity pages say what the entity already says.
_GENERATED = ("entity", "memory", "personal", "project", "home", "index", "daily-index")


def note_uri(path: str) -> str:
    return uri_of("mopple", "note", path)


def entity_uri(ident: str) -> str:
    return uri_of("mopple", "entity", ident)


def _known(store, prefix):
    """``{uri: digest}`` of what this module wrote before."""
    with store._transaction() as conn:
        return {row["uri"]: row["digest"] for row in conn.execute(
            "SELECT uri, meta ->> '$.indexed' AS digest FROM items WHERE uri >= ? AND uri < ? AND meta ->> '$.indexed' IS NOT NULL",
            (prefix, prefix + "\U0010ffff"))}


def _digest(title, text, meta, links=()):
    return sha256(dump([title, text, meta, *map(list, sorted(links))]).encode()).hexdigest()[:24]


def _put(store, known, uri, kind, title, text, meta, *, when=None):
    digest = _digest(title, text, meta)
    if known.pop(uri, None) == digest:
        return False
    store.put_item(uri, kind, title, text, meta={**meta, "indexed": digest}, valid_from=when, by_app="mopple")
    return True


def _links(store, uri, wanted):
    """The links out of ``uri`` are exactly ``wanted`` (``{(to, rel)}``), among the ones this module writes."""
    with store._transaction() as conn:
        now = {(row["to_uri"], row["rel"]) for row in conn.execute(
            "SELECT to_uri, rel FROM edges WHERE from_uri = ? AND rel IN ('wikilink', 'mentions') AND by_app = 'mopple'", (uri,))}
    for to, rel in wanted - now:
        store.link(uri, to, rel, by_app="mopple")
    if now - wanted:
        with store._transaction(write=True) as conn:
            for to, rel in now - wanted:
                conn.execute("DELETE FROM edges WHERE from_uri = ? AND to_uri = ? AND rel = ? AND by_app = 'mopple'", (uri, to, rel))


def sync(store, data_dir) -> dict:
    """Bring the memory's copy of the vault up to date. Answers how many items were written and removed."""
    from .brain import entities, host, notes

    written = removed = 0
    with host.use_data_dir(data_dir):
        owner = host.owner_id()
        notes.reindex(owner)
        known = _known(store, ENTITY)
        found = entities.list_entities(owner, limit=100_000)
        by_id = {e["id"]: e for e in found}
        for entity in found:
            aliases = [str(a) for a in entity.get("aliases") or [] if str(a).strip()]
            written += _put(store, known, entity_uri(entity["id"]), "entity", entity["name"], entity.get("summary") or "",
                            {"type": entity.get("type") or "other", "aliases": aliases})
        gone = list(known)
        known = _known(store, NOTE)
        rows = [n for n in notes.tree(owner)["notes"] if (n["kind"] or "note") not in _GENERATED and not n["source"]]
        paths = {n["path"] for n in rows}
        for row in rows:
            try:
                note = notes.read_note(owner, row["path"])
            except (FileNotFoundError, ValueError):
                continue
            uri, text = note_uri(row["path"]), str(note["user_zone"] or "").strip()
            origin = str((note["frontmatter"] or {}).get("from") or "")
            meta = {"path": row["path"], "tags": note["tags"], **({"from": origin} if origin.startswith("hoard://") else {})}
            wanted = {(note_uri(link["path"]), "wikilink") for link in note["links"] if link["path"] in paths and link["path"] != row["path"]}
            digest = _digest(note["title"], text, meta, wanted)
            if known.pop(uri, None) == digest:
                continue
            named = entities.entities_in_text(owner, f"{note['title']}\n{text}", limit=40)
            wanted |= {(entity_uri(e["id"]), "mentions") for e in named if e and e["id"] in by_id}
            _links(store, uri, wanted)
            if meta.get("from"):
                try:
                    store.link(uri, origin, "about", by_app="mopple")
                except ValueError:                  # the thing lives in another scope: the note still says where it came from
                    pass
            # last, with the digest: a pass cut half way (the app closed, no power) finds this note unfinished and does it again
            store.put_item(uri, "note", note["title"], text, meta={**meta, "indexed": digest}, by_app="mopple")
            written += 1
        gone += list(known)
    for uri in gone:
        store.delete_item(uri, by_app="mopple", force=True)
        removed += 1
    if written or removed:
        from .known import look_again
        look_again()
    return {"written": written, "removed": removed, "notes": len(rows), "entities": len(found)}


class BrainIndex:
    """Runs :func:`sync` in a thread of its own: once at the start, soon after :meth:`touch` and every ``every_s``."""

    def __init__(self, store_of, data_dir, *, every_s: float = 300.0):
        self._store_of, self._data_dir, self._every = store_of, Path(data_dir), every_s
        self._wake, self._stop, self._lock = threading.Event(), threading.Event(), threading.Lock()
        self._thread = threading.Thread(target=self._run, name="mopple-brain-index", daemon=True)
        self.last: dict = {}

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def touch(self):
        self._wake.set()

    def now(self) -> dict:
        with self._lock:
            self.last = sync(self._store_of(), self._data_dir)
        return self.last

    def _run(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.now()
            except Exception:  # noqa: BLE001 - the vault may be busy; the next round tries again
                log.warning("the vault was not copied to the memory", exc_info=True)
            self._wake.wait(self._every)
            self._stop.wait(0.4)            # a burst of writes is one pass


class TouchMiddleware:
    """After a write to the vault through the app, the copy follows at once."""

    WRITES = ("/api/brain/", "/api/agent/mopple_note_write", "/api/agent/call", "/api/family/proposals")

    def __init__(self, app, index):
        self.app, self.index = app, index

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)
        if scope["type"] == "http" and scope.get("method") not in ("GET", "HEAD") and str(scope.get("path")).startswith(self.WRITES):
            index = self.index()
            if index is not None:
                index.touch()
