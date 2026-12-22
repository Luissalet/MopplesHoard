"""What is already known about the thing on screen, whichever app it is in.

``known(store, data_dir, uri=…, title=…, text=…)`` answers, in one go and without a model:

* ``names``: the people, places, objects and works the text names, each with where it appears, who or what it is and
  its facts of now, so a page can mark them in place;
* ``facts``: the dated facts of the thing itself, with the value they had before;
* ``differs``: figures of this text that another place gives differently (a budget, a date, a telephone), with both
  quotes and their dates, and the value the person settled when there is one;
* ``links``: what it was made from, what was made from it and what was filed about it;
* ``mentions``: passages of other apps about the same names or words;
* ``ahead``: what is dated from now on and has to do with it;
* ``notes``: what the person noted about it, in any app.

:func:`note` files a note about a thing and :func:`settle` says which of two figures holds; both show from then on
wherever the thing, or the places that disagreed, are open. :func:`markdown` writes it all as a dossier with sources.
"""

from __future__ import annotations

import json
import re
import threading
import time
import weakref
from datetime import date
from uuid import uuid4

from ..brain_index import ENTITY
from ..hoard_link.fam_materials import uri_of
from ..hoard_link.fam_related import query_for
from ..store._records import instant, reference
from . import _labels as labels
from .titles import named
from ._figures import compare, figures, label_name
from ._names import SILENT, Names, fold, key_of

__all__ = ["known", "note", "settle", "markdown", "names_of", "PARTS"]

PARTS = ("names", "facts", "differs", "links", "mentions", "ahead", "notes")
MAX_TEXT = 40_000
NOTE_KINDS = ("note", "memory")
#: Links that say two items are about the same thing, so their figures may be compared.
_NEAR = ("derived-from", "about", "pays", "made-for", "digest-of", "transcript-of", "cites", "quotes", "supersedes", "source-of", "part-of")
_QUIET = (*SILENT[:6], "brain-record", "chunk", "skill", "case")
_indexes: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_lock = threading.Lock()


def look_again():
    """Something was written: every index of names is checked on its next use."""
    with _lock:
        for found in list(_indexes.values()):
            found._looked = float("-inf")


def names_of(store) -> Names:
    with _lock:
        found = _indexes.get(store)
        if found is None:
            found = _indexes[store] = Names(store)
    return found.refresh()


def _scope(row):
    return {"sphere": row["sphere"], "project": row["project"] or None, "world": row["world"] or None}


