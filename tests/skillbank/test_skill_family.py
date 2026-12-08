import json

import pytest

from mopple_hoard.skillbank import _family, _harvest
from tests.skill_fixtures import make_library


class Hub:
    """A hub with two apps, one of them carrying a skill of the library, and a discovery app that takes gaps."""

    def __init__(self, tmp_path, library):
        self.dirs = {"vulcan": tmp_path / "vulcan-data", "atlas": tmp_path / "atlas-data"}
        for folder in self.dirs.values():
            (folder / "skills").mkdir(parents=True)
        self.shelf = {"vulcan": ["figure-print-and-slice", "not-in-the-bank"], "atlas": []}
        self.library = str(library)
        self.gaps = []
        self.running = {"vulcan"}
        self._write()

    def _write(self):
        for app, slugs in self.shelf.items():
            (self.dirs[app] / "skills" / "index.json").write_text(json.dumps(
                {"app": app, "library": self.library, "skills": [{"slug": s} for s in slugs]}), encoding="utf-8")

    def __call__(self, app, tool, arguments):
        if (app, tool) == ("hoardhub", "hub_list_apps"):
            return {"ok": True, "tool": tool, "result": {"apps": [
                {"id": "vulcan", "name": "Vulcan's Hoard", "purpose": "3D printing of figures: mesh repair, supports and slicing."},
                {"id": "atlas", "name": "Atlas's Hoard", "purpose": "Research cases."}, {"id": "mopple", "name": "Mopple's Hoard"}]}}
        if (app, tool) == ("hoardhub", "hub_app_status"):
            return {"ok": True, "tool": tool, "result": {"id": arguments["app"], "data_dir": str(self.dirs[arguments["app"]])}}
        if tool == "skills_assign":
            if app not in self.running:
                return {"ok": False, "app": app, "error": "URLError: refused"}
            slugs = self.shelf[app]
            if arguments["on"] and arguments["slug"] not in slugs:
                slugs.append(arguments["slug"])
            if not arguments["on"] and arguments["slug"] in slugs:
                slugs.remove(arguments["slug"])
            self._write()
            return {"ok": True, "app": app, "result": {"slug": arguments["slug"]}}
        if (app, tool) == ("darwin", "darwin_gap_add"):
            self.gaps.append(arguments)
            return {"ok": True, "app": app, "result": {"id": len(self.gaps)}}
        raise AssertionError((app, tool))


@pytest.fixture
def hub(tmp_path, stocked, library):
    return Hub(tmp_path, library)


def test_apps_and_their_shelves_are_learned_and_tag_the_skills(stocked, hub):
    hub.shelf["atlas"] = ["code-review-checklist"]
    hub._write()
    report = _family.sync_apps(stocked, call=hub)
    assert report == {"apps": 2, "with_skills": 2, "changed": 2, "stopped": ""}
    assert _family.sync_apps(stocked, call=hub)["changed"] == 0
    assert [(a["id"], a["carries"]) for a in stocked.apps()] == [("atlas", 1), ("vulcan", 2)]
    assert "atlas" in stocked.get("code-review-checklist", log=False)["tags"]
    assert {t["tag"]: t["facet"] for t in stocked.tags()}["atlas"] == "app"
    hub.shelf["atlas"] = []
    hub._write()
    _family.sync_apps(stocked, call=hub)
    assert "atlas" not in stocked.get("code-review-checklist", log=False)["tags"]
    view = stocked.app("vulcan")
    assert [c["slug"] for c in view["carries"]] == ["figure-print-and-slice", "not-in-the-bank"] and view["carries"][1]["unknown"]
    assert stocked.app("nope") is None and stocked.stats()["apps"] == 2


def test_the_bank_suggests_what_an_app_lacks_and_puts_it_on_its_shelf(stocked, hub):
    hub.shelf["vulcan"] = []
    hub._write()
    _family.sync_apps(stocked, call=hub)
    view = stocked.app("vulcan")
    assert view["suggested"][0]["slug"] == "figure-print-and-slice" and view["suggested"][0]["assignable"]
    after = _family.assign(stocked, "vulcan", "figure-print-and-slice", call=hub)
    assert [c["slug"] for c in after["carries"]] == ["figure-print-and-slice"]
    assert "figure-print-and-slice" not in [s["slug"] for s in stocked.app("vulcan")["suggested"]]
    off = _family.assign(stocked, "vulcan", "figure-print-and-slice", on=False, call=hub)
    assert off["carries"] == []
    with pytest.raises(ValueError, match="did not take it"):
        _family.assign(stocked, "atlas", "code-review-checklist", call=hub)
    with pytest.raises(KeyError):
        _family.assign(stocked, "nope", "code-review-checklist", call=hub)


def test_only_library_skills_can_go_on_a_shelf(stocked, hub, tmp_path):
    other = make_library(tmp_path / "elsewhere")
    (other / "code-review-checklist").rename(other / "x")
    stocked.write("Mesh repair for printing", "Repair a mesh so a figure prints: holes, normals, thickness. Use before slicing.",
                  "## Procedure\n\n1. Find the holes.\n2. Fix normals.\n3. Check wall thickness.\n")
    _family.sync_apps(stocked, call=hub)
    assert not stocked.assignable("vulcan", "mesh-repair-for-printing")
    with pytest.raises(ValueError, match="family library"):
        _family.assign(stocked, "vulcan", "mesh-repair-for-printing", call=hub)


def test_repeated_gaps_reach_the_discovery_app_once(stocked, hub):
    stocked.recommend("planchar camisas de lino")
    assert _family.report_gaps(stocked, call=hub)["reported"] == []
    stocked.recommend("planchar camisas de lino", app="homehoard")
    assert _family.report_gaps(stocked, call=hub)["reported"] == ["planchar camisas de lino"]
    assert hub.gaps[0]["title"] == "Skill: planchar camisas de lino" and "2 times" in hub.gaps[0]["detail"]
    assert _family.report_gaps(stocked, call=hub)["reported"] == [] and len(hub.gaps) == 1


def test_a_closed_hub_changes_nothing_and_the_cycle_goes_on(stocked):
    def closed(*_args):
        raise OSError("refused")
    assert _family.sync_apps(stocked, call=closed)["stopped"] == "the hub did not answer"
    stocked.recommend("planchar camisas"); stocked.recommend("planchar camisas")
    assert _family.report_gaps(stocked, call=closed)["stopped"]
    report = _harvest.cycle(stocked, call=closed, chat=False)
    assert report["apps"]["apps"] == 0 and stocked.unreported_gaps()
