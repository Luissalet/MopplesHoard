"""How fresh the store's copy of an app is: its newest item, and the periodic import of its data when one ran.

``last_recorded`` is ``max(recorded_from)`` of the app's items in the scope asked (``items_origin_recorded`` makes
it one index lookup). ``imports`` comes from ``refresh-state.json``, which the periodic refresh writes next to the
database; it is only read, as a file format, and never through the refresh code. Each source of that file lists in
``apps`` the apps whose items its importer writes (``hub`` writes ``agora``, ``data-files-photos`` writes
``nightingale``, ``atlas`` and ``daguerre``), and counts for exactly those. A source written before the refresh
recorded ``apps`` falls back to its name: it counts for an app when its name is the app's name or starts with it and
a hyphen (``faustus-memory`` for ``faustus``). The file's error texts and paths are not passed on.
"""

from __future__ import annotations

import json
from pathlib import Path

from ._recall import scope_predicate

STATE_FILE = "refresh-state.json"


def _imports(directory: Path) -> dict:
    try:
        state = json.loads((directory / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    sources = state.get("sources") if isinstance(state, dict) else None
    return sources if isinstance(sources, dict) else {}


def _counts_for(name: str, entry, app: str) -> bool:
    apps = entry.get("apps") if isinstance(entry, dict) else None
    if isinstance(apps, list) and all(isinstance(each, str) for each in apps):
        return app in apps
    return name == app or name.startswith(app + "-")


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
        last = conn.execute(f"""SELECT MAX(recorded_from) FROM items
                               WHERE origin_app = ? AND {scope_predicate(scope)}""",
                            (app, *scope)).fetchone()[0]
        runs = [_run(name, entry) for name, entry in sorted(imports.items()) if _counts_for(name, entry, app)]
        out[app] = {"last_recorded": last, "imports": [run for run in runs if run is not None]}
    return out


def apps_of(conn, uris) -> set[str]:
    """The apps the items ``uris`` come from."""
    from ._records import keyed
    return {row[0] for row in keyed(conn, "items", set(uris), columns="t.origin_app")}
