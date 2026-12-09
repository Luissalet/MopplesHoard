"""Cross-app neighbors and text matches for a scoped memory item."""

from re import findall

from ._graph import is_visible
from ._recent import item_links
from ._records import instant, reference, scope_values


def related(store, *, uri, scope, limit=6):
    ref = reference(uri)
    scope_key = scope_values(scope)
    now = instant()
    if type(limit) is not int or limit < 1:
        raise ValueError("Expected a positive result limit")
    with store._transaction() as conn:
        row = conn.execute("""
            SELECT uri, title, sphere, project, world, valid_from, valid_to, silenced_at
            FROM items WHERE uri = ?
        """, (ref.uri,)).fetchone()
        if row is None or not is_visible(row, scope_key, now):
            return {"items": []}
        links = item_links(conn, ref.uri, scope_key, now)

    results = {}
    for link in (*links["outgoing"], *links["incoming"]):
        if link["app"] != ref.app:
            results.setdefault(link["uri"], {**link, "locator": None, "reason": "linked"})
    # Require two words and keep the query in this scope. Stored titles suffice; no model or external search.
    words = list(dict.fromkeys(findall(r"[^\W\d_]{3,}", row["title"].lower())))[:8]
    if len(results) < limit and len(words) >= 2:
        hits = store.recall_details(
            " ".join(words), scope=scope, match="all", with_title=True, limit=limit * 6, as_of=now,
        )["hits"]
        for hit in hits:
            hit_app = reference(hit["uri"]).app
            if hit_app != ref.app:
                results.setdefault(hit["uri"], {
                    "uri": hit["uri"], "title": hit["title"], "kind": hit["kind"], "app": hit_app,
                    "locator": hit.get("locator"), "external": False, "reason": "text",
                })
    return {"items": list(results.values())[:limit]}
