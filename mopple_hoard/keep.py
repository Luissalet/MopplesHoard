"""Keep something in the memory, whatever it is: a text, a quoted passage, a file, a web page or a person's details.

A text or a passage becomes a note of the vault that says where it came from. A file is copied to ``data/library`` and
read into passages; a page is read into passages with its address. All of them answer the address of the new item.
"""

from __future__ import annotations

import re
import shutil
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote

from .brain.db import clean_text
from .brain_index import entity_uri, note_uri
from .hoard_link.fam_materials import uri_of
from .store._records import reference

MAX_PASSAGE = 1800


def _cut(text, size) -> list[str]:
    """Pieces of ``size`` at most, cut at a line end or a space where there is one."""
    out, start = [], 0
    while len(text) - start > size:
        half, end = start + size // 2, start + size
        at = max(text.rfind("\n", half, end), text.rfind(" ", half, end) if text.rfind("\n", half, end) < 0 else -1)
        at = at if at > 0 else end
        out.append(text[start:at])
        while at < len(text) and text[at] in "\n ":
            at += 1
        start = at
    return [*out, text[start:]]


def _title(value, text="") -> str:
    line = next((l for l in str(text or "").splitlines() if l.strip()), "")
    line = re.sub(r"^[#>\-*\s]+", "", line)
    return " ".join(str(value or "").split())[:160] or " ".join(line.split())[:80] or "Nota"


def _passages(parts) -> list[dict]:
    """Passages of a comfortable size with a locator of their own each."""
    out, seen = [], {}
    for part in parts:
        text, place = clean_text(part["text"]).strip(), clean_text(part.get("locator")) or "texto"
        pieces = [text]
        if len(text) > MAX_PASSAGE * 1.5:
            pieces, buffer = [], ""
            for block in re.split(r"(?<=\n)\s*\n|(?<=[.!?…])\s+(?=[A-ZÁÉÍÓÚÑ¿¡])", text):
                if buffer and len(buffer) + len(block) > MAX_PASSAGE:
                    pieces.append(buffer.strip())
                    buffer = ""
                if len(block) > MAX_PASSAGE * 1.5:          # a log, a table, verse: nowhere to cut but its lines
                    *whole, block = _cut(block, MAX_PASSAGE)
                    pieces += whole
                buffer += (" " if buffer else "") + block
            if buffer.strip():
                pieces.append(buffer.strip())
        for piece in pieces:
            if not piece:
                continue
            seen[place] = seen.get(place, 0) + 1
            out.append({"locator": place if seen[place] == 1 else f"{place} ({seen[place]})", "text": piece})
    return out


def keep_note(data_dir, *, title="", text="", origin="", quote=None, folder="Notes") -> dict:
    """A vault note. ``quote`` is ``{uri, title, text, locator?}``; ``origin`` the address it comes from."""
    from .brain import host, notes

    title, text = clean_text(title), clean_text(text)
    if quote:
        origin = str(quote.get("uri") or origin or "")
        place = f", {quote['locator']}" if quote.get("locator") else ""
        cited = "\n".join("> " + line for line in str(quote.get("text") or "").strip().splitlines())
        head = " ".join(str(quote.get("title") or origin).split())
        body = f"{cited}\n\n{head}{place}" + (f"\n\n{text.strip()}" if str(text or "").strip() else "")
        title = title or head
        text = body
    if not str(text or "").strip():
        raise ValueError("There is no text to keep.")
    given = bool(str(title or "").strip())
    title = _title(title, text)
    if not given:                               # the first line is the title already; the note starts after it
        head, _, rest = str(text).strip().partition("\n")
        if rest.strip() and _title("", head) == title:
            text = rest.strip("\n")
    header = f"---\nfrom: {reference(origin).uri}\n---\n" if str(origin or "").startswith("hoard://") else ""
    with host.use_data_dir(data_dir):
        note = notes.create_note(host.owner_id(), title, folder=folder, content=header + str(text))
    return {"uri": note_uri(note["path"]), "kind": "note", "title": note["title"], "path": note["path"]}


def _document(store, uri, *args) -> bool:
    """Write a document and say whether it is new. One that had been put away is shown again when it is kept again."""
    new = store.get_item(uri, scope_mode="all") is None
    store.add_document(uri, *args, by_app="mopple")
    if new and store.get_item(uri, scope_mode="all") is None:
        store.restore(uri, by_app="mopple")
    return new


