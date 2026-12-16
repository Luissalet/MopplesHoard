"""What was made from a source, step by step, and what would have to be updated when the source changes.

The chain is read from everything the memory records about where things come from, in every scope:

* the links between revisions (``revision_edges``), which name the revision each work used;
* the links between items whose relation means «made from» (``derived_from``, ``digest_of``, ``uses_dataset``,
  ``source_of``...; see ``MADE_FROM`` and ``MAKES``), which carry a date;
* the origin an item declares when it is written (its ``source``), a note with its quote included;
* the reading lists that hold the source.

Each work says whether it was made from what the source is now:

``update``   its source has a later revision than the one it used, or another took its place.
``after``    its own source has not changed, but something before it in the chain has to be updated first.
``check``    no revision was recorded, and the memory recorded a change in the source after the work was made.
``current``  made from what the source is now.
``unknown``  the memory does not hold the source or no date or revision tells.

With ``assume_changed`` the source counts as changed now: everything made from it is ``update`` or ``after``.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from hashlib import sha256
from urllib.parse import urlencode

from ._records import dump, instant, reference, row_scope
from ._reading_lists import PREFIX as LISTS
from ._revisions import normalized_ref

#: Relations of a link ``from -> to`` where ``from`` was made from ``to``.
MADE_FROM = ("derived-from", "cites", "quotes", "based-on", "digest-of", "layers-of", "article-of", "summary-of",
             "transcript-of", "translation-of", "generated-from", "rendered-from", "extracted-from", "copy-of",
             "supported-by", "depends-on", "uses-dataset", "uses", "configured-by", "captured-source",
             "primary-source", "source", "proposal", "documented-in")
#: Relations of a link ``from -> to`` where ``to`` was made from ``from``.
MAKES = ("source-of", "transcript", "used-in", "feeds", "input-of", "cited-by")
#: A source counts as changed after a work only past this margin: an import writes both in one go, in any order.
MARGIN_S = 120
#: The states of a work, the one that counts when it has several sources first; ``replaced`` is a work another took over.
STATES = ("update", "after", "check", "unknown", "current")
PENDING = ("update", "after", "check")
DEPTH, MAX_DEPTH, LIMIT, MAX_LIMIT = 6, 12, 300, 1000
#: Rows of one app's version history, which no one updates.
_SILENT_KINDS = ("history", "brain-record", "migration-record", "migration", "refresh-status")

_REL = "replace(lower(e.rel), '_', '-')"
_ORIGIN = ("CASE json_type(payload) WHEN 'object' THEN json_extract(payload, '$.uri') "
           "WHEN 'text' THEN json_extract(payload, '$') END")
#: Created with the rest of the schema when missing: who declares this address as its origin, in two lookups.
INDEXES = f"""
        CREATE INDEX IF NOT EXISTS sources_origin ON sources({_ORIGIN});
        CREATE INDEX IF NOT EXISTS items_source ON items(source_uri);
