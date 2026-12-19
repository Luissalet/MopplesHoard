"""Keep the imported copy of the family's apps current.

Each instance may carry a plan file, ``<data-dir>/refresh-sources.json``, that names the source databases and folders
to snapshot and the importer that reads each snapshot. A source that is due is snapshotted (SQLite files through the
backup API, so a copy taken while the app writes is coherent) and the importer runs on that snapshot as a subprocess.
No plan file means the feature does nothing. See docs/REFRESH.md.
"""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

PLAN_FILE = "refresh-sources.json"
STATE_FILE = "refresh-state.json"
LOCK_FILE = "refresh.lock"
SNAPSHOT_DIR = "refresh"

DEFAULT_EVERY_HOURS = 24.0
RETRY_S = 1800.0  # a failed source is tried again after this long, or sooner if it is due sooner
PREPARE_TIMEOUT_S = 600.0
IMPORT_TIMEOUT_S = 3600.0
LOCK_STALE_S = 3 * 3600.0
WAKE_S = 300.0
WARMUP_S = 120.0
TAIL = 400

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SQLITE_HEADER = b"SQLite format 3\x00"
ROOT = Path(__file__).resolve().parents[2]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_LOCK = threading.Lock()  # one refresh at a time in this process
_PENDING = 0  # background runs started and not yet finished
_PENDING_LOCK = threading.Lock()
_BACKGROUND: dict[str, "Refresher"] = {}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def enabled() -> bool:
    return os.environ.get("MOPPLE_SOURCES_REFRESH", "1").strip().lower() not in ("0", "false", "no", "off")


# ----------------------------------------------------------------------------- the plan


def _relative(value, what: str, *, dot: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty string")
    text = value.strip().replace("\\", "/")
    if text == "." and dot:
        return "."
    parts = PurePosixPath(text).parts
    if not parts or text.startswith("/") or re.match(r"^[A-Za-z]:", text) or ".." in parts:
        raise ValueError(f"{what} must be a relative path inside the snapshot")
    return "/".join(parts)


def _origin(value, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} needs a 'from' path")
    return value.strip()


def _normalize(raw) -> dict:
    from . import IMPORTERS

    if not isinstance(raw, dict):
        raise ValueError("a source must be an object")
    name = raw.get("name")
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError("name must be letters, digits, '.', '_' or '-' (at most 64)")
    source = raw.get("source", name)
    importer = IMPORTERS.get(source)
    if importer is None or importer.destination != "store":
        raise ValueError(f"source {source!r} is not an importer that writes to the store")
    every = raw.get("every_hours", DEFAULT_EVERY_HOURS)
    if isinstance(every, bool) or not isinstance(every, (int, float)) or every <= 0:
        raise ValueError("every_hours must be a positive number")
    files, trees = [], []
    for item in raw.get("files") or []:
        origin = _origin(item.get("from") if isinstance(item, dict) else None, "a file")
        target = _relative(item.get("as") or Path(origin.replace("\\", "/")).name, "file 'as'")
        files.append({"from": origin, "as": target})
    for item in raw.get("trees") or []:
        origin = _origin(item.get("from") if isinstance(item, dict) else None, "a tree")
        target = _relative(item.get("as") or Path(origin.replace("\\", "/")).name, "tree 'as'", dot=True)
        suffixes = item.get("suffixes")
        if suffixes is not None:
            if not isinstance(suffixes, list) or not all(isinstance(s, str) and s for s in suffixes):
                raise ValueError("tree suffixes must be a list of strings")
            suffixes = sorted({("." + s.lstrip(".")).lower() for s in suffixes})
        trees.append({"from": origin, "as": target, "suffixes": suffixes})
    if not files and not trees:
        raise ValueError("a source needs files or trees")
    default = files[0]["as"] if len(files) == 1 and not trees else "."
    prepare = raw.get("prepare")
    if prepare is not None and (not isinstance(prepare, list) or not prepare
                                or not all(isinstance(part, str) and part for part in prepare)):
        raise ValueError("prepare must be a non-empty list of strings")
    apps = raw.get("apps")
    if apps is not None:
        if not isinstance(apps, list) or not apps or not all(isinstance(app, str) and app.strip() for app in apps):
            raise ValueError("apps must be a non-empty list of app names")
        apps = sorted({app.strip().lower() for app in apps})
        if set(apps) - set(importer.apps):
            raise ValueError(f"apps must be among those the importer writes: {', '.join(importer.apps)}")
    return {"name": name, "source": source, "every_hours": float(every), "files": files, "trees": trees,
            "source_path": _relative(raw.get("source_path", default), "source_path", dot=True), "prepare": prepare,
            "apps": apps}


def reported_app(entry: dict, record: dict | None) -> str | None:
    """The one app an importer that reads one of several apps said it read (``source_app`` in its report), from the
    last run, or from an earlier one when the last run reported nothing (a failed run has no report)."""
    from . import IMPORTERS

    declared = IMPORTERS[entry["source"]].apps
    summary = ((record or {}).get("last_run") or {}).get("summary")
    latest = summary.get("source_app") if isinstance(summary, dict) else None
    for reported in (latest, (record or {}).get("reported_app")):
        if isinstance(reported, str) and reported in declared:
            return reported
    return None


def origin_apps(entry: dict, record: dict | None = None) -> list[str]:
    """The apps whose items a source of the plan writes: those the plan names, else the one app the importer reported
    reading (:func:`reported_app`), else every app the importer declares. Never guessed from the source's name."""
    from . import IMPORTERS

    if entry.get("apps"):
        return list(entry["apps"])
    reported = reported_app(entry, record)
    return [reported] if reported else sorted(IMPORTERS[entry["source"]].apps)


def load_plan(data_dir) -> dict | None:
    """The normalized plan, or None when the instance has no plan file. Bad entries are listed in 'problems'."""
    path = Path(data_dir) / PLAN_FILE
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        entries = document["sources"]
        if not isinstance(entries, list):
            raise TypeError("sources must be a list")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"sources": [], "problems": [f"{PLAN_FILE}: {type(exc).__name__}: {exc}"[:200]]}
    sources, problems, seen = [], [], set()
    for number, raw in enumerate(entries, 1):
        try:
            entry = _normalize(raw)
            if entry["name"] in seen:
                raise ValueError("duplicate name")
        except ValueError as exc:
            label = raw.get("name") if isinstance(raw, dict) else None
            problems.append(f"source #{number} ({label}): {exc}"[:200])
            continue
        seen.add(entry["name"])
        sources.append(entry)
    return {"sources": sources, "problems": problems}


