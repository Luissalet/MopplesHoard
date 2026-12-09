"""How fresh the store's copy of an app is: its newest item, and the periodic import of its data when one ran.

``last_recorded`` is ``max(recorded_from)`` of the app's items in the scope asked (``items_origin_recorded`` makes
it one index lookup). ``imports`` comes from ``refresh-state.json``, which the periodic refresh writes next to the
database; it is only read, as a file format, and never through the refresh code. That file names importers, not
apps: an importer counts for an app when its name is the app's name or starts with it and a hyphen
(``faustus-memory`` for ``faustus``). Importers named otherwise are not listed. The file's error texts are not
passed on.
"""

from __future__ import annotations

import json
from pathlib import Path

STATE_FILE = "refresh-state.json"


def _imports(directory: Path) -> dict:
    try:
        state = json.loads((directory / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    sources = state.get("sources") if isinstance(state, dict) else None
    return sources if isinstance(sources, dict) else {}


def _run(name: str, entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    run = entry.get("last_run") if isinstance(entry.get("last_run"), dict) else {}
    out = {"importer": name, "last_ok": entry.get("last_ok"), "finished": run.get("finished"),
           "ok": run.get("ok") if isinstance(run.get("ok"), bool) else None}
    return out


def freshness(conn, directory: Path, apps, scope) -> dict:
    """``{app: {"last_recorded": instant or None, "imports": [...]}}`` for each app named."""
    imports = _imports(directory)
    out = {}
    for app in sorted(set(apps)):
        last = conn.execute("""SELECT MAX(recorded_from) FROM items
                               WHERE origin_app = ? AND sphere = ? AND project = ? AND world = ?""",
                            (app, *scope)).fetchone()[0]
        runs = [_run(name, entry) for name, entry in sorted(imports.items())
                if name == app or name.startswith(app + "-")]
        out[app] = {"last_recorded": last, "imports": [run for run in runs if run is not None]}
    return out


def apps_of(conn, uris) -> set[str]:
    """The apps the items ``uris`` come from."""
    from ._records import keyed
    return {row[0] for row in keyed(conn, "items", set(uris), columns="t.origin_app")}