"""


def _marks(values):
    return ", ".join(f"'{value}'" for value in values)


def _cards(conn, uris):
    """``{uri: card}`` of the items the memory holds, hidden ones included."""
    rows = conn.execute("""
        SELECT i.uri, i.kind, i.title, i.origin_app, i.sphere, i.project, i.world, i.recorded_from, i.silenced_at,
               i.meta ->> '$.revision' IS NOT NULL OR d.revision IS NOT NULL AS named,
               coalesce(cast(i.meta ->> '$.revision' AS TEXT), d.revision, i.recorded_from) AS revision
        FROM json_each(?) AS k CROSS JOIN items AS i ON i.uri = k.value LEFT JOIN documents AS d ON d.uri = i.uri
    """, (json.dumps(sorted(set(uris))),)).fetchall()
    return {row["uri"]: row for row in rows}


def _steps(conn, uris):
    """Every recorded step out of ``uris``: ``{source, work, relation, used, made, locator, ...}``."""
    frontier, steps = json.dumps(sorted(uris)), []
    for row in conn.execute("""
            SELECT e.* FROM json_each(?) AS k CROSS JOIN revision_edges AS e ON e.source_uri = k.value
            WHERE e.relation != 'supersedes' ORDER BY e.sequence""", (frontier,)):
        steps.append({"source": row["source_uri"], "work": row["result_uri"], "relation": row["relation"],
                      "used": row["source_revision"], "made_revision": row["result_revision"],
                      "made": row["recorded_at"], "locator": row["source_locator"], "by": "revision",
                      "work_locator": row["result_locator"], "label": None, "source_label": None,
                      "scope": (row["sphere"], row["project"], row["world"])})
    now = instant()
    for near, far, relations in (("to", "from", MADE_FROM), ("from", "to", MAKES)):
        for row in conn.execute(f"""
                SELECT e.*, {_REL} AS relation FROM json_each(?) AS k CROSS JOIN edges AS e ON e.{near}_uri = k.value
                WHERE {_REL} IN ({_marks(relations)}) AND e.valid_from <= ? AND (e.valid_to IS NULL OR ? < e.valid_to)
                """, (frontier, now, now)):
            steps.append({"source": row[f"{near}_uri"], "work": row[f"{far}_uri"],
                          "relation": row["relation"].replace("-", "_"), "used": None, "made_revision": None,
                          "made": row["recorded_from"], "locator": None, "by": "link", "work_locator": None,
                          "label": row[f"{far}_label"] or None, "source_label": row[f"{near}_label"] or None,
                          "scope": row_scope(row)})
    for row in conn.execute(f"""
            SELECT k.value AS origin, s.payload, i.uri, i.recorded_from, i.sphere, i.project, i.world
            FROM json_each(?) AS k CROSS JOIN sources AS s ON {_ORIGIN.replace('payload', 's.payload')} = k.value
            CROSS JOIN items AS i ON i.source_uri = s.uri WHERE i.uri != k.value""", (frontier,)):
        payload = json.loads(row["payload"])
        payload = payload if isinstance(payload, dict) else {}
        steps.append({"source": row["origin"], "work": row["uri"],
                      "relation": "cites" if payload.get("kind") == "citation" else "derived_from",
                      "used": payload.get("revision") if isinstance(payload.get("revision"), str) else None,
                      "made_revision": None, "made": row["recorded_from"], "locator": payload.get("locator"),
                      "by": "origin", "work_locator": None, "label": None, "source_label": None,
                      "scope": row_scope(row)})
    return steps


def _lists(conn, uri):
    """The reading lists that hold ``uri``."""
    found = []
    for row in conn.execute("SELECT uri, name, items, recorded_from FROM shelves WHERE uri GLOB ?", (LISTS + "*",)):
        try:
            entries = json.loads(row["items"])
        except (TypeError, ValueError):
            continue
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict) and entry.get("uri") == uri:
                found.append((row, entry))
                break
    return found


def _late(changed, made):
    """Whether ``changed`` is later than ``made`` past the margin."""
    from datetime import datetime
    try:
        return (datetime.fromisoformat(changed) - datetime.fromisoformat(made)).total_seconds() > MARGIN_S
    except (TypeError, ValueError):
        return False


def _versions(conn, uri, current):
    """The revisions of ``uri`` the memory has heard of, newest first, and the address that replaced it, if any."""
    seen, replaced, replaces = {}, {}, None
    for row in conn.execute("""SELECT * FROM revision_edges WHERE source_uri = ? OR result_uri = ? ORDER BY sequence""",
                            (uri, uri)):
        for side in ("source", "result"):
            if row[f"{side}_uri"] == uri:
                entry = seen.setdefault(row[f"{side}_revision"], {"first_seen": row["recorded_at"], "works": 0})
                if side == "source" and row["relation"] != "supersedes":
                    entry["works"] += 1
        if row["relation"] == "supersedes" and row["source_uri"] == uri:
            replaced[row["source_revision"]] = {"uri": row["result_uri"], "revision": row["result_revision"]}
    if current is not None:
        seen.setdefault(current["revision"], {"first_seen": current["recorded_from"], "works": 0})
        latest = current["revision"]
    else:
        latest = list(seen)[-1] if seen else None
        while latest in replaced and replaced[latest]["uri"] == uri and replaced[latest]["revision"] != latest:
            step = replaced.pop(latest)
            latest = step["revision"]
    if latest in replaced and replaced[latest]["uri"] != uri:
        replaces = replaced[latest]
    versions = [{"revision": revision, "state": "current" if revision == latest and not replaces else "replaced",
                 "replaced_by": replaced.get(revision), **entry} for revision, entry in seen.items()]
    versions.sort(key=lambda version: version["first_seen"] or "", reverse=True)
    versions.sort(key=lambda version: version["revision"] != latest)
    return versions, latest, replaces


def _revision_now(used, card, newest):
    """What to compare the revision a work used with: the one the source names now. A source that names none is known
    by the moment the memory recorded it, or by the last revision a link mentioned."""
    if card is None:
        return newest
    if card["named"] or used[:4].isdigit() and "T" in used:
        return card["revision"]
    return newest


def _name(uri):
    return uri.rsplit("/", 1)[-1]


def impact(store, *, uri, revision=None, locator=None, scope=None, depth=DEPTH, limit=LIMIT, assume_changed=False,
           only_pending=False, resolve=True) -> dict:
    """The works made from ``uri``, nearest first, grouped by project, with the state of each."""
    for name, value, top in (("depth", depth, MAX_DEPTH), ("limit", limit, MAX_LIMIT)):
        if type(value) is not int or not 1 <= value <= top:
            raise ValueError(f"{name} must be an integer from 1 to {top}")
    found = _find(store, uri)
    if found.get("candidates") is not None:
        return found
    root = normalized_ref({"uri": found["uri"], "revision": revision, "locator": locator or found.get("locator")},
                          optional_revision=True)
    wanted = None
    if scope is not None:
        wanted = tuple(value or "" for value in (scope.get("sphere"), scope.get("project"), scope.get("world")))
    with store._transaction() as conn:
        base = _cards(conn, [root["uri"]]).get(root["uri"])
        versions, latest, replaced_by = _versions(conn, root["uri"], base)
        nodes, order, frontier, cut = {}, [], {root["uri"]}, False
        cards = {root["uri"]: base} if base is not None else {}
        for level in range(1, depth + 1):
            steps = _steps(conn, frontier)
            if level == 1 and root["locator"]:
                steps = [step for step in steps if step["locator"] in (None, root["locator"])]
            if level == 1 and root["revision"]:
                # Every step of the works that used it: one made again from a later revision is up to date.
                users = {step["work"] for step in steps if step["used"] in (None, root["revision"])}
                steps = [step for step in steps if step["work"] in users]
            steps = [step for step in steps if step["work"] != root["uri"] and (
                wanted is None or all(not want or want == have for want, have in zip(wanted, step["scope"])))]
            cards.update(_cards(conn, {step["work"] for step in steps} - cards.keys()))
            frontier = set()
            for step in steps:
                work = step["work"]
                card = cards.get(work)
                if card is not None and (card["silenced_at"] is not None or card["kind"] in _SILENT_KINDS):
                    continue
                if work not in nodes:
                    if len(nodes) >= limit:
                        cut = True
                        continue
                    nodes[work] = {"depth": level, "steps": []}
                    order.append(work)
                    frontier.add(work)
                if nodes[work]["depth"] == level:
                    nodes[work]["steps"].append(step)
            if not frontier:
                break
        else:
            cut = cut or bool(frontier)
        newest = {}                       # the last revision a link mentioned, for the sources that name none
        for source in {step["source"] for node in nodes.values() for step in node["steps"]}:
            if cards.get(source) is None or not cards[source]["named"]:
                newest[source] = _versions(conn, source, None)[1]
        replaced = {work: _versions(conn, work, cards.get(work))[2] for work in order}
        lists = _lists(conn, root["uri"])

    states, works = {}, []
    for work in order:
        node, card = nodes[work], cards.get(work)
        # The last step from each source is the one that counts: an earlier one was made with an earlier revision.
        last = {}
        for step in node["steps"]:
            kept = last.get(step["source"])
            if kept is None or (step["by"] == "revision", step["made"] or "") >= (
                    kept["by"] == "revision", kept["made"] or ""):
                last[step["source"]] = step
        verdicts = {}
        for source, step in last.items():
            origin = cards.get(source)
            now_at = _revision_now(step["used"], origin, newest.get(source)) if step["used"] else None
            made = max(step["made"] or "", card["recorded_from"] if card is not None and step["by"] != "revision" else "")
            if assume_changed and source == root["uri"]:
                verdict = "update"
            elif step["used"] and now_at:
                verdict = "current" if step["used"] == now_at else "update"
            elif origin is not None and made:
                verdict = "check" if _late(origin["recorded_from"], made) else "current"
            else:
                verdict = "unknown"
            if source == root["uri"] and replaced_by and verdict != "update":
                verdict = "update"
            if verdict != "update" and states.get(source) in ("update", "after"):
                verdict = "after"
            verdicts[source] = verdict
        state = next((name for name in STATES[:-1] if name in verdicts.values()), "current")
        if replaced[work]:
            state = "replaced"
        states[work] = state
        via = next((source for source, verdict in verdicts.items() if verdict == state), next(iter(last)))
        step = last[via]
        origin = cards.get(via)
        place = row_scope(card) if card is not None else step["scope"]
        works.append({
            "uri": work, "title": (card["title"] if card is not None else step["label"]) or _name(work),
            "kind": card["kind"] if card is not None else reference(work).kind, "named": bool(card or step["label"]),
            "app": reference(work).app, "in_memory": card is not None,
            "scope": {"sphere": place[0], "project": place[1] or None, "world": place[2] or None},
            "state": state, "depth": node["depth"], "relation": step["relation"],
            "via": {"uri": via, "title": (origin["title"] if origin is not None else step["source_label"]) or _name(via)},
            "used_revision": step["used"], "source_revision": origin["revision"] if origin is not None else newest.get(via),
            "revision": card["revision"] if card is not None else step["made_revision"],
            "locator": step["work_locator"], "made_at": step["made"], "replaced_by": replaced[work],
        })
    works += [{
        "uri": row["uri"], "title": row["name"], "kind": "reading-list", "app": "mopple", "in_memory": True,
        "scope": {"sphere": "personal", "project": None, "world": None},
        "state": "update" if assume_changed or (entry.get("revision") and latest and entry["revision"] != latest) else "current",
        "depth": 1, "relation": "cites", "via": {"uri": root["uri"], "title": base["title"] if base else _name(root["uri"])},
        "used_revision": entry.get("revision"), "source_revision": latest, "revision": None, "locator": None,
        "made_at": row["recorded_from"], "replaced_by": None,
    } for row, entry in lists if wanted is None]

    counts = Counter(work["state"] for work in works)
    if only_pending:
        works = [work for work in works if work["state"] in PENDING]
    if resolve:
        _addresses(works)
    for work in works:
        work.pop("named", None)
    return {
        "source": {
            **root, "title": base["title"] if base is not None else _name(root["uri"]),
            "kind": base["kind"] if base is not None else reference(root["uri"]).kind, "app": reference(root["uri"]).app,
            "in_memory": base is not None, "current_revision": latest,
            "changed_at": base["recorded_from"] if base is not None else None,
            "state": "replaced" if replaced_by or (root["revision"] and latest and root["revision"] != latest) else "current",
            "replaced_by": replaced_by, "versions": versions[:20], "memory_url": _page(root["uri"]),
        },
        "assume_changed": bool(assume_changed),
        "summary": {"works": sum(counts.values()), "pending": sum(counts[name] for name in PENDING),
                    **{name: counts[name] for name in (*STATES, "replaced")}},
        "projects": _by_project(works), "truncated": cut,
    }


_WEIGHT = {"update": 0, "after": 1, "check": 2, "unknown": 3, "current": 4, "replaced": 5}


def _by_project(works):
    groups = {}
    for work in works:
        project = work["scope"]["project"]
        key = (work["scope"]["sphere"], project or "")
        groups.setdefault(key, []).append(work)
    names = project_names() if any(project for _, project in groups) else {}
    out = []
    for (sphere, project), rows in groups.items():
        rows.sort(key=lambda work: (_WEIGHT[work["state"]], work["depth"], work["title"].casefold()))
        owner, _, rest = project.partition(":")
        name = names.get(project) or (names.get(rest) if rest else None)
        out.append({"sphere": sphere, "project": project or None, "name": name,
                    "app": owner if rest and not name else None,
                    "pending": sum(work["state"] in PENDING for work in rows), "works": rows})
    out.sort(key=lambda group: (-group["pending"], group["project"] is None, -len(group["works"])))
    return out


def _find(store, text):
    """The address asked, or the items a path, a file name or a title may mean: ``{"uri"}`` or ``{"candidates"}``."""
    text = str(text or "").strip().strip('"')
    if not text:
        raise ValueError("Name a hoard:// address, a file or a title")
    if text.startswith("hoard://"):
        address, _, anchor = text.partition("#")
        from urllib.parse import unquote
        return {"uri": reference(address).uri, "locator": unquote(anchor) or None}
    path = dump(text)[1:-1]
    name = text.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    skip = _marks(_SILENT_KINDS)
    with store._transaction() as conn:
        rows = conn.execute(f"""
            SELECT i.uri FROM items AS i WHERE i.title = ? COLLATE NOCASE AND i.silenced_at IS NULL
              AND i.kind NOT IN ({skip}) LIMIT 20""", (text,)).fetchall()
        if not rows and any(mark in text for mark in "/\\."):
            for wanted in dict.fromkeys((path, dump(name)[1:-1])):
                rows = conn.execute(f"""
                    SELECT i.uri FROM sources AS s CROSS JOIN items AS i ON i.source_uri = s.uri
                    WHERE instr(s.payload, ?) AND i.silenced_at IS NULL AND i.kind NOT IN ({skip}) LIMIT 20""",
                                    (wanted,)).fetchall()
                if rows:
                    break
    uris = list(dict.fromkeys(row["uri"] for row in rows))
    if len(uris) == 1:
        return {"uri": uris[0]}
    if not uris:
        hits = store.recall_details(text, limit=12, match="all", with_title=True, scope_mode="all", freshness=False)["hits"]
        uris = list(dict.fromkeys(hit["uri"] for hit in hits if hit["kind"] not in _SILENT_KINDS))
    with store._transaction() as conn:
        cards = _cards(conn, uris)
    return {"query": text, "candidates": [{
        "uri": uri, "title": cards[uri]["title"] or _name(uri), "kind": cards[uri]["kind"], "app": cards[uri]["origin_app"],
        "scope": dict(zip(("sphere", "project", "world"), (part or None for part in row_scope(cards[uri])))),
    } for uri in uris if uri in cards]}


#: Kinds of work a person makes again. The rest (captures, aliases, proposals...) follow their app on their own.
_REDONE = ("chart", "deck", "digest", "document", "dossier", "figure", "memory", "model", "note", "post",
           "presentation", "report", "video")
#: Steps an app does by itself each time: they do not make a source stale.
_AUTOMATIC = ("layers-of", "article-of", "transcript", "captured-source", "primary-source")


def stale(store, *, limit=20) -> dict:
    """The sources that changed after something was made from them, those with a recorded revision first."""
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be an integer from 1 to 200")
    pairs = {}                                           # {(source, work): whether a revision tells}
    with store._transaction() as conn:
        last = {}
        for row in conn.execute("""SELECT source_uri, source_revision, result_uri FROM revision_edges
                                   WHERE relation != 'supersedes' ORDER BY sequence"""):
            last[row["source_uri"], row["result_uri"]] = row["source_revision"]
        cards = _cards(conn, {uri for pair in last for uri in pair})
        for (source, work), used in last.items():
            card = cards.get(source)
            newest = None if card is not None and card["named"] else _versions(conn, source, None)[1]
            if _revision_now(used, card, newest) not in (None, used):
                pairs[source, work] = True
        kinds = _marks(_REDONE)
        for near, far, relations in (("to", "from", MADE_FROM), ("from", "to", MAKES)):
            for row in conn.execute(f"""
                    SELECT s.uri AS source, w.uri AS work, s.recorded_from AS changed,
                           max(e.recorded_from, w.recorded_from) AS made
                    FROM edges AS e CROSS JOIN items AS s ON s.uri = e.{near}_uri CROSS JOIN items AS w ON w.uri = e.{far}_uri
                    WHERE {_REL} IN ({_marks(name for name in relations if name not in _AUTOMATIC)})
                      AND w.kind IN ({kinds}) AND e.valid_to IS NULL
                      AND s.silenced_at IS NULL AND w.silenced_at IS NULL AND s.recorded_from > w.recorded_from
                    """):
                if (row["source"], row["work"]) not in last and _late(row["changed"], row["made"]):
                    pairs.setdefault((row["source"], row["work"]), False)
        cards.update(_cards(conn, {source for source, _ in pairs} - cards.keys()))
    found = {}
    for (source, _), sure in pairs.items():
        entry = found.setdefault(source, {"works": 0, "sure": 0})
        entry["works"] += 1
        entry["sure"] += sure
    rows = [{"uri": source, "title": cards[source]["title"] if source in cards else _name(source),
             "kind": cards[source]["kind"] if source in cards else reference(source).kind, "app": reference(source).app,
             "changed_at": cards[source]["recorded_from"] if source in cards else None, **entry}
            for source, entry in found.items()]
    rows.sort(key=lambda row: row["changed_at"] or "", reverse=True)
    rows.sort(key=lambda row: -row["sure"])
    return {"sources": rows[:limit], "total": len(rows)}


def mark_updated(store, *, work_uri, source_uri, request_id=None) -> dict:
    """Record that a work was brought up to date with what its source is now."""
    work_uri, source_uri = reference(work_uri).uri, reference(source_uri).uri
    with store._transaction() as conn:
        cards = _cards(conn, [work_uri, source_uri])
        source = cards[source_uri]["revision"] if source_uri in cards else _versions(conn, source_uri, None)[1]
        if source is None:
            raise ValueError("The memory knows no revision of that source")
        work = cards[work_uri]["revision"] if work_uri in cards else _versions(conn, work_uri, None)[1] or instant()
        scope = row_scope(cards.get(work_uri) or cards.get(source_uri)) if cards else ("personal", "", "")
    key = request_id or "updated:" + sha256(dump([source_uri, source, work_uri, work]).encode("utf-8")).hexdigest()[:40]
    return store.link_revision(
        request_id=key, scope={"sphere": scope[0], "project": scope[1] or None, "world": scope[2] or None},
        source={"uri": source_uri, "revision": source}, result={"uri": work_uri, "revision": work},
        relation="derived_from")


# ---- names and addresses the hub knows ---------------------------------------------------------------------------

_KEEP_S = 600.0
_names: tuple[float, dict] = (0.0, {})
_open: dict[str, tuple[float, dict]] = {}
_open_lock = threading.Lock()


def project_names() -> dict:
    """``{project id: title}`` of the family's projects, as the hub names them; empty when it does not answer."""
    global _names
    read, names = _names
    if names and time.monotonic() - read < _KEEP_S:
        return names
    try:
        from ..hoard_link import family
        from ..hoard_link._hubclient import fetch
        status, body = fetch(f"{family._hub()}/api/agora/spaces", timeout=2.5, headers=family._headers())
        if status == 200 and isinstance(body, dict):
            fresh = {}
            for space in body.get("spaces") or ():
                for key in (space.get("id"), space.get("project_id")):
                    if key and space.get("title"):
                        fresh.setdefault(str(key), str(space["title"]))
            _names = time.monotonic(), fresh
            return fresh
    except Exception:  # noqa: BLE001 - the ids are shown instead
        pass
    return names