# ----------------------------------------------------------------------------- the state


def _load_state(data_dir) -> dict:
    try:
        state = json.loads((Path(data_dir) / STATE_FILE).read_text(encoding="utf-8"))
        if isinstance(state, dict) and isinstance(state.get("sources"), dict):
            return state
    except (OSError, ValueError):
        pass
    return {"version": 1, "sources": {}}


def _save_state(data_dir, state: dict) -> None:
    path = Path(data_dir) / STATE_FILE
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(part, path)


def _library_stamp(entry):
    # The latest commit may still be in the WAL. Keep no paths in the status.
    stamp = []
    for item in entry["files"]:
        if Path(item["as"]).name != "borges-hoard.db":
            continue
        for suffix in ("", "-wal"):
            try:
                info = Path(item["from"] + suffix).stat()
                stamp.append([str(info.st_mtime_ns), info.st_size])
            except OSError:
                stamp.append(None)
    return stamp


def is_due(entry: dict, record: dict | None, now: datetime) -> bool:
    last_run = (record or {}).get("last_run") or {}
    last = _parse(last_run.get("finished"))
    if last is None:
        return True
    if entry.get("source") == "writer-library" and last_run.get("ok"):
        if last_run.get("library_stamp") != _library_stamp(entry):
            return True
    wait = entry["every_hours"] * 3600
    if not last_run.get("ok"):
        wait = min(wait, RETRY_S)
    return (now - last).total_seconds() >= wait

# ----------------------------------------------------------------------------- the snapshot


def _is_sqlite(path: Path) -> bool:
    with open(path, "rb") as handle:
        return handle.read(len(SQLITE_HEADER)) == SQLITE_HEADER


