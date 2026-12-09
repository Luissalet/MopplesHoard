"""What the store recorded last, without a query, and the short card of items named by URI.

``recent`` lists the items recorded (written or rewritten) since a moment, newest first, in one scope, with counts by
app, kind and day. It reads ``items_origin_recorded`` (``origin_app, sphere, project, world, recorded_from``): the apps
are found by skipping through that index one app at a time, each app's items are walked newest first from the index,
and the apps are merged lazily, so a page reads only its own rows. The counts read every row of the window (the kind,
silencing and validity are not in the index): their cost grows with the window, not with the store.

An item is ``new`` when it was recorded once (``created_at == recorded_from``: the store keeps the first write's
``created_at``) and ``changed`` when it was written again later. Importers skip unchanged records, so a refresh that
finds nothing new changes nothing here.

``cards`` reads the minimal card of up to ``MAX_URIS`` items by URI in one query, each one only when it is visible in
the scope asked (the same answer for a missing item and for one of another scope).
"""

from __future__ import annotations

import heapq
import re
from datetime import datetime, timedelta, timezone

from ._recall import scope_predicate
from ._records import keyed, record, string

#: Kinds left out of the feed unless ``include_operational`` is true: row-for-row copies importers keep for the way
#: back (``RAW_KINDS`` of the store), the refresh's own status items, and files moved to the vault's trash.
OPERATIONAL_KINDS = ("brain-record", "migration-record", "migration", "history", "refresh-status", "vault-trash-file")
GROUPS = ("app", "kind", "day", "none")
#: What the items are sorted by, newest first: when the store recorded them (the index order) or when they hold.
ORDER_BY = ("recorded_from", "valid_from")
MAX_LIMIT = 500
MAX_URIS = 100
#: The fields of an item a card shows; ``app`` is its ``origin_app``.
CARD = ("uri", "title", "kind", "app", "by_app", "scope", "valid_from", "valid_to", "recorded_from", "created_at",
        "change")
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(m|min|h|d|w)\s*$", re.IGNORECASE)
_ISO_DURATION = re.compile(r"^P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$", re.IGNORECASE)
_UNITS = {"m": 60, "min": 60, "h": 3600, "d": 86400, "w": 604800}


def since_instant(value, now: datetime) -> str | None:
    """``since`` as a UTC instant: None, a date or timestamp (ISO 8601), or a duration back from ``now``
    (``30m``, ``12h``, ``7d``, ``2w`` or ISO ``P7D``, ``PT12H``)."""
    from ._records import instant
    if value is None:
        return None
    text = string(value, "since").strip()
    found = _DURATION.match(text)
    if found:
        return instant(now - timedelta(seconds=float(found[1]) * _UNITS[found[2].lower()]))
    found = _ISO_DURATION.match(text)
    if found and any(found.groups()):
        weeks, days, hours, minutes = (int(part or 0) for part in found.groups())
        return instant(now - timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes))
    try:
        return instant(text)
    except ValueError:
        raise ValueError("since must be an ISO date or timestamp, or a duration such as 30m, 12h, 7d, 2w or P7D") from None


def _apps(conn, scope) -> list[str]:
    """Every ``origin_app`` with items, one index seek each."""
    apps, last = [], ""
    while True:
        row = conn.execute("SELECT MIN(origin_app) FROM items WHERE origin_app > ?", (last,)).fetchone()
        if row[0] is None:
            return apps
        apps.append(last := row[0])


def _where(kinds, excluded):
    sql, params = "", []
    if kinds:
        sql += " AND kind IN (" + ", ".join("?" for _ in kinds) + ")"
        params.extend(kinds)
    if excluded:
        sql += " AND kind NOT IN (" + ", ".join("?" for _ in excluded) + ")"
        params.extend(excluded)
    return sql, params


def _window(scope, since, until, valid):
    sql = f"""origin_app = ? AND {scope_predicate(scope)} AND recorded_from >= ? AND recorded_from <= ?
             AND silenced_at IS NULL AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)"""
    return sql, [*scope, since or "", until, valid, valid]


