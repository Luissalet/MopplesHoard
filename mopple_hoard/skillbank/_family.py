"""The bank and the rest of the family: which skills each app carries, what each could add, putting a skill on an
app's shelf, and telling the discovery app about needs no skill serves."""

from __future__ import annotations

import json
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


def _shelf(data_dir: str) -> tuple[list[str], str]:
    """Slugs on an app's shelf and the library they were copied from, read from the shelf's own index."""
    try:
        index = json.loads((Path(data_dir) / "skills" / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return [], ""
    slugs = [str(s.get("slug") or "").strip() for s in index.get("skills") or [] if isinstance(s, dict)]
    return [s for s in slugs if s], str(index.get("library") or "")


def sync_apps(bank, *, call=None, only: str = "") -> dict:
    """Learn the family's apps from the hub and which skills each one carries; ``only`` looks at one app."""
    call = call or _family_call()
    report = {"apps": 0, "with_skills": 0, "changed": 0, "stopped": ""}
    try:
        listing = _unwrap(call(HUB_APP, "hub_list_apps", {}))
    except Exception:  # noqa: BLE001 - the hub may be closed
        listing = None
    apps = listing.get("apps") if isinstance(listing, dict) else listing
    if not isinstance(apps, list):
        report["stopped"] = "the hub did not answer"
        return report
    for app in apps:
        app_id = str((app or {}).get("id") or "").strip()
        if not app_id or app_id == OWN_APP or (only and app_id != only):
            continue
        try:
            status = _unwrap(call(HUB_APP, "hub_app_status", {"app": app_id}))
        except Exception:  # noqa: BLE001
            status = None
        data_dir = str(status.get("data_dir") or "") if isinstance(status, dict) else ""
        slugs, library = _shelf(data_dir) if data_dir else ([], "")
        report["apps"] += 1
        report["with_skills"] += bool(slugs)
        report["changed"] += bank.record_app(app_id, str(app.get("name") or app_id), str(app.get("purpose") or ""),
                                             slugs, library=library)
    return report


def assign(bank, app: str, slug: str, *, on: bool = True, call=None) -> dict:
    """Put a skill on an app's shelf through the app's own tool, or take it off. The app must be running, and its
    shelf only takes skills of the family library."""
    call = call or _family_call()
    view = bank.app(app, limit=0)
    if view is None:
        raise KeyError(app)
    skill = bank.get(slug, log=False)
    if skill is None:
        raise KeyError(slug)
    if on and not bank.assignable(app, slug):
        raise ValueError("That app's shelf only takes skills of the family library; export this one into the library first.")
    answer = call(app, "skills_assign", {"slug": slug.split("--")[0], "on": bool(on)})
    if not isinstance(answer, dict) or not answer.get("ok", True) or answer.get("error"):
        detail = (answer or {}).get("error") if isinstance(answer, dict) else ""
        raise ValueError(f"The app did not take it ({detail or 'is it running?'}).")
    sync_apps(bank, call=call, only=view["id"])
    return bank.app(app, limit=0)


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