def copy_file(source, target) -> None:
    """A SQLite file through the backup API (read-only source, checked copy); anything else byte for byte."""
    source, target = Path(source), Path(target)
    if not source.is_file():
        raise OSError(f"no such file: {source.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not _is_sqlite(source):
        shutil.copy2(source, target)
        return
    part = target.with_name(target.name + ".part")
    part.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as origin, \
                closing(sqlite3.connect(part)) as copy:
            origin.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE").fetchall()
            verdict = [row[0] for row in copy.execute("PRAGMA integrity_check").fetchall()]
        if verdict != ["ok"]:
            raise sqlite3.DatabaseError(f"integrity_check failed on the copy of {source.name}: {verdict[0]}"[:200])
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def copy_tree(source, target, suffixes) -> int:
    source, target = Path(source), Path(target)
    if not source.is_dir():
        raise OSError(f"no such folder: {source.name}")
    count = 0
    for path in sorted(source.rglob("*")):
        if path.is_file() and (suffixes is None or path.suffix.lower() in suffixes):
            destination = target / path.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
            count += 1
    return count


def take_snapshot(data_dir, entry: dict) -> Path:
    """Build <data-dir>/refresh/<name> from the entry's files and trees; the old one goes only once the new is whole."""
    root = Path(data_dir) / SNAPSHOT_DIR
    final, work = root / entry["name"], root / (entry["name"] + ".new")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        for item in entry["files"]:
            copy_file(item["from"], work / item["as"])
        for item in entry["trees"]:
            copy_tree(item["from"], work / item["as"], item["suffixes"])
        if not (work / entry["source_path"]).exists():
            raise ValueError(f"source_path {entry['source_path']!r} is not in the snapshot")
        shutil.rmtree(final, ignore_errors=True)
        work.rename(final)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return final


# ----------------------------------------------------------------------------- the importer


def _quiet() -> dict:
    return {"stdin": subprocess.DEVNULL, "creationflags": NO_WINDOW}


def run_prepare(command: list[str], timeout: float = PREPARE_TIMEOUT_S) -> tuple[bool, str]:
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, shell=False, **_quiet())
    except subprocess.TimeoutExpired:
        return False, f"timed out after {int(timeout)} s"
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"[:200]
    if done.returncode:
        return False, f"exit {done.returncode}: {(done.stderr or done.stdout).strip()[-TAIL:]}"
    return True, ""


def run_importer(key: str, source_path, data_dir, timeout: float = IMPORT_TIMEOUT_S) -> dict:
    """The real runner: the importer as a subprocess of this interpreter. Returns exit_code, stdout, stderr."""
    command = [sys.executable, "-m", "mopple_hoard.migrate", "run", "--source", key,
               "--source-path", str(source_path), "--apply", "--data-dir", str(data_dir)]
    if key == "writer-library":
        command.append("--sync-library")
    if key == "personal":
        command.append("--sync-personal")
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, cwd=ROOT, **_quiet())
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "stdout": "", "stderr": f"timed out after {int(timeout)} s"}
    except OSError as exc:
        return {"exit_code": None, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}"[:200]}
    return {"exit_code": done.returncode, "stdout": done.stdout, "stderr": done.stderr}


def _scalar(value):
    if isinstance(value, str):
        return value[:120]
    return value if isinstance(value, (bool, int, float)) or value is None else ...


def summarize(stdout: str) -> dict | None:
    """The importer's JSON report cut down to scalars, small flat dicts and list lengths."""
    text = (stdout or "").strip()
    try:
        report = json.loads(text)
    except ValueError:
        start = text.find("{")
        try:
            report = json.loads(text[start:]) if start >= 0 else None
        except ValueError:
            report = None
    if not isinstance(report, dict):
        return None
    summary = {}
    for key, value in list(report.items())[:30]:
        if isinstance(value, list):
            summary[f"{key}_count"] = len(value)
        elif isinstance(value, dict):
            flat = {k: _scalar(v) for k, v in value.items()}
            if len(flat) <= 12 and ... not in flat.values():
                summary[key] = flat
            else:
                summary[f"{key}_count"] = len(value)
        else:
            summary[key] = _scalar(value)
    return summary


def _tail(*texts) -> str:
    for text in texts:
        if text and text.strip():
            return text.strip()[-TAIL:]
    return ""


# ----------------------------------------------------------------------------- the status item