def keep_file(store, data_dir, path, *, title="", origin="") -> dict:
    """A document of the library, read into passages. The file is copied, so the original may move or go."""
    from .skillbank._draft import _read_file

    source = Path(str(path)).expanduser()
    if not source.is_absolute() or not source.is_file():
        raise ValueError("path must be an existing file on this computer.")
    ident = sha256(source.read_bytes()).hexdigest()[:20]
    uri = uri_of("mopple", "document", ident)
    chunks = _passages(_read_file(source))
    if not chunks:
        raise ValueError("No text could be read from that file; a scanned document needs its text recognised first.")
    library = Path(data_dir) / "library"
    library.mkdir(parents=True, exist_ok=True)
    copy = library / (ident + source.suffix.lower())
    if not copy.exists():
        shutil.copyfile(source, copy)
    title = _title(title or source.stem)
    new = _document(store, uri, title, {"file": copy.name, "name": source.name, **({"uri": origin} if origin else {})}, chunks)
    _about(store, uri, origin)
    return {"uri": uri, "kind": "document", "title": title, "passages": len(chunks), "created": new}


def keep_page(store, url, *, title="", origin="") -> dict:
    """A web page, read into passages under its headings."""
    from .hoard_link import fam_web

    got = fam_web.fetch_or_local(str(url), extract="markdown", timeout=30)
    found = got.get("extract") or {}
    text = str(found.get("markdown") or "").strip()
    if not got.get("ok") or not text:
        raise ValueError(f"The page could not be read: {got.get('error') or 'it has no text'}.")
    address = got.get("final_url") or str(url)
    parts, head, lines = [], "", []
    for line in [*text.splitlines(), "# "]:
        mark = re.match(r"^#{1,4}\s+(.*)", line)
        if not mark and line != "# ":
            lines.append(line)
            continue
        if "\n".join(lines).strip():
            parts.append({"locator": head or "inicio", "text": "\n".join(lines)})
        head, lines = (mark.group(1).strip()[:120] if mark else ""), []
    title = _title(title or found.get("title") or address)
    uri = uri_of("mopple", "document", sha256(address.encode()).hexdigest()[:20])
    chunks = _passages(parts)
    new = _document(store, uri, title, {"url": address, **({"uri": origin} if origin else {})}, chunks)
    _about(store, uri, origin)
    return {"uri": uri, "kind": "document", "title": title, "passages": len(chunks), "url": address, "created": new}


def _about(store, uri, origin):
    if str(origin or "").startswith("hoard://"):
        scopes = store.item_scopes(origin)
        if not scopes or scopes[0] == {"sphere": "personal", "project": None, "world": None}:
            store.link(uri, origin, "derived-from", by_app="mopple")


def keep_entity(data_dir, *, name, type="other", aliases=(), summary="", relations=(), mentions=()) -> dict:
    """A person, a place, an organisation or a thing, with its aliases and dated facts. Found again by any of its names."""
    from .brain import host
    from .brain.remember import remember
    from .brain.routes import _mirror_entities_later

    with host.use_data_dir(data_dir):
        owner = host.owner_id()
        done = remember(owner, name, type=type, aliases=aliases, summary=summary, relations=relations, mentions=mentions)
        _mirror_entities_later(owner, done["touched"])
    entity = done["entity"]
    return {"uri": entity_uri(entity["id"]), "kind": "entity", "title": entity["name"], "created": done["created"],
            "relations": [{"id": r["id"], "rel": r["rel"], "value": r["dst_value"], "to": r["dst"]} for r in done["relations"]]}


def keep(store, data_dir, **fields) -> dict:
    """Keep one of ``text``, ``quote``, ``path``, ``url`` or ``contact``; what comes back can be opened at once."""
    from .brain_index import NOTE, sync, sync_note

    kept = _keep(store, data_dir, **fields)
    if kept["kind"] == "note" and kept["uri"].startswith(NOTE):
        sync_note(store, data_dir, unquote(kept["uri"][len(NOTE):]))
    elif kept["kind"] in ("note", "entity"):
        sync(store, data_dir)
    return kept


def _keep(store, data_dir, *, text="", path="", url="", quote=None, contact=None, title="", origin="", folder="Notes") -> dict:
    origin = str((origin.get("uri") if isinstance(origin, dict) else origin) or "")
    if contact:
        facts = [{"rel": rel, "value": str(contact[key])} for key, rel in
                 (("phone", "phone"), ("email", "email"), ("organization", "works_at"), ("role", "works_as"), ("address", "located_in"),
                  ("birthday", "born_on")) if contact.get(key) and not isinstance(contact[key], (dict, list))]
        return keep_entity(data_dir, name=contact.get("name") or contact.get("title") or title, type="person",
                           summary=str(contact.get("notes") or contact.get("summary") or "")[:600], relations=facts)
    if path:
        return keep_file(store, data_dir, path, title=title, origin=origin)
    if url:
        return keep_page(store, url, title=title, origin=origin)
    return keep_note(data_dir, title=title, text=text, origin=origin, quote=quote, folder=folder)