def _newest(conn, app, scope, since, until, valid, extra, extra_params, order_by="recorded_from"):
    """The app's visible items of the window, newest first by ``order_by`` (ties by rowid, the index order); by
    ``recorded_from`` they come straight from the index, by ``valid_from`` the window is sorted."""
    window, params = _window(scope, since, until, valid)
    return conn.execute(f"""
        SELECT rowid, uri, origin_app, kind, title, by_app, sphere, project, world, created_at, recorded_from,
               valid_from, valid_to
        FROM items INDEXED BY items_origin_recorded
        WHERE {window}{extra}
        ORDER BY {order_by} DESC, rowid DESC""", (app, *params, *extra_params))


def _day(stamp: str, offset_minutes: int) -> str:
    moment = datetime.fromisoformat(stamp)
    return (moment + timedelta(minutes=offset_minutes)).date().isoformat()


def _card(row, group_by, offset_minutes) -> dict:
    card = {
        "uri": row["uri"], "title": row["title"], "kind": row["kind"], "app": row["origin_app"],
        "by_app": row["by_app"],
        "scope": {"sphere": row["sphere"], "project": row["project"] or None, "world": row["world"] or None},
        "valid_from": row["valid_from"], "valid_to": row["valid_to"], "recorded_from": row["recorded_from"],
        "created_at": row["created_at"], "change": "new" if row["created_at"] == row["recorded_from"] else "changed",
    }
    if group_by != "none":
        card["group"] = (card["app"] if group_by == "app" else card["kind"] if group_by == "kind"
                         else _day(row["recorded_from"], offset_minutes))
    return card


def recent(conn, scope, *, since, until, valid, apps, kinds, include_operational, limit, offset, group_by,
           offset_minutes, counts, order_by="recorded_from") -> dict:
    excluded = () if include_operational else tuple(kind for kind in OPERATIONAL_KINDS if not kinds or kind not in kinds)
    extra, extra_params = _where(kinds, excluded)
    every = list(apps) if apps else _apps(conn, scope)
    walks = [_newest(conn, app, scope, since, until, valid, extra, extra_params, order_by) for app in every]
    merged = heapq.merge(*walks, key=lambda row: (row[order_by], row["rowid"]), reverse=True)
    rows, beyond = [], False
    for position, row in enumerate(merged):
        if position >= offset + limit:
            beyond = True                              # one row past the page: there is more
            break
        if position >= offset:
            rows.append(row)
    for walk in walks:
        walk.close()
    items = [_card(row, group_by, offset_minutes) for row in rows]
    answer = {"items": items, "offset": offset, "limit": limit, "group_by": group_by, "order_by": order_by,
              "excluded_kinds": list(excluded), "apps": every}
    if counts:
        facets = _facets(conn, every, scope, since, until, valid, extra, extra_params, offset_minutes)
        answer["total"] = sum(facets["app"].values())
        answer["has_more"] = offset + len(items) < answer["total"]
        answer["facets"] = facets
        if group_by != "none":
            found = facets[group_by]
            keys = sorted(found, reverse=True) if group_by == "day" else sorted(found, key=lambda k: (-found[k], k))
            answer["groups"] = [{"key": key, "count": found[key]} for key in keys]
        else:
            answer["groups"] = []
    else:
        answer["total"] = None
        answer["has_more"] = beyond
        answer["groups"] = []
    return answer


def _facets(conn, apps, scope, since, until, valid, extra, extra_params, offset_minutes) -> dict:
    """``{app: {...}, kind: {...}, day: {...}}``: how many items of the window each one holds."""
    out = {"app": {}, "kind": {}, "day": {}}
    window, params = _window(scope, since, until, valid)
    # The day of a stamp is its date after the offset; SQLite's own date() reads the stamps the store writes, which
    # are UTC, so without an offset their first ten characters are the day (and cheaper to read).
    day_sql, day_params = ("substr(recorded_from, 1, 10)", ()) if not offset_minutes else (
        "date(recorded_from, ?)", (f"{offset_minutes:+d} minutes",))
    for app in apps:
        for kind, day, count in conn.execute(f"""
                SELECT kind, {day_sql}, COUNT(*) FROM items INDEXED BY items_origin_recorded
                WHERE {window}{extra} GROUP BY 1, 2""", (*day_params, app, *params, *extra_params)):
            out["app"][app] = out["app"].get(app, 0) + count
            out["kind"][kind] = out["kind"].get(kind, 0) + count
            out["day"][day] = out["day"].get(day, 0) + count
    return out