STATUS_PREFIX = "hoard://mopple/refresh/"
STATUS_KIND = "refresh-status"
STATUS_SCOPE = {"sphere": "personal", "project": None, "world": None}
COUNT_GROUPS = ("changes", "expected", "acknowledged", "accepted", "remaining", "differences", "target")
COUNT_FIELDS = ("items", "documents", "chunks", "writes", "edge_requests")
MAX_COUNTS = 40


def _counts(summary) -> dict:
    """Numbers from the importer's summary as flat ``group.key`` entries (``changes.added``, ``expected.items``)."""
    counts = {}
    if not isinstance(summary, dict):
        return counts

    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    for field in COUNT_FIELDS:
        if number(summary.get(field)):
            counts[field] = summary[field]
    for group in COUNT_GROUPS:
        values = summary.get(group)
        if isinstance(values, dict):
            for key, value in sorted(values.items()):
                if number(value):
                    counts[f"{group}.{key}"] = value
    return dict(list(counts.items())[:MAX_COUNTS])


def freshness(name: str, record: dict) -> dict:
    """The stable, content-free summary of one source's last run that third parties read from the store."""
    summary = record.get("summary") if isinstance(record.get("summary"), dict) else {}
    status = summary.get("status")
    if not isinstance(status, str) or not status:
        status = "skipped" if record.get("skipped") else ("complete" if record.get("ok") else "failed")
    return {"source": name, "started_at": record.get("started"), "finished_at": record.get("finished"),
            "seconds": record.get("seconds"), "ok": bool(record.get("ok")), "status": status,
            "stage": record.get("stage"), "exit_code": record.get("exit_code"), "counts": _counts(summary)}


def publish_status(data_dir, name: str, record: dict, last_ok=None) -> None:
    """Write (or rewrite) ``hoard://mopple/refresh/<name>`` in the instance's own store."""
    from ..store import open_store

    meta = {**freshness(name, record), "last_ok": last_ok}
    open_store(data_dir).put_item(
        STATUS_PREFIX + name, STATUS_KIND, f"Refresh status: {name}", "", scope=STATUS_SCOPE,
        source={"app": "mopple", "kind": "refresh", "name": name}, meta=meta, by_app="mopple",
    )


# ----------------------------------------------------------------------------- the lock file


def _lock_path(data_dir) -> Path:
    return Path(data_dir) / LOCK_FILE


def _lock_fresh(data_dir, clock=_utcnow) -> bool:
    try:
        held = json.loads(_lock_path(data_dir).read_text(encoding="utf-8"))
        since = _parse(held.get("time"))
    except (OSError, ValueError, AttributeError):
        return False
    return since is not None and (clock() - since).total_seconds() < LOCK_STALE_S


def _take_lock(data_dir, clock=_utcnow) -> bool:
    path = _lock_path(data_dir)
    for _ in range(2):
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_fresh(data_dir, clock):
                return False
            path.unlink(missing_ok=True)  # stale: the process that wrote it is long gone
            continue
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump({"pid": os.getpid(), "time": _stamp(clock())}, out)
        return True
    return False


def _drop_lock(data_dir) -> None:
    path = _lock_path(data_dir)
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def is_running(data_dir, clock=_utcnow) -> bool:
    return _LOCK.locked() or _PENDING > 0 or _lock_fresh(data_dir, clock)

# ----------------------------------------------------------------------------- one refresh