def _clip(text, size):
    text = " ".join(str(text or "").split())
    if len(text) <= size:
        return text
    cut = text[:size]
    return (cut[: cut.rfind(" ")] if cut.rfind(" ") > size // 2 else cut).rstrip(" ,;:") + "…"


def _first_line(text, size=180):
    text = " ".join(_plain(text).split())
    for end in (". ", "; "):
        at = text.find(end)
        if 12 <= at <= size:
            return text[: at + 1]
    return _clip(text, size)


class _Reader:
    """The rows one question needs, read once."""

    def __init__(self, conn, now):
        self.conn, self.now, self._items = conn, now, {}

    def items(self, uris):
        missing = [u for u in dict.fromkeys(uris) if u not in self._items]
        if missing:
            for uri in missing:
                self._items[uri] = None
            for row in self.conn.execute("""
                    SELECT i.uri, i.kind, i.title, i.origin_app, substr(i.text, 1, 6000) AS text, i.meta, i.sphere, i.project, i.world,
                           i.valid_from, i.valid_to, i.recorded_from, i.created_at, i.silenced_at
                    FROM json_each(?) AS k CROSS JOIN items AS i ON i.uri = k.value""", (json.dumps(missing),)):
                self._items[row["uri"]] = row
        return {u: self._items[u] for u in dict.fromkeys(uris) if self._items.get(u) is not None and self._items[u]["silenced_at"] is None}

    def item(self, uri):
        return self.items([uri]).get(uri)

    def text(self, uri, limit=MAX_TEXT):
        row = self.item(uri)
        if row is None:
            return ""
        parts, size = [row["text"]] if row["text"] else [], len(row["text"] or "")
        for chunk in self.conn.execute("SELECT text FROM chunks WHERE document_uri = ? ORDER BY ordinal", (uri,)):
            if size > limit:
                break
            parts.append(chunk["text"])
            size += len(chunk["text"])
        return "\n".join(parts)[:limit]

    def passage(self, uri, locator):
        if locator:
            row = self.conn.execute("SELECT text FROM chunks WHERE document_uri = ? AND locator = ?", (uri, locator)).fetchone()
            if row:
                return row["text"]
        return self.text(uri, 6000)

    def edges(self, uris):
        """``[(from here, other, relation, outgoing, when, label)]`` of the links that hold now, in any scope."""
        out = []
        for near, far in (("from", "to"), ("to", "from")):
            for row in self.conn.execute(f"""
                    SELECT e.{near}_uri AS here, e.{far}_uri AS other, e.rel, e.{far}_label AS label, e.recorded_from
                    FROM json_each(?) AS k CROSS JOIN edges AS e ON e.{near}_uri = k.value
                    WHERE e.valid_from <= ? AND (e.valid_to IS NULL OR ? < e.valid_to) LIMIT 400""", (json.dumps(uris), self.now, self.now)):
                out.append((row["here"], row["other"], labels.norm(row["rel"]), near == "from", row["recorded_from"], row["label"]))
        for near, far, outgoing in (("result", "source", True), ("source", "result", False)):
            for row in self.conn.execute(f"""
                    SELECT e.{near}_uri AS here, e.{far}_uri AS other, e.relation, e.recorded_at
                    FROM json_each(?) AS k CROSS JOIN revision_edges AS e ON e.{near}_uri = k.value LIMIT 200""", (json.dumps(uris),)):
                out.append((row["here"], row["other"], labels.norm(row["relation"]), outgoing, row["recorded_at"], ""))
        return out

    def facts(self, uris):
        rows = self.conn.execute("""
            SELECT f.*, s.payload FROM json_each(?) AS k CROSS JOIN facts AS f ON f.entity_uri = k.value
            JOIN sources AS s ON s.uri = f.source_uri
            WHERE f.recorded_to IS NULL AND f.state IN ('proposed', 'ratified')
            ORDER BY f.valid_from""", (json.dumps(uris),)).fetchall()
        return rows

    def value(self, raw):
        value = json.loads(raw) if isinstance(raw, str) else raw
        target = value.get("entity_uri") if isinstance(value, dict) else None
        if target:
            row = self.item(target)
            return (row["title"] if row else target), target
        if isinstance(value, dict):
            return " · ".join(str(v) for v in value.values() if isinstance(v, (str, int, float))), None
        return ("" if value is None else str(value)), None


def _day(value):
    value = str(value or "")
    return None if value.startswith(("0001", "0000")) or not value else value


def _source_uri(row):
    evidence = json.loads(row["evidence"] or "null")
    if isinstance(evidence, str) and evidence.startswith("hoard://"):
        return evidence
    if isinstance(evidence, dict):
        if str(evidence.get("uri") or "").startswith("hoard://"):
            return evidence["uri"] + (f"#{evidence['locator']}" if evidence.get("locator") else "")
        for cited in evidence.get("citations") or []:
            if isinstance(cited, dict) and str(cited.get("uri") or "").startswith("hoard://"):
                return cited["uri"]
    return None


def _store_facts(reader, uris, lang):
    """The facts of now, each with what it was before and what comes next."""
    groups = {}
    for row in reader.facts(uris):
        groups.setdefault(fold(row["attribute"]), []).append(row)
    out = []
    for rows in groups.values():
        now = [r for r in rows if r["valid_from"] <= reader.now and (r["valid_to"] is None or reader.now < r["valid_to"])]
        past = [r for r in rows if r["valid_to"] is not None and r["valid_to"] <= reader.now]
        seen = set()
        for row in sorted(now, key=lambda r: (r["state"] != "ratified", r["recorded_from"]), reverse=False):
            value, target = reader.value(row["value"])
            if not value or fold(value) in seen:
                continue
            seen.add(fold(value))
            was = []
            for old in reversed(past):
                said = reader.value(old["value"])[0]
                if said and fold(said) != fold(value) and said not in [w["value"] for w in was]:
                    was.append({"value": said, "until": _day(old["valid_to"])})
            figure = row["attribute"].startswith("figure:")
            out.append({"about": row["entity_uri"], "attribute": row["attribute"],
                        "label": label_name(row["attribute"][7:], lang) if figure else labels.fact_label(row["attribute"], lang),
                        "value": value, "to": target, "since": _day(row["valid_from"]), "until": row["valid_to"], "was": was[:3],
                        "settled": row["state"] == "ratified", "source": _source_uri(row), "by": row["by_app"]})
    return out


def _vault_facts(data_dir, idents, lang):
    """The relations of entities of the vault, said from each of them."""
    if not idents or data_dir is None:
        return []
    from ..brain import entities, host
    out = []
    with host.use_data_dir(data_dir):
        owner, names = host.owner_id(), {}

        def name(ident):
            if ident not in names:
                names[ident] = (entities.get_entity(ident) or {}).get("name") or ""
            return names[ident]

        for ident in idents:
            rows = entities.list_relations(owner, entity_id=ident, include_closed=True)
            live = [r for r in rows if r["status"] == "active" and not r["valid_until"]]
            for r in live:
                mine = r["src"] == ident
                other = r["dst"] if mine else r["src"]
                was = [{"value": r2["dst_value"] or name(r2["dst"]), "until": _day(r2["valid_until"])} for r2 in rows
                       if mine and r2["src"] == ident and r2["rel"] == r["rel"] and r2["valid_until"]]
                evidence = next((str(e) for e in r.get("evidence") or [] if str(e).startswith(("note:", "hoard://"))), "")
                out.append({"about": uri_of("mopple", "entity", ident), "attribute": r["rel"], "label": labels.fact_label(r["rel"], lang),
                            "value": (r["dst_value"] or name(r["dst"])) if mine else name(r["src"]), "inverse": not mine,
                            "to": uri_of("mopple", "entity", other) if other else None, "since": _day(r["valid_from"]) if r["valid_from"] != r["asserted_at"] else None,
                            "until": None, "was": was[-3:], "settled": False, "by": "mopple",
                            "source": uri_of("mopple", "note", evidence[5:]) if evidence.startswith("note:") else evidence or None})
        for f in out:
            if f["inverse"]:
                f["said"] = f"{f['value']} {f['label']} {name(_entity_ids([f['about']])[0])}"
    return [f for f in out if f["value"]]


def _plain(text):
    """A passage as it is read: without the marks of its Markdown."""
    text = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or m.group(1), str(text or ""))
    text = re.sub(r"(?m)^\s*\|?[\s:|-]*-{3,}[\s:|-]*$", " ", text)                            # rules and the line under a table's head
    text = re.sub(r"(?m)^\s*(?:#{1,6}\s+|>\s?|[-*+]\s+(?:\[[ xX]\]\s+)?)", "", text)
    text = re.sub(r"(?m)^\s*\||\|\s*$", "", text)
    text = re.sub(r"\s*\|\s*", ", ", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)\s]*\)", r"\1", text)
    text = re.sub(r"(\*\*|__|`+)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
    return re.sub(r"(?m)(?:^|\s)#[^\W\d]\w*\s*$", "", text)


def _entity_ids(uris):
    from urllib.parse import unquote
    return [unquote(u[len(ENTITY):]) for u in uris if u.startswith(ENTITY)]


def _card(reader, thing, spans, data_dir, lang, facts=4):
    """One known thing, as a page shows it when the name is pointed at."""
    uris = [a["uri"] for a in thing["uris"]]
    rows = reader.items(uris)
    best = next((u for u in uris if u in rows and u.startswith(ENTITY)), next((u for u in uris if u in rows), uris[0]))
    line = next((_first_line(rows[u]["text"]) for u in uris if u in rows and str(rows[u]["text"] or "").strip()), "")
    if not line:
        line = _first_line(reader.text(best, 400))
    meta = json.loads(rows[best]["meta"] or "{}") if best in rows else {}
    kind = meta.get("type") or (meta.get("row") or {}).get("type") if best in rows and rows[best]["kind"] == "entity" else None
    found = [*_vault_facts(data_dir, _entity_ids(uris), lang), *_store_facts(reader, uris, lang)] if facts else []
    said, unique = set(), []
    for fact in found:
        key = (fold(fact["label"]), fold(fact["value"]))
        if key not in said:
            said.add(key)
            unique.append(fact)
    return {"name": thing["name"], "uri": best, "kind": kind or next((a["kind"] for a in thing["uris"] if a["uri"] == best), ""),
            "line": line, "spans": spans, "facts": unique[:facts] if facts else [], "uris": [a for a in thing["uris"] if a["uri"] in rows][:8]}


def _ref(reader, uri, *, locator=None, quote=None, label=None):
    row = reader.item(uri)
    try:
        ref = reference(uri)
    except ValueError:
        return None
    app = row["origin_app"] if row else ref.app
    return {"uri": uri, "title": (row["title"] if row else label) or uri, "app": app, "kind": row["kind"] if row else ref.kind,
            "when": _day(row["valid_from"]) if row else None, "recorded": row["recorded_from"] if row else None,
            "scope": _scope(row) if row else None, "held": row is not None,
            **({"locator": locator} if locator else {}), **({"quote": quote} if quote else {})}


def _passages(store, subject_uris, title, text, found, scope, exclude, limit):
    """Hits of other items about the same names or words: ``{uri: {hit, names, score}}``, the best first."""
    pool = {}

    def take(query, weight, name=None, **options):
        try:
            hits = store._recall_details(query, limit=max(12, limit * 3), granularity="passage", per_document=1, dates=True, **scope, **options)["hits"]
        except ValueError:
            return
        for place, hit in enumerate(hits):
            if hit["uri"] in subject_uris or hit["kind"] in _QUIET or hit["uri"].split("/")[2] in exclude:
                continue
            entry = pool.setdefault(hit["uri"], {"hit": hit, "names": set(), "score": 0.0})
            if name:
                entry["names"].add(name)
                if len(hit.get("snippet") or "") > len(entry["hit"].get("snippet") or ""):
                    entry["hit"] = hit
            entry["score"] += weight / (1 + place * 0.15)

    for entry in found[:6]:
        name = entry["thing"]["name"]
        if len(key_of(name)) > 1:
            take(f"{name}", 1.0 if entry["thing"]["strong"] else 0.7, name, match="phrase", order="recent")
    asked = query_for(title, text)
    if asked["query"]:
        take(asked["query"], 0.8, matched_terms=True)
    own = {fold(w) for w in asked["terms"]}
    out = []
    for uri, entry in pool.items():
        matched = {fold(w) for w in entry["hit"].get("matched_terms") or []} & own
        signals = (entry["hit"].get("why") or {}).get("signals") or []
        meaning = any(isinstance(s, dict) and s.get("type") == "vector" and (s.get("similarity") or 0) >= 0.45 for s in signals)
        if entry["names"] or len(matched) >= 2 or meaning:
            entry["score"] += len(matched) * 0.12
            out.append((uri, entry))
    out.sort(key=lambda pair: -pair[1]["score"])
    return out


def known(store, data_dir=None, *, uri="", title="", text="", scope=None, parts=None, limit=6, exclude_app=None, lang="es") -> dict:
    """Everything of the module's description about one thing. ``uri``: its address (its text is read from the memory when
    ``text`` is not given). ``text``: what is on screen, also unsaved. ``scope``: ``{sphere, project?, world?}`` to stay
    in; by default the sphere of the thing when the memory holds it, else every one."""
    started = time.perf_counter()
    lang = "en" if str(lang).lower().startswith("en") else "es"
    wanted = set(parts or PARTS)
    limit = max(1, min(30, int(limit or 6)))
    uri = reference(uri.split("#", 1)[0]).uri if uri else ""
    names = names_of(store)
    now = instant()
    with store._transaction() as conn:
        reader = _Reader(conn, now)
        subject = reader.item(uri) if uri else None
        title = " ".join(str(title or "").split()) or (subject["title"] if subject else "")
        given = bool(str(text or "").strip())
        text = str(text or "")[:MAX_TEXT] if given else reader.text(uri) if subject else ""
        if not (uri or title or text.strip()):
            raise ValueError("Say what to look up: uri, title or text.")
        space = (subject["project"], subject["world"]) if subject else ((scope or {}).get("project") or "", (scope or {}).get("world") or "") if scope else None
        if scope:
            reading = {"scope": scope}
        elif subject:
            reading = {"scope": {"sphere": subject["sphere"]}, "scope_mode": "sphere"}
        else:
            reading = {"scope_mode": "all"}
        me = names.thing(uri) if uri else None
        in_title, in_text = names.find(title, space=space), names.find(text, space=space)
        spans = {id(e["thing"]): e["spans"] for e in in_text}
        found = [e for e in [*in_title, *(t for t in in_text if id(t["thing"]) not in {id(x["thing"]) for x in in_title})]
                 if e["thing"] is not me and e["thing"]["key"] != key_of(title)]
        own = [a["uri"] for a in me["uris"]] if me and me["strong"] else [uri] if uri else []
        exclude = {str(a).lower() for a in ([exclude_app] if isinstance(exclude_app, str) else exclude_app or []) if a}
        out = {"ok": True, "subject": _ref(reader, uri) if uri else None, "title": title}

        shown = [e for e in found if any(a["uri"] not in own for a in e["thing"]["uris"])]
        if "names" in wanted:
            out["names"] = [_card(reader, e["thing"], spans.get(id(e["thing"]), []), data_dir, lang) for e in shown[:24]]
        if "facts" in wanted:
            out["facts"] = [*_store_facts(reader, own, lang), *_vault_facts(data_dir, _entity_ids(own), lang)] if own else []

        edges = reader.edges(own) if own else []
        linked, notes, seen = [], [], set()
        for _here, other, rel, outgoing, _when, label in edges:
            if other in seen or other in own:
                continue
            row = reader.item(other)
            if row is None and rel in ("mentions", "wikilink"):
                continue
            seen.add(other)
            if row is not None and row["kind"] in _QUIET:
                continue
            if rel == "about" and not outgoing and row is not None and row["kind"] in NOTE_KINDS:
                notes.append({**_ref(reader, other), "text": _clip(row["text"], 600)})
                continue
            ref = _ref(reader, other, label=label)
            if ref:
                linked.append({**ref, "rel": rel, "outgoing": outgoing, "label": labels.link_label(rel, outgoing, lang),
                               "line": _first_line(row["text"] or reader.text(other, 300)) if row else ""})
        linked.sort(key=lambda r: (r["rel"] in ("mentions", "wikilink"), not r["held"], [-ord(c) for c in str(r["when"] or "")[:19]]))
        if "links" in wanted:
            out["links"] = [r for r in linked if r["app"] not in exclude or r["rel"] not in ("mentions", "wikilink")][:max(12, limit * 2)]
        if "notes" in wanted:
            out["notes"] = sorted(notes, key=lambda n: str(n["recorded"] or ""), reverse=True)[:12]

        hits = []
        if wanted & {"mentions", "differs"}:
            skip = {*own, *(n["uri"] for n in notes), *(u for e in shown for u in (a["uri"] for a in e["thing"]["uris"]) if e["thing"]["strong"])}
            hits = _passages(store, skip, title, text, found, reading, () if "differs" in wanted else exclude, limit)
        if "mentions" in wanted:
            already = {r["uri"] for r in linked}
            out["mentions"] = [
                {**_ref(reader, u, locator=e["hit"].get("locator"), quote=_quote(reader.passage(u, e["hit"].get("locator")), found, title)),
                 "names": sorted(e["names"])}
                for u, e in hits if u not in already and u.split("/")[2] not in exclude][:limit]
        if "differs" in wanted:
            out["differs"] = _differs(reader, own, title, text, linked, hits, found, lang)
        if "ahead" in wanted:
            out["ahead"] = _ahead(reader, names, own, me, found, title, space)
    out = named(out)
    out["took_ms"] = round((time.perf_counter() - started) * 1000)
    return out


def _quote(text, found, title, size=260):
    """The part of a passage around the first name it shares with what is on screen."""
    flat = " ".join(_plain(text).split())
    if len(flat) <= size:
        return flat
    low, at = fold(flat), -1
    if len(low) == len(flat):
        for name in [*(e["thing"]["name"] for e in found), *[w for w in str(title or "").split() if len(w) > 4]]:
            at = low.find(fold(name))
            if at >= 0:
                break
    start = max(0, at - size // 3) if at > size // 2 else 0
    if start:
        start = flat.find(" ", start) + 1
    return ("…" if start else "") + _clip(flat[start:], size)


def _differs(reader, own, title, text, linked, hits, found, lang):
    here = figures(text, title)
    if not here:
        return []
    near = {r["uri"]: None for r in linked if r["rel"] in _NEAR and r["held"]}
    for uri, entry in hits:
        strong = [n for n in entry["names"] if len(key_of(n)) > 1]
        row = reader.item(uri)
        if row is not None and (strong or len({*key_of(row["title"])} & {w for w in key_of(title) if len(w) > 3}) >= 2):
            near.setdefault(uri, entry["hit"].get("locator"))
    there = []
    for uri, locator in list(near.items())[:24]:
        row = reader.item(uri)
        if row is None or row["kind"] in _QUIET:
            continue
        rows = figures(reader.text(uri, 12_000), row["title"])
        if rows:
            there.append((_ref(reader, uri), rows))
    out = compare(here, there)
    settled = {}
    for fact in _store_facts(reader, [*own, *(s["uri"] for s, _ in there)], lang):
        if fact["settled"] and fact["attribute"].startswith("figure:"):
            settled.setdefault(fact["attribute"][7:], fact)
    for row in out:
        row["name"] = label_name(row["label"], lang)
        row["there"].sort(key=lambda r: str(r["when"] or ""), reverse=True)
        fact = settled.get(row["label"])
        if fact:
            row["settled"] = {"value": fact["value"], "since": fact["since"], "source": fact["source"]}
    # Settled the way this text says: nothing left to look at.
    return [r for r in out if not (r.get("settled") and fold(r["settled"]["value"]) == fold(r["here"]["shown"]))]


def _ahead(reader, names, own, me, found, title, space, days=400):
    """Dated items from now on that name the thing, or something it names."""
    mine = {id(e["thing"]) for e in found} | ({id(me)} if me else set())
    words = {w for w in key_of(title) if len(w) > 3}
    out = []
    for row in reader.conn.execute("""
            SELECT uri, title, substr(text, 1, 800) AS text, valid_from FROM items
            WHERE valid_from > ? AND silenced_at IS NULL ORDER BY valid_from LIMIT 300""", (reader.now,)):
        if row["uri"] in own:
            continue
        shared = {id(e["thing"]) for e in names.find(f"{row['title']}\n{row['text']}", space=space)} & mine
        if shared or len(words & set(key_of(row["title"]))) >= 2:
            ref = _ref(reader, row["uri"])
            out.append({**ref, "date": row["valid_from"], "line": _first_line(row["text"])})
        if len(out) >= 6:
            break
    return out


# ---------------------------------------------------------------------------------------------------------------------
# what the person adds
# ---------------------------------------------------------------------------------------------------------------------

def _scope_of(store, uri):
    scopes = store.item_scopes(uri) if uri else []
    return scopes[0] if scopes else None


def note(store, *, uri, text, title="", about="", by_app="") -> dict:
    """File a note about ``uri``, in the scope of that thing. It shows from then on wherever the thing is open."""
    text = str(text or "").strip()
    if not text:
        raise ValueError("The note is empty.")
    uri = reference(str(uri).split("#", 1)[0]).uri
    scope = _scope_of(store, uri)
    ident = uri_of("mopple", "note", uuid4().hex)
    label = about or title
    first = text.splitlines()[0].strip()
    row = store.put_item(ident, "note", _clip(first, 90) if not title or title == about else title, text, scope=scope,
                         source={"uri": uri, "kind": "note"}, meta={"about": uri, "about_title": label}, by_app=by_app or "mopple")
    store.link(ident, uri, "about", to_label=label, by_app="mopple", scope=scope)
    names_of(store).refresh(force=True)
    return {"uri": ident, "title": row["title"], "text": row["text"], "about": uri, "recorded": row["recorded_from"]}


def settle(store, *, label, value, uris, source="", by_app="") -> dict:
    """Say which value of a figure holds for these things. The others stay where they are and show as out of date."""
    label, value = str(label or "").strip(), str(value or "").strip()
    if not label or not value or not uris:
        raise ValueError("Say the figure, its value and the things it is about.")
    done = []
    for uri in dict.fromkeys(reference(str(u).split("#", 1)[0]).uri for u in uris):
        store.put_fact(uri, f"figure:{label}", value, state="ratified", scope=_scope_of(store, uri),
                       evidence=source or None, by_app=by_app or "mopple")
        done.append(uri)
    return {"label": label, "value": value, "uris": done}


# ---------------------------------------------------------------------------------------------------------------------
# as a document
# ---------------------------------------------------------------------------------------------------------------------

_MONTHS = {"es": "ene feb mar abr may jun jul ago sep oct nov dic".split(), "en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()}


def day(value, lang="es") -> str:
    try:
        when = date.fromisoformat(str(value)[:10])
    except ValueError:
        return ""
    month = _MONTHS[lang][when.month - 1]
    return f"{when.day} {month} {when.year}"


def markdown(found, lang="es") -> str:
    """The answer of :func:`known` as a dossier with its sources."""
    es = lang != "en"
    lang = "es" if es else "en"
    out = [f"# {found.get('title') or (found.get('subject') or {}).get('title') or ('Lo que se sabe' if es else 'What is known')}", ""]

    def section(name, lines):
        if lines:
            out.extend([f"## {name}", "", *lines, ""])

    def place(row):
        when = day(row.get("when"), lang)
        return f"[{row['title']}]({row['uri']})" + (f", {when}" if when else "")

    def fact(row):
        was = "; ".join(f"{w['value']}" + (f" ({'hasta' if es else 'until'} {day(w['until'], lang)})" if day(w["until"], lang) else "") for w in row["was"])
        since = day(row.get("since"), lang)
        said = row.get("said") or f"{row['label']}: {row['value']}"
        return said + (f" ({'desde' if es else 'since'} {since})" if since else "") + (f". {'Antes' if es else 'Before'}: {was}" if was else "")

    section("Datos" if es else "Facts", [f"- {fact(f)}" for f in found.get("facts") or []])
    section("No cuadra" if es else "Does not match", [
        f"- **{d['name']}**: {'aquí' if es else 'here'} {d['here']['shown']}; " + "; ".join(f"{t['shown']} {'en' if es else 'in'} {place(t)}" for t in d["there"][:4])
        for d in found.get("differs") or []])
    section("Quién y qué" if es else "Who and what", [
        f"- **{n['name']}**. {n['line']}" + (" " + "; ".join(fact(f) for f in n["facts"]) + "." if n["facts"] else "") for n in found.get("names") or []])
    section("Por delante" if es else "Ahead", [f"- {day(a['date'], lang)}: {a['title']}. {a['line']}" for a in found.get("ahead") or []])
    section("Lo que se conserva y se descarta aquí" if es else "What is kept and discarded here", [f"- {line}" for line in found.get("prefers") or []])
    section("Notas" if es else "Notes", [f"- {n['text']}" for n in found.get("notes") or []])
    section("De dónde sale y qué salió" if es else "Where it comes from and what came of it", [f"- {r['label']}: {place(r)}" for r in found.get("links") or []])
    section("También aparece en" if es else "Also in", [f"- {place(m)}\n  > {m.get('quote') or ''}" for m in found.get("mentions") or []])
    return "\n".join(out).strip() + "\n"
