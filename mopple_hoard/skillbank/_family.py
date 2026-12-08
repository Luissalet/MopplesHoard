"""The bank and the rest of the family: which skills each app carries, what each could add, putting a skill on an
app's shelf, and telling the discovery app about needs no skill serves."""

from __future__ import annotations

from pathlib import Path

OWN_APP = "mopple"
HUB_APP = "hoardhub"  # the id under which the hub answers an app's own token
DISCOVERY_APP = "darwin"
GAP_HITS = 2


def _family_call():
    from ..hoard_link import family
    return family.call


def _unwrap(answer):
    """The payload of a hub or app answer, whatever the number of envelopes around it."""
    data = answer
    for _ in range(3):
        if isinstance(data, dict) and "result" in data and ("ok" in data or "tool" in data or "status" in data):
            data = data["result"]
        else:
            break
    return data


def sync_apps(bank, *, call=None) -> dict:
    """Learn the family's apps from the hub and which skills each one carries."""
    call = call or _family_call()
    report = {"apps": 0, "with_skills": 0, "changed": 0, "stopped": ""}
    try:
        overview = _unwrap(call(HUB_APP, "hub_skills_overview", {}))
        listing = _unwrap(call(HUB_APP, "hub_list_apps", {}))
    except Exception:  # noqa: BLE001 - the hub may be closed
        overview = listing = None
    shelves = overview.get("apps") if isinstance(overview, dict) else None
    if not isinstance(shelves, list):
        report["stopped"] = "the hub did not answer"
        return report
    listed = listing.get("apps") if isinstance(listing, dict) else listing
    purposes = {str(a.get("id")): str(a.get("purpose") or "") for a in listed or [] if isinstance(a, dict)}
    library = str(overview.get("library") or "")
    for app in shelves:
        app_id = str((app or {}).get("id") or "").strip()
        if not app_id or app_id == OWN_APP:
            continue
        slugs = [str(s) for s in app.get("skills") or [] if s]
        report["apps"] += 1
        report["with_skills"] += bool(slugs)
        report["changed"] += bank.record_app(app_id, str(app.get("name") or app_id), purposes.get(app_id, ""), slugs,
                                             library=library)
    return report


def assign(bank, app: str, slug: str, *, on: bool = True, export: bool = False, call=None) -> dict:
    """Put a skill on an app's shelf through the hub, or take it off; the app need not be running. A shelf only takes
    skills of the family library: with ``export`` a skill from elsewhere that is free to reuse is copied there first."""
    call = call or _family_call()
    view = bank.app(app, limit=0)
    if view is None:
        raise KeyError(app)
    skill = bank.get(slug, log=False)
    if skill is None:
        raise KeyError(slug)
    name = slug.split("--")[0]
    exported = False
    if on and not bank.assignable(view["id"], slug):
        if not export:
            raise ValueError("That app's shelf only takes skills of the family library; export this one into the library first.")
        exported = _export(bank, skill, view["library"])
    answer = _unwrap(call(HUB_APP, "hub_skills_assign", {"app": view["id"], "slug": name, "on": bool(on)}))
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        detail = answer.get("error") if isinstance(answer, dict) else ""
        raise ValueError(f"The hub did not take it ({detail or 'is it open?'}).")
    sync_apps(bank, call=call)
    return {**bank.app(app, limit=0), "exported": exported}


def _export(bank, skill: dict, library: str) -> bool:
    """Copy a skill into the family library so shelves can take it. Only what may be reused and carries no warning."""
    if not library or not Path(library).is_dir():
        raise ValueError("The family library was not found on this computer.")
    if skill["reuse"] != "free" or skill["flags"]:
        raise ValueError("Only a skill that is free to reuse and carries no warning can be copied into the family library.")
    name = skill["slug"].split("--")[0]
    if (Path(library) / name).exists():
        raise ValueError(f"The family library already has a skill called {name!r}.")
    bank.export(skill["slug"], library)
    source = next((s for s in bank.sources() if s["kind"] == "folder"
                   and Path(s["location"]).resolve() == Path(library).resolve()), None)
    if source is not None:
        bank.scan(source["id"])
    return True


def report_gaps(bank, *, call=None) -> dict:
    """Tell the discovery app about needs asked more than once that no skill serves, once each."""
    call = call or _family_call()
    report = {"reported": [], "stopped": ""}
    for gap in bank.unreported_gaps(GAP_HITS):
        try:
            answer = call(DISCOVERY_APP, "darwin_gap_add", {
                "title": f"Skill: {gap['need']}"[:300],
                "detail": f"Asked {gap['hits']} times of the skill bank and no skill served it."
                          + (f" Closest: {gap['best_slug']}." if gap["best_slug"] else ""),
                "target": gap["app"] or OWN_APP,
                "capability": "skill bank",
                "watch": "A skill in the bank gets helpful feedback for this need.",
            })
        except Exception:  # noqa: BLE001
            answer = None
        if not isinstance(answer, dict) or not answer.get("ok", True) or answer.get("error"):
            report["stopped"] = "the discovery app did not take it"
            break
        bank.mark_gap_reported(gap["need"], DISCOVERY_APP)
        report["reported"].append(gap["need"])
    return report