def _attempt(data_dir, entry: dict, runner, prepare_runner, clock) -> dict:
    started = clock()
    record = {"started": _stamp(started), "finished": None, "seconds": 0.0, "exit_code": None, "ok": False,
              "error": "", "summary": None, "stage": "prepare"}

    def finish(**fields) -> dict:
        ended = clock()
        record.update(fields, finished=_stamp(ended), seconds=round((ended - started).total_seconds(), 2))
        return record

    central = None
    if entry["source"] == "darwin":
        from .darwin import central_revision
        target = Path(data_dir) / "mopple.db"
        try:
            if central_revision(target) is not None:
                central = target
        except (OSError, sqlite3.Error) as exc:
            return finish(error=f"Darwin workspace unavailable: {type(exc).__name__}")
    if entry["prepare"] and central is None:
        good, why = prepare_runner(entry["prepare"])
        if not good:
            return finish(skipped=True, error=f"prepare failed: {why}"[:300])
    record["stage"] = "snapshot"
    if entry["source"] == "writer-library":
        record["library_stamp"] = _library_stamp(entry)
    try:
        source = central or (take_snapshot(data_dir, entry) / entry["source_path"])
    except (OSError, ValueError, sqlite3.Error) as exc:
        return finish(error=f"snapshot failed: {type(exc).__name__}: {exc}"[:300])
    record["stage"] = "import"
    try:
        done = runner(entry["source"], source.resolve(), Path(data_dir))
    except Exception as exc:  # noqa: BLE001 - a broken runner must not stop the next source
        return finish(error=f"import failed: {type(exc).__name__}: {exc}"[:300])
    code = done.get("exit_code")
    ok = code == 0
    return finish(exit_code=code, ok=ok, summary=summarize(done.get("stdout", "")),
                  error="" if ok else _tail(done.get("stderr"), done.get("stdout")) or "import failed")


def refresh(data_dir, *, only=None, force: bool = False, runner=None, prepare_runner=None, clock=_utcnow,
            publisher=None) -> dict:
    """Run every source that is due (all of them with force, or just those named in only). One failure never stops the rest.

    runner(key, source_path, data_dir) -> {"exit_code", "stdout", "stderr"} launches an importer; the default is the
    real subprocess. prepare_runner(command) -> (ok, reason) runs a source's prepare command.
    publisher(data_dir, name, record, last_ok) records the run in the store (default: publish_status).
    """
    data_dir = Path(data_dir)
    plan = load_plan(data_dir)
    out = {"ok": True, "enabled": plan is not None, "busy": False, "ran": [], "failed": [], "not_due": [],
           "unknown": [], "results": {}}
    if plan is None:
        return out
    names = {entry["name"] for entry in plan["sources"]}
    out["unknown"] = [name for name in only or [] if name not in names]
    runner = runner or run_importer
    prepare_runner = prepare_runner or run_prepare
    publisher = publisher or publish_status
    if not _LOCK.acquire(blocking=False):
        return {**out, "busy": True}
    try:
        if not _take_lock(data_dir, clock):
            return {**out, "busy": True}
        try:
            state = _load_state(data_dir)
            changed = False
            for entry in plan["sources"]:
                # The apps a source writes come from the plan and the importer, so every source of the plan gets
                # them, run or not: freshness reads them instead of guessing the app from the source's name.
                if entry["name"] in state["sources"]:
                    known = state["sources"][entry["name"]]
                    apps = origin_apps(entry, known)
                    if known.get("apps") != apps:
                        known["apps"] = apps
                        changed = True
                if only is not None and entry["name"] not in only:
                    continue
                known = state["sources"].get(entry["name"])
                if not force and not is_due(entry, known, clock()):
                    out["not_due"].append(entry["name"])
                    continue
                record = _attempt(data_dir, entry, runner, prepare_runner, clock)
                known = state["sources"].setdefault(entry["name"], {"last_ok": None})
                known["last_run"] = record
                if record["ok"]:
                    known["last_ok"] = record["finished"]
                if reported_app(entry, known):
                    known["reported_app"] = reported_app(entry, known)
                known["apps"] = origin_apps(entry, known)
                try:
                    publisher(data_dir, entry["name"], record, known["last_ok"])
                    record["published"] = True
                except Exception as exc:  # noqa: BLE001 - the state file still records the run
                    record["published"] = False
                    record["publish_error"] = type(exc).__name__
                out["results"][entry["name"]] = record
                out["ran" if record["ok"] else "failed"].append(entry["name"])
                _save_state(data_dir, state)
                changed = False
            if changed:
                _save_state(data_dir, state)
        finally:
            _drop_lock(data_dir)
    finally:
        _LOCK.release()
    return out


# ----------------------------------------------------------------------------- status and background runs


