"""Mopple's own things for the family: notes, entities, kept documents, reading lists and shelved skills."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .brain_index import ENTITY
from .hoard_link import fam_materials as fm
from .store._reading_lists import PREFIX as LISTS
from .store._reading_lists import reading_lists

#: Kinds of the store whose items belong to Mopple itself.
STORED = {"note": ("note",), "memory": ("memory",), "entity": ("entity",), "document": ("document",)}
_TYPES = {"person": ("Persona", "Person"), "project": ("Proyecto", "Project"), "organization": ("Organización", "Organisation"),
          "place": ("Lugar", "Place"), "tool": ("Herramienta", "Tool"), "concept": ("Concepto", "Concept"), "event": ("Suceso", "Event"),
          "other": ("Otra cosa", "Other")}


def _line(text, size=160):
    return " ".join(str(text or "").replace("#", " ").replace("[[", "").replace("]]", "").replace("**", "").split())[:size]


def headed(chunks, title="") -> str:
    """The passages with the headings they were under (their place in the document), without pages or repeats."""
    out, last = [], title
    for chunk in chunks:
        place = re.sub(r" \(\d+\)$", "", str(chunk.get("locator") or "")).strip()
        if place and place != last and not re.fullmatch(r"(p|pág|page|parte|part|section|slide|sheet|texto|inicio)\.?( \d+)?", place, re.I) \
                and not str(chunk["text"]).lstrip("# ").startswith(place):
            out.append(f"## {place}")
        last = place or last
        out.append(str(chunk["text"]))
    return "\n\n".join(out)


def note_markdown(text) -> str:
    """A note without the double brackets, so it reads the same outside the vault."""
    import re
    return re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or m.group(1), str(text or ""))


class Shelf:
    def __init__(self, store_of, data_dir, bank_of):
        self.store_of, self.data_dir, self.bank_of = store_of, Path(data_dir), bank_of

    # ------------------------------------------------------------------ things
    def things(self, q):
        rows = []
        if any(q.wants(kind) for kind in STORED):
            rows += self._stored(q)
        if q.wants("reading-list"):
            rows += self._lists(q)
        if q.wants("skill"):
            rows += self._skills(q)
        return rows

    def _stored(self, q):
        kinds = [k for k in STORED if q.wants(k)]
        marks = ",".join("?" * len(kinds))
        where, params = [f"i.origin_app = 'mopple' AND i.kind IN ({marks}) AND i.silenced_at IS NULL"], list(kinds)
        if q.id is not None:
            uris = [fm.uri_of("mopple", kind, q.id) for kind in kinds]
            where.append(f"i.uri IN ({','.join('?' * len(uris))})")
            params += uris
        if q.since:
            where.append("i.recorded_from >= ?")
            params.append(q.since.isoformat(timespec="microseconds"))
        for word in q.text.split()[:6]:
            where.append("(i.title LIKE ? OR i.text LIKE ?)")
            params += [f"%{word}%"] * 2
        with self.store_of()._transaction() as conn:
            found = conn.execute(f"""
                SELECT i.uri, i.kind, i.title, substr(i.text, 1, 400) AS text, i.meta, i.project, i.created_at, i.recorded_from,
                       d.revision, (SELECT s.payload FROM sources s WHERE s.uri = d.source_uri) AS file, (SELECT count(*) FROM chunks c WHERE c.document_uri = i.uri) AS passages,
                       CASE i.kind WHEN 'document' THEN (SELECT substr(c.text, 1, 300) FROM chunks c WHERE c.document_uri = i.uri
                                                         ORDER BY c.ordinal LIMIT 1) END AS opening
                FROM items i LEFT JOIN documents d ON d.uri = i.uri
                WHERE {' AND '.join(where)} ORDER BY i.recorded_from DESC LIMIT ?""", (*params, q.limit)).fetchall()
        out = []
        for row in found:
            meta = json.loads(row["meta"] or "{}")
            summary = _line(note_markdown(row["text"]) or row["opening"])
            if row["kind"] == "entity":
                summary = " · ".join(filter(None, [_TYPES.get(meta.get("type"), ("",))[0], summary]))
            ref = fm.parse_uri(row["uri"])
            out.append(fm.thing(row["kind"], ref.id, row["title"], updated=row["recorded_from"], created=row["created_at"],
                                revision=meta.get("indexed") or row["revision"], summary=summary, project=row["project"] or None,
                                matched=bool(q.text), **({"formats": ["text/markdown"]} if row["kind"] == "document"
                                                         and '.pdf"' not in str(row["file"] or "").lower() else {})))
        return [{**r, "project": {"uri": "", "title": r["project"]}} if r["project"] else r for r in out]

    def _lists(self, q):
        with self.store_of()._transaction() as conn:
            rows = conn.execute("SELECT uri, name, items, created_at, recorded_from FROM shelves WHERE uri GLOB ? ORDER BY recorded_from DESC LIMIT ?",
                                (LISTS + ("*" if q.id is None else q.id), q.limit)).fetchall()
        out = []
        for row in rows:
            entries = json.loads(row["items"] or "[]")
            out.append(fm.thing("reading-list", row["uri"][len(LISTS):], row["name"], updated=row["recorded_from"], created=row["created_at"],
                                summary=(f"{len(entries)} " + ("referencia: " if len(entries) == 1 else "referencias: ") if entries else "Sin referencias")
                                + ", ".join(e.get("title") or e["uri"] for e in entries[:4])))
        return out

    def _skills(self, q):
        bank = self.bank_of()
        if q.id is not None:
            found = bank.get(q.id, log=False)
            rows = [found] if found and found.get("state") == "shelved" else []
        else:
            rows = bank.search(q.text, state="shelved", limit=min(q.limit, 100)).get("skills") or []
        return [fm.thing("skill", r["slug"], r["name"], updated=r.get("updated_at"), summary=_line(r.get("description")), matched=bool(q.text))
                for r in rows]

    # ------------------------------------------------------------------ preview
    def preview(self, ref):
        if ref.kind == "reading-list":
            found = reading_lists(self.store_of(), action="get", id=ref.id).get("list")
            return found and [fm.table(["Referencia", "App", "Lugar"], [[e["title"], e["uri"].split("/")[2], e.get("locator") or ""] for e in found["entries"]])]
        if ref.kind == "skill":
            found = self.bank_of().get(ref.id, log=False)
            return found and [fm.text(found.get("body"), format="markdown")]
        page = self._page(ref)
        if page is None:
            return None
        item = page["item"]
        if ref.kind == "entity":
            card = self._entity(ref)
            facts = [{"label": {"es": f["label"].capitalize(), "en": f["label"].capitalize()}, "value": f["value"]} for f in card["facts"]][:12]
            return [*([fm.text(item["text"])] if item["text"] else []), *([fm.facts(facts)] if facts else []),
                    *([] if item["text"] or facts else [fm.text(item["title"])])]
        if ref.kind == "document":
            blocks = [fm.text("\n\n".join(f"**{c['locator']}**\n\n{c['text']}" for c in page["chunks"][:12]), format="markdown")]
            file = self._file(item)
            if file is not None and file.suffix == ".pdf":
                blocks.insert(0, fm.document(file))
            return blocks
        return [fm.text(note_markdown(item["text"]) or item["title"], format="markdown")]

    def _page(self, ref):
        return self.store_of().item_page(ref.uri, scope_mode="all")

    def _entity(self, ref):
        from .known import known
        found = known(self.store_of(), self.data_dir, uri=ref.uri, parts=["facts", "links", "names"])
        return found

    def _file(self, item):
        source = item.get("source")
        name = source.get("file") if isinstance(source, dict) else None
        path = self.data_dir / "library" / Path(name).name if name else None
        return path if path is not None and path.is_file() else None

    # ------------------------------------------------------------------ material
    def material(self, ref, type_):
        if ref.kind == "reading-list":
            store = self.store_of()
            found = reading_lists(store, action="get", id=ref.id).get("list")
            if not found:
                return None
            pack = reading_lists(store, action="evidence", id=ref.id)["pack"]
            if type_ == "quote/json":
                return fm.data(pack, type_)
            sources = {s["id"]: s for s in pack["sources"]}
            quoted = {c["id"]: c for c in pack["claims"]}
            lines = [f"# {found['name']}", ""]
            for entry in found["entries"]:
                claim = quoted.get(entry["id"])
                if claim:
                    lines += ["\n".join("> " + part for part in claim["quote"].splitlines()), ""]
                    head = sources[claim["sourceId"]]
                    lines += [f"[{head['title']}]({head['uri']})" + (f", {claim['locator']}" if claim.get("locator") else ""), ""]
                else:
                    lines += [f"- [{entry['title']}]({entry['uri']})", ""]
            return fm.content("\n".join(lines).strip() + "\n")
        if ref.kind == "skill":
            found = self.bank_of().get(ref.id, log=False)
            return found and fm.content(found.get("body") or "")
        page = self._page(ref)
        if page is None:
            return None
        item = page["item"]
        if ref.kind == "entity":
            if type_ == "data/json":
                found = self._entity(ref)
                return fm.data({"uri": ref.uri, "name": item["title"], "type": (item.get("meta") or {}).get("type"),
                                "aliases": (item.get("meta") or {}).get("aliases") or [], "summary": item["text"],
                                "facts": [{k: f[k] for k in ("label", "value", "since", "was", "source")} for f in found["facts"]]})
            from .known import known, markdown
            return fm.content(markdown(known(self.store_of(), self.data_dir, uri=ref.uri, limit=12)))
        if ref.kind == "document":
            file = self._file(item)
            if type_ == "document/pdf":
                return fm.file(file, type_) if file is not None and file.suffix == ".pdf" else None
            return fm.content(f"# {item['title']}\n\n" + headed(page["chunks"], item["title"]) + "\n")
        body = note_markdown(item["text"]).strip()
        return fm.content(f"# {item['title']}\n\n{body}\n" if not body.startswith("# ") else body + "\n")


def install(app, store_of):
    from .skillbank.routes import bank_of
    shelf = Shelf(store_of, app.state.settings.data_dir, lambda: bank_of(app))
    fm.install_fastapi(app, "mopple", things=shelf.things, preview=shelf.preview, material=shelf.material)
    return shelf
