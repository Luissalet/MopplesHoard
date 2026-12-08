from urllib.error import HTTPError

from mopple_hoard.skillbank import _harvest, open_bank

from tests.skill_fixtures import REVIEW, repo_zip


REPOS = [{"repo": "one/with-skills"}, {"repo": "two/plain"}, {"repo": "One/With-Skills"}, {"repo": "bad"}, {"repo": "three/later"}]


def _call(app, tool, arguments):
    """Answers two entries a page, whatever the limit asked."""
    assert (app, tool) == ("darwin", "darwin_find") and arguments["kind"] == "repo"
    page = REPOS[arguments["offset"]:arguments["offset"] + 2]
    return {"ok": True, "result": {"result": {"items": page, "total": len(REPOS), "truncated": True}}}


def test_every_page_of_the_discovery_list_is_read():
    assert _harvest.discovered_repos(_call) == ["one/with-skills", "two/plain", "three/later"]


def test_skill_paths():
    tree = {"tree": [{"type": "blob", "path": "a/SKILL.md"}, {"type": "blob", "path": "skills/x.md"},
                     {"type": "blob", "path": "skills/README.md"}, {"type": "tree", "path": "skills"},
                     {"type": "blob", "path": "docs/x.md"}]}
    assert _harvest.skill_paths(tree) == ["a/SKILL.md", "skills/x.md"]


def test_discovery_adds_repositories_that_hold_skills_once(tmp_path):
    bank = open_bank(tmp_path, fetch=lambda spec: repo_zip({"pack/SKILL.md": REVIEW}))
    asked = []

    def fetch_json(url):
        asked.append(url)
        return {"tree": [{"type": "blob", "path": "pack/SKILL.md"}]} if "with-skills" in url else {"tree": []}

    report = _harvest.discover(bank, call=_call, fetch_json=fetch_json, batch=2)
    assert report["asked"] == 2 and report["with_skills"] == [{"repo": "one/with-skills", "source": "one-with-skills", "added": 1}]
    assert bank.get("code-review-checklist", log=False)["state"] == "candidate"
    again = _harvest.discover(bank, call=_call, fetch_json=fetch_json, batch=5)
    assert again["asked"] == 1 and len(asked) == 3 and asked[-1].endswith("/repos/three/later/git/trees/HEAD?recursive=1")


def test_rate_limit_stops_the_cycle_without_marking_the_repository(tmp_path):
    bank = open_bank(tmp_path)

    def limited(url):
        raise HTTPError(url, 403, "rate limit", None, None)

    report = _harvest.discover(bank, call=_call, fetch_json=limited, batch=5)
    assert report["asked"] == 0 and "rate limit" in report["stopped"] and not bank.probed("one/with-skills")


def test_cycle_respects_the_switch_and_an_unreachable_hub(tmp_path):
    bank = open_bank(tmp_path)
    bank.configure(discovery_feed=False)
    assert "discovery" not in _harvest.cycle(bank, call=_call, chat=False)
    bank.configure(discovery_feed=True, rescan_hours=6)

    def down(*_args):
        raise OSError("hub closed")

    assert _harvest.cycle(bank, call=down, chat=False)["discovery"] == {"asked": 0, "with_skills": [], "stopped": ""}
    assert bank.settings() == {"rescan_hours": 6, "discovery_feed": True, "discovery_batch": 15, "review_batch": 40,
                               "family_sync": True}
