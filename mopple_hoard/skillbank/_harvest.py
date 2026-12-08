"""Keep the bank growing: rescan the watched sources and look for skills in the repositories the family's
discovery app has registered."""

from __future__ import annotations

import json
import logging
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import _github
from ._parse import SINGLE_FILE_DIRS

log = logging.getLogger("mopple.skillbank")
DISCOVERY_APP = "darwin"
SUGGESTED = (
    {"kind": "github", "location": "anthropics/skills", "label": "Anthropic example skills"},
    {"kind": "github", "location": "obra/superpowers", "label": "Superpowers"},
    {"kind": "github", "location": "github/spec-kit", "label": "Spec Kit"},
)


def get_json(url: str, timeout: float = 30.0):
    request = Request(url, headers={"User-Agent": "mopple-hoard-skillbank", "Accept": "application/vnd.github+json"})
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
        return json.loads(response.read(8_000_000).decode("utf-8", errors="replace"))


def skill_paths(tree: dict) -> list[str]:
    """Paths in a repository listing that look like skills."""
    found = []
    for node in tree.get("tree") or []:
        path = str(node.get("path") or "")
        if node.get("type") != "blob" or not path.lower().endswith(".md"):
            continue
        parts = path.split("/")
        if parts[-1].lower() == "skill.md":
            found.append(path)
        elif len(parts) >= 2 and parts[-2].lower() == "skills" and parts[-1].lower() not in ("readme.md", "index.md"):
            found.append(path)
    return found


def discovered_repos(call) -> list[str]:
    """owner/repo of every repository the discovery app knows, newest first. Empty when it cannot be asked.
    The answer comes in pages, and a page may hold fewer entries than asked for."""
    repos: list[str] = []
    seen: set[str] = set()
    offset = 0
    for _page in range(200):
        try:
            answer = call(DISCOVERY_APP, "darwin_find", {"kind": "repo", "limit": 100, "offset": offset, "order": "recent"})
        except Exception:  # noqa: BLE001 - the hub may be closed
            break
        result = answer.get("result") if isinstance(answer, dict) else None
        if isinstance(result, dict) and isinstance(result.get("result"), dict):
            result = result["result"]
        items = (result or {}).get("items") if isinstance(result, dict) else None
        if not items:
            break
        for item in items:
            repo = str((item or {}).get("repo") or "").strip()
            if repo.count("/") == 1 and repo.lower() not in seen:
                seen.add(repo.lower())
                repos.append(repo)
        offset += len(items)
        total = result.get("total")
        if isinstance(total, int) and offset >= total:
            break
    return repos


def discover(bank, *, call=None, fetch_json=get_json, batch: int | None = None) -> dict:
    """Look at up to ``batch`` repositories not looked at before; the ones that hold skills become sources."""
    if call is None:
        from ..hoard_link import family
        call = family.call
    batch = bank.settings()["discovery_batch"] if batch is None else batch
    report = {"asked": 0, "with_skills": [], "stopped": ""}
    if batch <= 0:
        return report
    known = {s["location"].split("@")[0].split(":")[0].lower() for s in bank.sources() if s["kind"] == "github"}
    for repo in discovered_repos(call):
        if report["asked"] >= batch:
            break
        if repo.lower() in known or bank.probed(repo):
            continue
        try:
            spec = _github.parse_spec(repo)
        except ValueError:
            bank.note_probe(repo, False, "not a repository name")
            continue
        report["asked"] += 1
        try:
            tree = fetch_json(f"https://api.github.com/repos/{spec['owner']}/{spec['repo']}/git/trees/HEAD?recursive=1")
        except HTTPError as exc:
            if exc.code in (403, 429):
                report["stopped"] = "rate limit reached; continues on the next cycle"
                report["asked"] -= 1
                break
            bank.note_probe(repo, False, f"http {exc.code}")
            continue
        except Exception as exc:  # noqa: BLE001 - offline, DNS, timeout
            report["stopped"] = f"{type(exc).__name__}"
            report["asked"] -= 1
            break
        paths = skill_paths(tree if isinstance(tree, dict) else {})
        bank.note_probe(repo, bool(paths), f"{len(paths)} skill files")
        if paths:
            source = bank.add_source("github", repo, label=repo, state="candidate")
            scan = bank.scan(source["id"])
            report["with_skills"].append({"repo": repo, "source": source["id"], "added": scan["added"]})
    return report


def cycle(bank, *, call=None, fetch_json=get_json, chat=None) -> dict:
    """One growth cycle: rescan what is watched, look for new places, and have the local model read new
    candidates. ``chat=False`` skips the reading."""
    report = {"scan": bank.scan(), "meaning": bank.index_meaning()}
    if bank.settings()["discovery_feed"]:
        report["discovery"] = discover(bank, call=call, fetch_json=fetch_json)
    if bank.settings()["family_sync"]:
        from . import _family
        report["apps"] = _family.sync_apps(bank, call=call)
        report["gaps"] = _family.report_gaps(bank, call=call)
    batch = bank.settings()["review_batch"]
    if batch and chat is not False:
        from ._review import review
        report["review"] = review(bank, chat=chat, limit=batch)
    return report


class Keeper:
    """Runs a growth cycle every ``rescan_hours`` in a background thread until stopped."""

    def __init__(self, bank, first_after_s: float = 300.0, also=None):
        self._bank = bank  # the bank, or a function that opens it when the first cycle is due
        self._also = also  # extra work of the same cycle: () -> dict, reported under "family_data"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._first = first_after_s
        self.last: dict = {}

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="mopple-skillbank-keeper", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        wait = self._first
        while not self._stop.wait(wait):
            wait = 3600.0
            try:
                bank = self._bank() if callable(self._bank) else self._bank
                self.last = cycle(bank)
                if self._also is not None and bank.settings()["family_sync"]:
                    self.last["family_data"] = self._also()
                wait = float(bank.settings()["rescan_hours"]) * 3600.0
            except Exception:  # noqa: BLE001 - never let the keeper die
                log.exception("skill bank growth cycle failed")
