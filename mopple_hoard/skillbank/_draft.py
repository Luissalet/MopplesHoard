"""Skill drafts from saved sources: a book, notes, a video digest, an article or a podcast becomes a draft skill.

A source is either an item of the store (a Links video digest or link, a Borges, Babel or Hypatia document, a note...)
named by its ``hoard://`` URI, or a file or folder on this computer (PDF, EPUB, DOCX, Markdown, text). Its passages
keep their locator (page, chapter, timestamp), the local model condenses them into a procedure (when to use it, steps,
checks, concepts) and every source line it cites must name a locator it was given. The draft waits under
``data/skillbank/drafts`` until someone reads it, edits it and publishes it: only then it enters the bank, shelved,
with its provenance. A draft remembers the fingerprint of its source, so a changed document shows as stale and can be
written again.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

__all__ = ["Drafts", "SOURCE_KINDS", "BUDGET"]

#: Kinds of store items offered as sources for a draft.
SOURCE_KINDS = ("digest", "document", "link", "note", "concept", "capture", "memory")
#: Characters of source text the model reads for one draft.
BUDGET = 14000
FILE_TYPES = (".pdf", ".epub", ".docx", ".odt", ".pptx", ".md", ".markdown", ".txt", ".html", ".htm", ".rtf")
MAX_FILES = 40
_ID = re.compile(r"^[a-f0-9]{12}$")

SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "description": {"type": "string"},
        "when_to_use": {"type": "array", "items": {"type": "string"}},
        "steps": {"type": "array", "items": {"type": "string"}},
        "checks": {"type": "array", "items": {"type": "string"}},
        "concepts": {"type": "array", "items": {"type": "object", "properties": {
            "term": {"type": "string"}, "meaning": {"type": "string"}}, "required": ["term", "meaning"]}},
        "sources": {"type": "array", "items": {"type": "object", "properties": {
            "locator": {"type": "string"}, "why": {"type": "string"}}, "required": ["locator"]}},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["name", "description", "when_to_use", "steps", "checks", "sources"],
}

LABELS = {
    "es": {"when": "Cuándo usarla", "steps": "Pasos", "checks": "Comprobaciones", "concepts": "Conceptos",
           "sources": "Fuentes", "lang": "castellano (de España)"},
    "en": {"when": "When to use it", "steps": "Steps", "checks": "Checks", "concepts": "Concepts",
           "sources": "Sources", "lang": "English"},
}


def _sha(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8", "replace"))
        digest.update(b"\x00")
    return digest.hexdigest()[:20]


def _clean(text: Any) -> str:
    return re.sub(r"[ \t]+", " ", str(text or "")).strip()


def read_store_item(store, uri: str) -> dict:
    """The item and its fragments, in the scope where it is visible, as passages with their locator."""
    scopes = store.item_scopes(uri)
    if not scopes:
        raise KeyError(uri)
    scope = {k: v for k, v in scopes[0].items() if v}
    page = store.item_page(uri, scope=scope)
    if page is None:
        raise KeyError(uri)
    item = page["item"]
    passages = []
    if _clean(item.get("text")):
        passages.append({"locator": "texto" if page["chunks"] else "", "text": _clean(item["text"])})
    for chunk in page["chunks"]:
        if _clean(chunk.get("text")):
            passages.append({"locator": str(chunk.get("locator") or f"#{chunk['ordinal']}"),
                             "text": _clean(chunk["text"])})
    if not passages:
        raise ValueError("The item has no text to read; open it in its app or give the file instead.")
    print_ = "\n".join(p["locator"] + p["text"] for p in passages)
    return {"kind": "item", "ref": uri, "title": item.get("title") or uri, "app": item.get("app") or "",
            "item_kind": item.get("kind") or "", "scope": scope, "passages": passages,
            "fingerprint": _sha(page.get("revision") or "", print_), "chunk_count": page.get("chunk_count", 0)}


def _read_file(path: Path, prefix: str = "") -> list[dict]:
    data = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown", ".txt"):
        from ..hoard_link.docs.textclean import decode_text
        text = decode_text(data)
        sections, current, title = [], [], "inicio"
        for line in text.splitlines():
            heading = re.match(r"^#{1,4}\s+(.+)", line)
            if heading and current:
                sections.append((title, "\n".join(current)))
                current, title = [], heading.group(1).strip()
            elif heading:
                title = heading.group(1).strip()
            else:
                current.append(line)
        sections.append((title, "\n".join(current)))
        return [{"locator": prefix + t, "text": _clean(body)} for t, body in sections if _clean(body)]
    from ..hoard_link.docs.readers_lite import read_any
    read = read_any(path.name, data)
    units = read.get("units") or []
    out = []
    for number, unit in enumerate(units, 1):
        place = _clean(unit.get("title")) or (f"p. {number}" if suffix == ".pdf"
                                               else f"{unit.get('kind') or 'parte'} {number}")
        if _clean(unit.get("text")):
            out.append({"locator": prefix + place, "text": _clean(unit["text"])})
    if not out and _clean(read.get("text")):
        out.append({"locator": prefix + "texto", "text": _clean(read["text"])})
    if not out and suffix == ".pdf" and any("no PDF library" in str(note) for note in read.get("notes") or []):
        raise ValueError("PDF files cannot be read here: install pypdfium2 in Mopple's environment.")
    return out


def read_path(location: str) -> dict:
    """A file or a folder of notes on this computer, as passages with their locator."""
    path = Path(location).expanduser()
    if not path.is_absolute():
        raise ValueError("path must be an absolute path on this computer.")
    if not path.exists():
        raise KeyError(location)
    files = [path] if path.is_file() else sorted(
        p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in FILE_TYPES)[:MAX_FILES]
    if not files:
        raise ValueError("The folder has no readable notes (PDF, EPUB, DOCX, Markdown or text).")
    passages, stamps = [], []
    for file in files:
        prefix = "" if path.is_file() else f"{file.relative_to(path).as_posix()} · "
        passages.extend(_read_file(file, prefix))
        stat = file.stat()
        stamps.append(f"{file}:{stat.st_size}:{int(stat.st_mtime)}")
    if not passages:
        raise ValueError("No text could be read from that source (a scanned PDF needs OCR first).")
    return {"kind": "path", "ref": str(path), "title": path.stem if path.is_file() else path.name, "app": "",
            "item_kind": "file" if path.is_file() else "folder", "scope": None, "passages": passages,
            "fingerprint": _sha(*stamps), "files": len(files)}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w{4,}", text.lower())}


def select(passages: list[dict], focus: str = "", budget: int = BUDGET) -> list[dict]:
    """The passages the model reads: all when they fit, else those closest to ``focus`` and an even spread of the
    rest, in the source's order, each cut to a fair share of the budget."""
    total = sum(len(p["text"]) for p in passages)
    if total <= budget:
        return [dict(p, index=i) for i, p in enumerate(passages)]
    floor = 400                                   # the least of a passage worth reading
    picked: list[int] = []
    if focus.strip():
        wanted = _words(focus)
        near = sorted((i for i in range(len(passages)) if wanted & _words(passages[i]["text"])),
                      key=lambda i: -len(wanted & _words(passages[i]["text"])))
        picked = near[: max(1, budget // floor // 2)]
    rest = [i for i in range(len(passages)) if i not in picked]
    room = max(0, budget // floor - len(picked))
    if len(rest) > room:
        step = len(rest) / room if room else 0
        rest = [rest[int(k * step)] for k in range(room)]
    chosen = sorted(set(picked + rest))
    # Water-fill: the same cap for every chosen passage, as high as the budget allows; short ones keep all their text.
    low, high = floor, max(len(passages[i]["text"]) for i in chosen)
    while low < high:
        cap = (low + high + 1) // 2
        if sum(min(len(passages[i]["text"]), cap) for i in chosen) <= budget:
            low = cap
        else:
            high = cap - 1
    return [dict(passages[i], text=passages[i]["text"][:low], index=i) for i in chosen]


def _prompt(source: dict, chosen: list[dict], focus: str, lang: str) -> list[dict]:
    label = LABELS.get(lang, LABELS["es"])
    blocks = "\n\n".join(f"[{p['locator'] or 'texto'}]\n{p['text']}" for p in chosen)
    system = (
        "You turn a saved source into a reusable skill: a short procedure an agent or a person follows to do one kind "
        "of work well. Keep only what is actionable: when to use it, ordered steps, checks that tell it went right, "
        "the few concepts needed to follow the steps. Do not invent facts that are not in the passages. Every entry "
        "of sources must copy a locator exactly as it appears between square brackets. "
        f"Write in {label['lang']}. The description is one sentence that says when to use the skill. "
        "Answer only with the JSON object.")
    user = (f"Source: {source['title']} ({source.get('item_kind') or source['kind']}"
            f"{', app ' + source['app'] if source.get('app') else ''})\n"
            + (f"Focus asked for: {focus}\n" if focus.strip() else "")
            + f"Passages:\n\n{blocks}")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _list(value) -> list[str]:
    return [_clean(v) for v in (value or []) if _clean(v)] if isinstance(value, list) else []


def shape(answer: dict, chosen: list[dict], source: dict) -> tuple[dict, list[str]]:
    """The model's answer checked against the passages it read: sources keep only locators it was given."""
    warnings = []
    known = {p["locator"] or "texto": p for p in chosen}
    cited = []
    for entry in answer.get("sources") or []:
        if not isinstance(entry, dict):
            continue
        locator = _clean(entry.get("locator")).strip("[]")
        if locator in known:
            if locator not in [c["locator"] for c in cited]:
                cited.append({"locator": locator, "why": _clean(entry.get("why"))})
        elif locator:
            warnings.append(f"Cita descartada: «{locator}» no está entre los pasajes leídos.")
    if not cited and chosen:
        cited = [{"locator": chosen[0]["locator"] or "texto", "why": ""}]
        warnings.append("El modelo no citó ningún pasaje válido; se cita el primero leído.")
    concepts = [{"term": _clean(c.get("term")), "meaning": _clean(c.get("meaning"))}
                for c in answer.get("concepts") or [] if isinstance(c, dict) and _clean(c.get("term"))]
    draft = {"name": _clean(answer.get("name")) or source["title"],
             "description": _clean(answer.get("description")),
             "when_to_use": _list(answer.get("when_to_use")), "steps": _list(answer.get("steps")),
             "checks": _list(answer.get("checks")), "concepts": concepts, "sources": cited,
             "tags": _list(answer.get("tags"))[:8]}
    if len(draft["description"]) < 20:
        warnings.append("La descripción es demasiado corta para publicarla; complétala.")
    if not draft["steps"]:
        warnings.append("No hay pasos: el banco exige un procedimiento.")
    return draft, warnings


def render(draft: dict, source: dict, lang: str = "es") -> str:
    """The SKILL.md body: when to use it, steps, checks, concepts and the cited places of the source."""
    label = LABELS.get(lang, LABELS["es"])
    out = []
    if draft.get("when_to_use"):
        out += [f"## {label['when']}", *[f"- {w}" for w in draft["when_to_use"]], ""]
    out += [f"## {label['steps']}", *[f"{n}. {s}" for n, s in enumerate(draft.get("steps") or [], 1)], ""]
    if draft.get("checks"):
        out += [f"## {label['checks']}", *[f"- [ ] {c}" for c in draft["checks"]], ""]
    if draft.get("concepts"):
        out += [f"## {label['concepts']}", *[f"- **{c['term']}**: {c['meaning']}" for c in draft["concepts"]], ""]
    ref = source["ref"]
    out += [f"## {label['sources']}", f"{source['title']} — `{ref}`", ""]
    out += [f"- {s['locator']}" + (f": {s['why']}" if s.get("why") else "") for s in draft.get("sources") or []]
    return "\n".join(out).strip() + "\n"


def extractive(chosen: list[dict], source: dict) -> dict:
    """A plain outline when no model can write: the places read, for a person to turn into steps."""
    steps = [f"{p['locator'] or 'texto'}: {p['text'][:160]}" for p in chosen[:8]]
    return {"name": source["title"], "description": "", "when_to_use": [], "steps": steps, "checks": [],
            "concepts": [], "sources": [{"locator": p["locator"] or "texto", "why": ""} for p in chosen[:8]],
            "tags": []}


def _family_chat(messages, **kw):
    from ..hoard_link import family
    return family.chat(messages, **kw)


class Drafts:
    """The drafts folder: write, read, edit, check, publish and discard drafts made from a saved source."""

    def __init__(self, data_dir, *, bank: Callable[[], Any], store: Callable[[], Any] | None = None,
                 chat: Callable[..., dict] | None = None):
        self.dir = Path(data_dir) / "skillbank" / "drafts"
        self._bank, self._store = bank, store
        self._chat = chat or _family_chat
        self._lock = threading.Lock()

    # -- reading --------------------------------------------------------------------------------------------------
    def read_source(self, uri: str = "", path: str = "") -> dict:
        if bool(uri) == bool(path):
            raise ValueError("Give either uri (an item of the store) or path (a file or folder on this computer).")
        if uri:
            if self._store is None or self._store() is None:
                raise ValueError("The store is not available to read that item.")
            return read_store_item(self._store(), uri)
        return read_path(path)

    def sources(self, query: str = "", limit: int = 20) -> list[dict]:
        """Saved sources worth a skill: video digests, documents, links and notes of the family apps."""
        store = self._store() if self._store is not None else None
        if store is None:
            return []
        if query.strip():
            hits = store.recall_details(query, kinds=list(SOURCE_KINDS), limit=limit, scope_mode="all")["hits"]
        else:
            hits = store.recent(kinds=list(SOURCE_KINDS), limit=limit, counts=False, scope_mode="all")["items"]
        keep = ("uri", "title", "kind", "snippet", "locator")
        out = []
        for hit in hits:
            row = {k: hit[k] for k in keep if hit.get(k) is not None}
            app = hit.get("app") or hit.get("origin_app")
            if not app and str(hit.get("uri", "")).startswith("hoard://"):
                app = hit["uri"][len("hoard://"):].split("/", 1)[0]
            row["app"] = app or ""
            out.append(row)
        return out

    # -- the folder -----------------------------------------------------------------------------------------------
    def _file(self, draft_id: str) -> Path:
        if not _ID.match(str(draft_id or "")):
            raise KeyError(draft_id)
        return self.dir / f"{draft_id}.json"

    def _save(self, draft: dict) -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        draft["updated_at"] = time.time()
        path = self._file(draft["id"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(draft, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
        return draft

    def get(self, draft_id: str) -> dict:
        path = self._file(draft_id)
        if not path.exists():
            raise KeyError(draft_id)
        return json.loads(path.read_text(encoding="utf-8"))

    def list(self, state: str = "") -> list[dict]:
        if not self.dir.exists():
            return []
        out = []
        for path in self.dir.glob("*.json"):
            try:
                draft = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if state and draft.get("state") != state:
                continue
            out.append({k: draft.get(k) for k in ("id", "name", "description", "state", "source", "slug", "model",
                                                  "warnings", "created_at", "updated_at")})
        return sorted(out, key=lambda d: -(d.get("updated_at") or 0))

    # -- writing --------------------------------------------------------------------------------------------------
    def _write(self, source: dict, focus: str, lang: str) -> dict:
        chosen = select(source["passages"], focus)
        answer = self._chat(_prompt(source, chosen, focus, lang), json=SCHEMA, temperature=0.2, max_tokens=2500,
                            timeout=300.0)
        if answer.get("ok") and isinstance(answer.get("json"), dict):
            draft, warnings = shape(answer["json"], chosen, source)
            model = answer.get("model")
        else:
            draft = extractive(chosen, source)
            warnings = ["Sin modelo local disponible (" + str(answer.get("error") or "sin respuesta")
                        + "): borrador de esquema con los pasajes leídos; escribe los pasos antes de publicar."]
            model = None
        read = sum(len(p["text"]) for p in chosen)
        total = sum(len(p["text"]) for p in source["passages"])
        if read < total:
            warnings.append(f"Leído {read} de {total} caracteres ({len(chosen)} de {len(source['passages'])} "
                            "pasajes); pide un foco para centrarlo.")
        return {"fields": draft, "body": render(draft, source, lang), "warnings": warnings, "model": model,
                "read": {"passages": len(chosen), "of": len(source["passages"]), "chars": read, "total": total}}

    def create(self, *, uri: str = "", path: str = "", focus: str = "", lang: str = "es") -> dict:
        source = self.read_source(uri, path)
        written = self._write(source, focus, lang)
        now = time.time()
        draft = {"id": uuid.uuid4().hex[:12], "state": "draft", "lang": lang, "focus": focus,
                 "source": {k: source.get(k) for k in ("kind", "ref", "title", "app", "item_kind", "scope")},
                 "fingerprint": source["fingerprint"], "created_at": now, "history": [],
                 "name": written["fields"]["name"], "description": written["fields"]["description"],
                 "tags": written["fields"]["tags"], **written}
        with self._lock:
            return self._save(draft)

    def check(self, draft_id: str) -> dict:
        """Whether the source changed since the draft was written."""
        draft = self.get(draft_id)
        src = draft["source"]
        try:
            now = self.read_source(src["ref"] if src["kind"] == "item" else "",
                                   src["ref"] if src["kind"] == "path" else "")["fingerprint"]
        except (KeyError, ValueError) as exc:
            return {"id": draft_id, "stale": None, "error": f"La fuente ya no se puede leer: {exc}"}
        return {"id": draft_id, "stale": now != draft["fingerprint"], "fingerprint": now}

    def regenerate(self, draft_id: str, *, focus: str | None = None) -> dict:
        """Write the draft again from its source as it is now; the earlier text stays in its history."""
        draft = self.get(draft_id)
        src = draft["source"]
        source = self.read_source(src["ref"] if src["kind"] == "item" else "",
                                  src["ref"] if src["kind"] == "path" else "")
        focus = draft.get("focus", "") if focus is None else focus
        written = self._write(source, focus, draft.get("lang") or "es")
        draft["history"] = (draft.get("history") or [])[-4:] + [
            {"at": draft.get("updated_at"), "name": draft["name"], "description": draft["description"],
             "body": draft["body"], "fingerprint": draft["fingerprint"]}]
        draft.update(written, focus=focus, fingerprint=source["fingerprint"], name=written["fields"]["name"],
                     description=written["fields"]["description"], tags=written["fields"]["tags"],
                     state="draft" if draft["state"] != "published" else "published")
        with self._lock:
            return self._save(draft)

    def update(self, draft_id: str, *, name=None, description=None, body=None, tags=None) -> dict:
        draft = self.get(draft_id)
        if draft["state"] == "discarded":
            raise ValueError("That draft was discarded.")
        for key, value in (("name", name), ("description", description), ("body", body)):
            if value is not None:
                draft[key] = str(value)
        if tags is not None:
            draft["tags"] = [_clean(t) for t in tags if _clean(t)]
        with self._lock:
            return self._save(draft)

    def publish(self, draft_id: str, *, category: str = "", apps=(), tags=None) -> dict:
        """Put the reviewed draft in the bank (shelved) and link the skill to its source in the store."""
        draft = self.get(draft_id)
        if draft["state"] == "discarded":
            raise ValueError("That draft was discarded.")
        if not str(draft.get("body") or "").strip():
            raise ValueError("The draft has no text to publish.")
        base = (draft.get("tags") or []) if tags is None else list(tags)
        tags = list(dict.fromkeys([*base, "from-source"]))
        skill = self._bank().write(draft["name"], draft["description"], draft["body"], tags=tags, category=category,
                                   apps=list(apps or []), slug=draft.get("slug") or "")
        linked = False
        if draft["source"]["kind"] == "item" and self._store is not None:
            try:
                self._store().link(f"hoard://mopple/skill/{skill['slug']}", draft["source"]["ref"], "derived_from",
                                   draft["name"], draft["source"]["title"], by_app="mopple")
                linked = True
            except Exception:  # noqa: BLE001 - the skill is published even when the store refuses the link
                linked = False
        draft.update(state="published", slug=skill["slug"], published_at=time.time(), linked=linked)
        with self._lock:
            self._save(draft)
        return {"draft": draft, "skill": skill}

    def discard(self, draft_id: str) -> dict:
        draft = self.get(draft_id)
        draft["state"] = "discarded"
        with self._lock:
            return self._save(draft)
