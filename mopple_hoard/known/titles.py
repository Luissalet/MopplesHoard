"""The name of a thing the memory only knows by its address: a link to another app's thing that was never kept here.

Asked to the Hub, which holds the list of every app's things also while they are stopped. Without the Hub the address
stays, and nobody waits: the first silence ends the round and is remembered for a minute."""

from __future__ import annotations

import json
import time
from urllib.parse import quote

from ..hoard_link.fam_gestures import ask_hub

KEEP_S, SILENCE_S, WAIT_S, AT_ONCE = 600, 60, 0.6, 8
_titles: dict[str, tuple[str, float]] = {}
_silent_until = 0.0


def _ask(uri: str) -> str:
    global _silent_until
    status, _headers, answer = ask_hub("GET", f"/api/things/one?uri={quote(uri, safe='')}", timeout=WAIT_S)
    if not status:
        _silent_until = time.monotonic() + SILENCE_S
        return ""
    try:
        said = json.loads(answer.read() or b"{}")
    except (OSError, ValueError):
        return ""
    return " ".join(str((said.get("thing") or said).get("title") or "").split()) if status == 200 else ""


def named(found: dict) -> dict:
    """``found`` (what :func:`known` answers) with a title where there was only an address."""
    bare = [row for part in ("links", "mentions", "notes") for row in found.get(part) or [] if not row.get("held") and row["title"] == row["uri"]]
    now = time.monotonic()
    for row in bare[:AT_ONCE]:
        title, until = _titles.get(row["uri"], ("", 0.0))
        if until < now and _silent_until < now:
            title = _ask(row["uri"])
            if _silent_until < now:
                if len(_titles) > 2000:
                    _titles.clear()
                _titles[row["uri"]] = (title, now + (KEEP_S if title else SILENCE_S))
        row["title"] = title or row["title"]
    return found


__all__ = ["named"]