def _page(uri):
    """This app's own page for an address."""
    from ..settings import get_settings
    base = f"http://127.0.0.1:{get_settings().port}"
    if uri.startswith(LISTS):
        return f"{base}/reading-lists?{urlencode({'list': uri.removeprefix(LISTS)})}"
    return f"{base}/item?{urlencode({'uri': uri})}"


def _ask_hub(uri, locator, named):
    """``(where the app opens it, the title its app gives it when the memory has none)``."""
    from ._open import describe, open_target
    return open_target(uri, locator, timeout_s=3.5), None if named else describe(uri)


def _addresses(works, *, budget_s=4.5, most=80):
    """Give each work ``memory_url`` and ``open_url`` (where its own app opens it, as the hub says), and the title its
    app knows to those the memory does not hold."""
    now, missing = time.monotonic(), []
    for work in works:
        named = work.pop("named", True)
        work["memory_url"] = _page(work["uri"]) if work["in_memory"] else None
        work["open_url"] = work["open_exact"] = None
        if work["app"] == "mopple":
            continue
        with _open_lock:
            kept = _open.get(work["uri"])
        if kept and now - kept[0] < _KEEP_S:
            work["open_url"], work["open_exact"] = kept[1]["url"], kept[1]["exact"]
            work["title"] = kept[1]["title"] or work["title"]
        elif len(missing) < most:
            missing.append((work, named))
    if not missing:
        return
    pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="mopple-open")
    futures = {pool.submit(_ask_hub, work["uri"], work["locator"], named): work for work, named in missing}
    done, _ = wait(futures, timeout=budget_s)
    pool.shutdown(wait=False, cancel_futures=True)
    for future in done:
        (answer, title), work = future.result(), futures[future]
        work["title"] = title or work["title"]
        if answer.get("ok"):
            work["open_url"], work["open_exact"] = answer["url"], bool(answer.get("exact"))
            with _open_lock:
                _open[work["uri"]] = now, {"url": answer["url"], "exact": bool(answer.get("exact")), "title": title}
