"""Where the app that owns a URI opens it, asked of the hub for the item page's «Open in its app».

The hub resolves ``GET /api/open?uri=&locator=`` from the ``x-family.open`` patterns of each app's manifest
(Hoard Hub, docs/facets/open-uri.md) and refuses browser calls from other origins, so the page asks Mopple and Mopple
asks the hub with its own token. This is what the family package's ``fam_related.open_target`` does in the other apps;
the copy of the package vendored here predates it, so the same call is made with the package's hub client. Never
raises: ``{ok: false, reason}`` when the hub does not answer or cannot say.
"""

from __future__ import annotations

import re
from urllib.parse import quote

_HTTP = re.compile(r"^https?://[^\s/]+(/|$)")
#: Fields of the hub's answer passed on to the page (the hub's own note in two languages included).
_FIELDS = ("app", "app_name", "state", "action", "exact", "locator_used", "reason", "note", "hosted_in", "guest_name",
           "module")


def open_target(uri, locator=None, *, timeout_s: float = 1.5) -> dict:
    try:
        from ..hoard_link import family
        from ..hoard_link._hubclient import fetch
        uri = str(uri or "").strip()
        if not uri.startswith("hoard://"):
            return {"ok": False, "reason": "bad_uri"}
        query = "uri=" + quote(uri, safe="") + ("&locator=" + quote(str(locator), safe="") if locator else "")
        status, body = fetch(f"{family._hub()}/api/open?{query}", timeout=timeout_s, headers=family._headers())
        if status == 200 and isinstance(body, dict) and _HTTP.match(str(body.get("url") or "")):
            return {"ok": True, "url": str(body["url"]), "via": "hub",
                    **{name: body[name] for name in _FIELDS if name in body}}
        if status is None:
            return {"ok": False, "reason": "hub_down"}
        reason = body.get("error") or body.get("code") if isinstance(body, dict) else None
        return {"ok": False, "reason": str(reason or f"hub_status_{status}")[:80]}
    except Exception as exc:  # noqa: BLE001 - the page only needs to know it cannot open
        return {"ok": False, "reason": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}


def describe(uri, *, timeout_s: float = 3.5) -> str | None:
    """The title the hub gives an address (``GET /api/open/describe``), or None."""
    try:
        from ..hoard_link import family
        from ..hoard_link._hubclient import fetch
        status, body = fetch(f"{family._hub()}/api/open/describe?uri={quote(str(uri), safe='')}", timeout=timeout_s,
                             headers=family._headers())
        title = body.get("title") if status == 200 and isinstance(body, dict) else None
        return str(title)[:300] if title else None
    except Exception:  # noqa: BLE001 - the address is shown instead
        return None