def status(data_dir, clock=_utcnow) -> dict:
    """The plan without paths, the state of each source and whether a refresh is running."""
    data_dir = Path(data_dir)
    plan = load_plan(data_dir)
    background = _BACKGROUND.get(str(data_dir.resolve()))
    out = {"enabled": plan is not None, "running": is_running(data_dir, clock), "plan_file": PLAN_FILE,
           "background": dict(background.state) if background is not None else None,
           "problems": plan["problems"] if plan else [], "sources": []}
    if plan is None:
        return out
    state, now = _load_state(data_dir), clock()
    for entry in plan["sources"]:
        known = state["sources"].get(entry["name"]) or {}
        out["sources"].append({
            "name": entry["name"], "source": entry["source"], "every_hours": entry["every_hours"],
            "files": len(entry["files"]), "trees": len(entry["trees"]), "prepare": bool(entry["prepare"]),
            "due": is_due(entry, known, now), "last_ok": known.get("last_ok"), "last_run": known.get("last_run"),
            "apps": origin_apps(entry, known),
        })
    return out


def start_run(data_dir, *, only=None, force: bool = False, runner=None, prepare_runner=None, publisher=None) -> dict:
    """Start a refresh in the background and answer at once."""
    global _PENDING
    data_dir = Path(data_dir)
    plan = load_plan(data_dir)
    if plan is None:
        return {"started": False, "reason": f"This instance has no {PLAN_FILE}."}
    unknown = [name for name in only or [] if name not in {entry["name"] for entry in plan["sources"]}]
    if unknown:
        raise ValueError(f"No such source in the plan: {', '.join(unknown)}")
    with _PENDING_LOCK:
        if is_running(data_dir):
            return {"started": False, "reason": "A refresh is already running."}
        _PENDING += 1

    def work() -> None:
        global _PENDING
        try:
            refresh(data_dir, only=only, force=force, runner=runner, prepare_runner=prepare_runner,
                    publisher=publisher)
        finally:
            with _PENDING_LOCK:
                _PENDING -= 1

    threading.Thread(target=work, name="mopple-sources-refresh-run", daemon=True).start()
    return {"started": True, "only": only, "force": force}


def request_library_refresh(data_dir):
    """Catch up a changed library on first search without waiting for the next background tick."""
    if not enabled():
        return
    plan = load_plan(data_dir)
    if not plan:
        return
    known = _load_state(Path(data_dir))["sources"]
    names = [entry["name"] for entry in plan["sources"] if entry["source"] == "writer-library"
             and is_due(entry, known.get(entry["name"]), _utcnow())]
    if names:
        start_run(data_dir, only=names)


class Refresher:
    """A small thread: wakes every few minutes, refreshes what is due, sleeps. Quiet for the first minutes after start."""

    def __init__(self, data_dir, *, interval_s: float = WAKE_S, warmup_s: float = WARMUP_S, step=None):
        self._data_dir = Path(data_dir)
        self._interval, self._warmup = interval_s, warmup_s
        self._step = step
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.state = {"status": "waiting", "wakes": 0, "last_wake": None, "error": None}

    def _run(self) -> None:
        if self._stop.wait(self._warmup):
            return
        while True:
            self.state.update(status="running", last_wake=_stamp(_utcnow()), wakes=self.state["wakes"] + 1)
            try:
                (self._step or refresh)(self._data_dir)
                self.state.update(status="idle", error=None)
            except Exception as exc:  # noqa: BLE001 - the next wake tries again
                self.state.update(status="error", error=f"{type(exc).__name__}: {exc}"[:200])
            if self._stop.wait(self._interval):
                return

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            _BACKGROUND[str(self._data_dir.resolve())] = self
            self._thread = threading.Thread(target=self._run, name="mopple-sources-refresh", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()


# ----------------------------------------------------------------------------- routes


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    only: list[str] | None = None
    force: bool = False


def install_routes(app) -> None:
    def data_dir() -> Path:
        return Path(app.state.settings.data_dir)

    def get_refresh() -> dict:
        """Plan summary, state of each source and whether a refresh is running."""
        return status(data_dir())

    def post_run(body: RunRequest | None = None) -> dict:
        """Start a refresh in the background; only names sources, force ignores every_hours."""
        body = body or RunRequest()
        try:
            return start_run(data_dir(), only=body.only, force=body.force)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    app.add_api_route("/api/refresh", get_refresh, methods=["GET"])
    app.add_api_route("/api/refresh/run", post_run, methods=["POST"])
