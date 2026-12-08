"""The ontology and the family: the apps' manifests say which of their tables hold knowledge (the ``x-knowledge``
block), and this brings those declarations into the catalog so the ontology can be compiled without anyone calling
``mopple_declare`` by hand."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HUB_APP = "hoardhub"
OWN_APP = "mopple"
MANIFEST = "faustus-plugin.json"
ASK_AT_ONCE = 8


def _family_call():
    from ..hoard_link import family
    return family.call


def _unwrap(answer):
    data = answer
    for _ in range(3):
        if isinstance(data, dict) and isinstance(data.get("result"), dict):
            data = data["result"]
        else:
            break
    return data if isinstance(data, dict) else {}


def declared_apps(*, call=None) -> list[dict]:
    """Every installed app whose manifest declares a catalog: ``{app, catalog, data_dir}``. Reads the manifests the
    hub points at; opens no database."""
    from ..catalog.manifest import validate_x_knowledge
    call = call or _family_call()
    try:
        listing = _unwrap(call(HUB_APP, "hub_list_apps", {}))
    except Exception:  # noqa: BLE001 - the hub may be closed
        return []
    ids = [str((app or {}).get("id") or "") for app in listing.get("apps") or []]

    def declared(app_id: str):
        try:
            status = _unwrap(call(HUB_APP, "hub_app_status", {"app": app_id}))
            manifest = json.loads((Path(str(status.get("folder") or "")) / MANIFEST).read_text(encoding="utf-8-sig"))
            block = validate_x_knowledge(manifest)
        except Exception:  # noqa: BLE001 - no manifest, or a block that does not validate: nothing declared
            return None
        if block and block.get("catalog"):
            return {"app": app_id, "catalog": block["catalog"], "data_dir": str(status.get("data_dir") or "")}
        return None

    wanted = [app_id for app_id in ids if app_id and app_id != OWN_APP]
    with ThreadPoolExecutor(max_workers=ASK_AT_ONCE) as pool:      # the hub probes each closed app for a second or two
        return [entry for entry in pool.map(declared, wanted) if entry]


def sync_catalogs(ontology, *, call=None, describe=None) -> dict:
    """Profile again the tables every app declares and recompile the ontology. A database that is not there (the app
    never ran here, or runs on another computer) is reported and skipped."""
    report = {"declared": 0, "catalogued": [], "missing": {}, "compiled": None}
    for entry in declared_apps(call=call):
        report["declared"] += 1
        try:
            ontology.catalog.register_source(entry["app"], entry["catalog"], source_data_dir=entry["data_dir"] or None)
            report["catalogued"].append(entry["app"])
        except (ValueError, OSError) as exc:
            report["missing"][entry["app"]] = str(exc)[:160]
    if report["catalogued"]:
        report["compiled"] = ontology.compile(describe=describe)
    return report