def cards(conn, uris, scope, valid, *, include_silenced=False) -> dict:
    """``{"items": [card...], "missing": [uri...]}`` in the order asked; an item is listed only when visible in the
    scope at ``valid``."""
    rows = {row["uri"]: row for row in keyed(conn, "items", dict.fromkeys(uris))}
    items, missing = [], []
    for uri in dict.fromkeys(uris):
        row = rows.get(uri)
        visible = (row is not None and (row["sphere"], row["project"], row["world"])[:len(scope)] == scope
                   and (include_silenced or row["silenced_at"] is None)
                   and row["valid_from"] <= valid and (row["valid_to"] is None or valid < row["valid_to"]))
        if not visible:
            missing.append(uri)
            continue
        card = _card(row, "none", 0)
        card["silenced"] = row["silenced_at"] is not None
        items.append(card)
    return {"items": items, "missing": missing}


def item_links(conn, uri, scope, valid):
    from ._graph import is_visible

    edges = conn.execute("""
        SELECT * FROM edges WHERE (from_uri = ? OR to_uri = ?) AND sphere = ? AND project = ? AND world = ?
          AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)
        ORDER BY rel, from_uri, to_uri LIMIT 400""", (uri, uri, *scope, valid, valid)).fetchall()
    others = {edge["to_uri"] if edge["from_uri"] == uri else edge["from_uri"] for edge in edges}
    known = {row["uri"]: row for row in keyed(conn, "items", others)}
    links = {"outgoing": [], "incoming": []}
    for edge in edges:
        outgoing = edge["from_uri"] == uri
        other = edge["to_uri"] if outgoing else edge["from_uri"]
        label = edge["to_label"] if outgoing else edge["from_label"]
        target = known.get(other)
        shown = target is not None and is_visible(target, scope, valid)
        if target is not None and not shown:
            continue                                   # an item of another scope, silenced or out of its time
        links["outgoing" if outgoing else "incoming"].append({
            "uri": other, "rel": edge["rel"], "title": target["title"] if shown else (label or other),
            "kind": target["kind"] if shown else None, "app": target["origin_app"] if shown else other.split("/")[2],
            "external": not shown, "valid_from": edge["valid_from"], "valid_to": edge["valid_to"]})
    return links


def page(conn, uri, scope, valid, *, chunk_limit=500, locator=None) -> dict | None:
    """Everything the item page shows: the item, its fragments, its links in the scope and its facts' count."""
    from ._graph import raw_item, is_visible
    row = raw_item(conn, uri)
    if row is None or not is_visible(row, scope, valid):
        return None
    item = record(conn, row, ("meta",))
    item["app"] = item.pop("origin_app")
    item["change"] = "new" if item["created_at"] == item["recorded_from"] else "changed"
    item.pop("silenced_at", None)
    total = conn.execute("SELECT COUNT(*) FROM chunks WHERE document_uri = ?", (uri,)).fetchone()[0]
    chunks = [{"uri": c["uri"], "ordinal": c["ordinal"], "locator": c["locator"], "text": c["text"]}
              for c in conn.execute("""SELECT uri, ordinal, locator, text FROM chunks WHERE document_uri = ?
                                       ORDER BY ordinal LIMIT ?""", (uri, chunk_limit))]
    if locator and len(chunks) < total and not any(chunk["locator"] == locator for chunk in chunks):
        selected = conn.execute("""
            SELECT uri, ordinal, locator, text FROM chunks WHERE document_uri = ? AND locator = ?
        """, (uri, locator)).fetchone()
        if selected is not None:
            chunks.append(dict(selected))
    revision = conn.execute("SELECT revision FROM documents WHERE uri = ?", (uri,)).fetchone()
    links = item_links(conn, uri, scope, valid)
    facts = conn.execute("""SELECT COUNT(*) FROM facts WHERE entity_uri = ? AND sphere = ? AND project = ?
                            AND world = ?""", (uri, *scope)).fetchone()[0]
    return {"item": item, "revision": revision[0] if revision else None, "chunks": chunks, "chunk_count": total,
            "links": links, "fact_count": facts}
