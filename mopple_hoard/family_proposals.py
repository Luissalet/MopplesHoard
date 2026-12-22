"""What an agent may propose to change in Mopple: a note, an entity, a memory or a reading list, change by change."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import quote as _q

from .hoard_link import fam_proposals, fam_materials
from .hoard_link.agentkit import AppError
from .hoard_link.fam_proposals import MISSING
from .store._reading_lists import PREFIX as LISTS
from .store._reading_lists import reading_lists

def _kept(result, _arguments):
    """What ``mopple_keep`` made: a document that was already in the library is not its doing."""
    kept = result.get("kept") or {}
    return ("document" if kept.get("created") else "") if kept.get("kind") == "document" else "note"


MADE = {"mopple_keep": _kept, "mopple_note": "note"}       # the tools that make a note or a document: taking one back puts it away
LABELS = {"text": "Texto", "title": "Título", "name": "Nombre", "type": "Clase", "summary": "Resumen", "aliases": "Otros nombres"}


class Memory:
    """The functions of the app the changes go through; one per instance."""

    def __init__(self, store_of, data_dir):
        self.store_of, self.data_dir = store_of, data_dir

    def vault(self):
        from .brain import host
        return host.use_data_dir(self.data_dir)


# ---------------------------------------------------------------------------------------------------------------------
# notes and memories
# ---------------------------------------------------------------------------------------------------------------------

def _stored(memory, kind, ident):
    return memory.store_of().get_item(fam_materials.uri_of("mopple", kind, ident), scope_mode="all")


def load_note(memory, ident):
    if not ident.endswith(".md"):
        item = _stored(memory, "note", ident)
        return item and {"title": item["title"], "text": item["text"]}
    from .brain import host, notes
    with memory.vault():
        try:
            note = notes.read_note(host.owner_id(), ident)
        except (FileNotFoundError, ValueError):
            return None
    return {"text": note["user_zone"]}


def _put_away(memory, kind, ref, value):
    """An item of the store: put away where it can be brought back from, or brought back."""
    store, uri = memory.store_of(), fam_materials.uri_of("mopple", kind, ref.id)
    item = store.get_item(uri, scope_mode="all", include_silenced=True)
    if item is None:
        raise AppError("not_found", "That is not there any more.")
    (store.silence if value is MISSING else store.restore)(uri, scope=item["scope"], by_app="mopple")


def load_document(memory, ident):
    item = _stored(memory, "document", ident)
    return item and {"title": item["title"], "text": str(item["text"] or "")[:600]}


def apply_document(memory, ref, value):
    if ref.parts:
        raise AppError("unsupported", "A document of the library is kept or put away whole.")
    _put_away(memory, "document", ref, value)


def _whole_note(memory, ref, value):
    """The note itself: put away where it can be brought back from, or brought back as it was."""
    store = memory.store_of()
    if not ref.id.endswith(".md"):
        return _put_away(memory, "note", ref, value)
    from .brain import host, notes
    from .brain_index import sync
    with memory.vault():
        owner = host.owner_id()
        if value is MISSING:
            notes.delete_note(owner, ref.id)
        elif (trashed := next((t for t in notes.list_trash(owner) if t["path"] == ref.id), None)) and load_note(memory, ref.id) is None:
            notes.restore(owner, trashed["id"])
        else:
            notes.write_note(owner, ref.id, str((value or {}).get("text") or ""))
    sync(store, memory.data_dir)


def apply_note(memory, ref, value):
    if not ref.parts:
        return _whole_note(memory, ref, value)
    if ref.parts not in (("text",), ("title",)) or value is MISSING:
        raise AppError("unsupported", "Only the text of a note can be changed from a proposal.")
    if not ref.id.endswith(".md"):
        return _store_item(memory, "note", ref, value)
    from .brain import frontmatter, host, notes, render
    with memory.vault():
        owner = host.owner_id()
        content = notes.read_note(owner, ref.id)["content"]
        header, body = frontmatter.split_raw(content)
        at = body.find(render.GENERATED_MARKER)
        notes.write_note(owner, ref.id, header + "\n" + str(value).strip("\n") + "\n" + ("\n" + body[at:] if at >= 0 else ""))


def _store_item(memory, kind, ref, value):
    item = _stored(memory, kind, ref.id)
    if item is None:
        raise AppError("not_found", "That note is not there any more.")
    fields = {"title": item["title"], "text": item["text"], ref.parts[0]: str(value)}
    memory.store_of().put_item(item["uri"], item["kind"], fields["title"], fields["text"], scope=item["scope"], source=item["source"],
                               meta=item["meta"], by_app="mopple")


def load_memory(memory, ident):
    item = _stored(memory, "memory", ident)
    return item and {"title": item["title"], "text": item["text"]}


def apply_memory(memory, ref, value):
    if ref.parts not in (("text",), ("title",)) or value is MISSING:
        raise AppError("unsupported", "Only the title and the text of a memory can be changed.")
    _store_item(memory, "memory", ref, value)


# ---------------------------------------------------------------------------------------------------------------------
# entities
# ---------------------------------------------------------------------------------------------------------------------

def load_entity(memory, ident):
    from .brain import entities, host
    with memory.vault():
        entity = entities.get_entity(ident)
        if entity is None or entity.get("merged_into"):
            return None
        relations = []
        for row in entities.list_relations(host.owner_id(), entity_id=ident, include_closed=False):
            if row["src"] != ident:
                continue
            target = entities.get_entity(row["dst"]) if row["dst"] else None
            relations.append({"id": row["id"], "rel": row["rel"], "value": target["name"] if target else row["dst_value"],
                              **({"to": row["dst"]} if row["dst"] else {}), "since": (row["valid_from"] or "")[:10]})
    return {"name": entity["name"], "type": entity["type"], "summary": entity.get("summary") or "",
            "aliases": ", ".join(entity.get("aliases") or []), "relations": relations}


def apply_entity(memory, ref, value):
    from .brain import db, entities, host
    from .brain.routes import _mirror_entities_later
    with memory.vault():
        owner = host.owner_id()
        if len(ref.parts) == 1 and ref.parts[0] in ("name", "type", "summary", "aliases"):
            value = "" if value is MISSING else value
            if ref.parts[0] == "aliases":
                value = [a.strip() for a in str(value).split(",") if a.strip()]
            entities.update_entity(ref.id, **{ref.parts[0]: value})
        elif ref.parts[0] == "relations" and len(ref.parts) == 2:
            if value is MISSING:
                with db.db() as conn:
                    conn.execute("DELETE FROM relations WHERE id = ? AND src = ?", (ref.parts[1], ref.id))
            else:
                made = _relate(entities, owner, ref.id, value)
                _mirror_entities_later(owner, [ref.id])
                return "relations/" + _q(made["id"], safe="")
        elif ref.parts[0] == "relations" and len(ref.parts) == 3 and ref.parts[2] in ("value", "since", "rel"):
            column = {"value": "dst_value", "since": "valid_from", "rel": "rel"}[ref.parts[2]]
            with db.db() as conn:
                extra = ", dst = ''" if column == "dst_value" else ""
                conn.execute(f"UPDATE relations SET {column} = ?{extra}, updated_at = ? WHERE id = ? AND src = ?",
                             ("" if value is MISSING else str(value), db.now_iso(), ref.parts[1], ref.id))
        else:
            raise AppError("unsupported", "That place of an entity cannot be changed from a proposal.")
        _mirror_entities_later(owner, [ref.id])


def _relate(entities, owner, ident, value):
    if not isinstance(value, dict) or not str(value.get("rel") or "").strip():
        raise AppError("invalid_arguments", "A relation is {rel, value | to, since?}.")
    target = str(value.get("to") or "")
    known = entities.get_entity(target) if target else None
    if target and known is None:
        known = entities.upsert_entity(owner, target, type=str(value.get("to_type") or "other"))
    return entities.add_relation(owner, ident, value["rel"], dst_id=known["id"] if known else None, dst_value=str(value.get("value") or ""),
                                 valid_from=value.get("since") or value.get("valid_from") or None, confidence=0.9)


# ---------------------------------------------------------------------------------------------------------------------
# reading lists
# ---------------------------------------------------------------------------------------------------------------------

def load_list(memory, ident):
    found = reading_lists(memory.store_of(), action="get", id=ident).get("list")
    return found and {"name": found["name"], "entries": found["entries"]}


def apply_list(memory, ref, value):
    store = memory.store_of()
    if ref.parts == ("name",) and value is not MISSING:
        with store._transaction(write=True) as conn:
            conn.execute("UPDATE shelves SET name = ? WHERE uri = ?", (str(value).strip(), LISTS + ref.id))
        return None
    if ref.parts[:1] != ("entries",) or len(ref.parts) != 2:
        raise AppError("unsupported", "Only the name and the references of a list can be changed.")
    if value is MISSING:
        reading_lists(store, action="remove", id=ref.id, entry_id=ref.parts[1])
        return None
    entry = {k: value.get(k) for k in ("uri", "revision", "locator", "scope")} | {"title": value.get("title") or ""}
    before = {e["id"] for e in reading_lists(store, action="get", id=ref.id)["list"]["entries"]}
    after = reading_lists(store, action="add", id=ref.id, entry=entry)["list"]["entries"]
    made = next((e["id"] for e in after if e["id"] not in before), None)
    if made is None:
        raise AppError("conflict", "That reference is already in the list.")
    return "entries/" + _q(made, safe="")


# ---------------------------------------------------------------------------------------------------------------------
# which changes a call means
# ---------------------------------------------------------------------------------------------------------------------

def propose(memory, name, args):
    """The changes of the write tools whose effect can be shown in place; None stores the call whole."""
    from .brain_index import entity_uri, note_uri
    if name == "mopple_note_write":
        from .brain import frontmatter, render, vault
        path = vault.validate_path(args.get("path"))
        if load_note(memory, path) is None:
            return None
        return {"uri": note_uri(path), "changes": [{"path": "text", "after": render.user_zone_of(frontmatter.split(args.get("content"))[1])}]}
    if name == "mopple_entity_save":
        from .brain import entities, host
        with memory.vault():
            entity = entities.find_entity(host.owner_id(), args.get("name"))
        if entity is None:
            return None
        doc, changes = load_entity(memory, entity["id"]), []
        if args.get("summary"):
            changes.append({"path": "summary", "after": args["summary"]})
        if args.get("aliases"):
            both = list(dict.fromkeys([*filter(None, doc["aliases"].split(", ")), *args["aliases"]]))
            changes.append({"path": "aliases", "after": ", ".join(both)})
        for at, row in enumerate(args.get("relations") or []):
            made = {"rel": row.get("rel"), "value": row.get("value") or row.get("to") or "", "since": (row.get("valid_from") or "")[:10],
                    **({"to": row["to"]} if row.get("to") else {})}
            changes.append({"path": f"relations/new{at + 1}", "op": "insert", "after": made})
        return {"uri": entity_uri(entity["id"]), "changes": changes}
    if name == "mopple_reading_lists" and args.get("id") and args.get("action") in ("add", "import", "remove"):
        uri = LISTS + args["id"]
        if args["action"] == "remove":
            return {"uri": uri, "changes": [{"path": "entries/" + _q(args.get("entry_id") or "", safe=""), "op": "delete"}]}
        rows = [args["entry"]] if args["action"] == "add" else args.get("entries") or []
        return {"uri": uri, "changes": [{"path": f"entries/new{n + 1}", "op": "insert", "after": {"title": row.get("title") or row.get("uri"), **row}}
                                        for n, row in enumerate(rows)]}
    if name == "mopple_remember":
        item = args.get("item") or args
        found = fam_materials.parse_uri(item.get("uri"))
        if found and found.app == "mopple" and found.kind in ("note", "memory") and _stored(memory, found.kind, found.id):
            return {"uri": found.uri, "changes": [{"path": key, "after": item[key]} for key in ("title", "text") if item.get(key)]}
    return None


def _label(doc, path):
    parts = fam_proposals.split_path(path)
    if parts[0] == "relations":
        row = next((r for r in (doc or {}).get("relations") or [] if r["id"] == parts[1]), None)
        return "Dato" + (f" · {row['rel']}" if row else "")
    if parts[0] == "entries":
        row = next((r for r in (doc or {}).get("entries") or [] if r["id"] == parts[1]), None)
        return "Referencia" + (f" · {row['title']}" if row else "")
    return LABELS.get(parts[0], parts[0])


def build(app, store_of):
    """The proposals of this instance: the agent routes and the page share them."""
    memory = Memory(store_of, app.state.settings.data_dir)
    proposals = fam_proposals.Proposals(app.state.settings.data_dir, app="mopple", ctx=lambda: memory)
    from .brain_index import entity_uri

    def title(ctx, kind, ident):
        item = _stored(ctx, kind, ident)
        return item["title"] if item else ident.rsplit("/", 1)[-1].removesuffix(".md")

    proposals.kind("note", load=load_note, apply=apply_note, whole=True, label=_label, title=lambda ctx, i: title(ctx, "note", i),
                   url=lambda i, path: f"/brain?note={_q(i, safe='')}" if i.endswith(".md") else f"/item?uri={_q('hoard://mopple/note/' + i, safe='')}")
    proposals.kind("document", load=load_document, apply=apply_document, whole=True, label=_label, title=lambda ctx, i: title(ctx, "document", i),
                   url=lambda i, path: f"/item?uri={_q('hoard://mopple/document/' + i, safe='')}")
    proposals.kind("memory", load=load_memory, apply=apply_memory, label=_label, url=lambda i, path: f"/item?uri={_q('hoard://mopple/memory/' + i, safe='')}")
    proposals.kind("entity", load=load_entity, apply=apply_entity, label=_label, url=lambda i, path: f"/item?uri={_q(entity_uri(i), safe='')}")
    proposals.kind("reading-list", load=load_list, apply=apply_list, label=_label, url=lambda i, path: f"/reading-lists?list={_q(i, safe='')}")

    from .tools import TOOLS, _operations
    context = _operations.Context(app.state.settings.data_dir)
    table = {name: (schema, operation) for name, _d, schema, operation in TOOLS}

    def call(_memory, name, arguments):
        import asyncio
        schema, operation = table[name]
        context._store = context._store or store_of()
        got = operation(context, schema.model_validate(arguments))
        return asyncio.run(got) if hasattr(got, "__await__") else got

    def touched(name, arguments, result):
        made = (result or {}).get("kept" if name == "mopple_keep" else "note") if name in MADE and isinstance(result, dict) else None
        named = arguments.get("item") if isinstance(arguments.get("item"), dict) else {}
        for uri in ((made or {}).get("uri"), None if name in MADE else arguments.get("uri"), named.get("uri")):
            ref = fam_materials.parse_uri(uri)
            if ref and ref.app == "mopple" and ref.kind in proposals.kinds:
                yield uri

    proposals.tools({name: SimpleNamespace(name=name, description=text, undo=None) for name, text, _s, _o in TOOLS}, call=call,
                    propose=propose, things=touched, creates=MADE)
    return proposals


__all__ = ["build"]
