import json
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from mopple_hoard.migrate import refresh as module


def make_db(path, rows=("one",), wal=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    if wal:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE IF NOT EXISTS t(v TEXT)")
    db.executemany("INSERT INTO t VALUES (?)", [(r,) for r in rows])
    db.commit()
    return db


def rows_of(path):
    with closing(sqlite3.connect(path)) as db:
        return [r[0] for r in db.execute("SELECT v FROM t ORDER BY rowid")]


def write_plan(data_dir, *sources):
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / module.PLAN_FILE).write_text(json.dumps({"sources": list(sources)}), encoding="utf-8")


def source(tmp_path, name, key="hypatia", **extra):
    db = tmp_path / "apps" / f"{name}.db"
    make_db(db, rows=(name,)).close()
    return {"name": name, "source": key, "files": [{"from": str(db), "as": f"{name}.db"}], **extra}


class Runner:
    """Stands in for the importer subprocess: records what it was given, answers from a script."""

    def __init__(self, answers=None):
        self.calls, self.answers, self.seen = [], answers or {}, {}

    def __call__(self, key, source_path, data_dir):
        self.calls.append((key, os.fspath(source_path), os.fspath(data_dir)))
        self.seen[key] = rows_of(source_path) if str(source_path).endswith(".db") else None
        answer = self.answers.get(key, {})
        if isinstance(answer, Exception):
            raise answer
        return {"exit_code": 0, "stdout": json.dumps({"complete": True, "created": 3}), "stderr": "", **answer}


@pytest.fixture
def data(tmp_path):
    return tmp_path / "data"


def hours_ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_state(data_dir, **sources):
    body = {name: {"last_ok": when, "last_run": {"finished": when, "ok": True}} for name, when in sources.items()}
    (data_dir / module.STATE_FILE).write_text(json.dumps({"version": 1, "sources": body}), encoding="utf-8")


def test_no_plan_file_does_nothing(data, tmp_path):
    runner = Runner()
    out = module.refresh(data, runner=runner)
    assert out["enabled"] is False and out["ran"] == [] and not runner.calls
    assert not (data / module.STATE_FILE).exists() and not (data / module.SNAPSHOT_DIR).exists()
    assert module.status(data)["enabled"] is False
    assert module.start_run(data)["started"] is False


def test_snapshot_is_a_coherent_read_only_copy(data, tmp_path, monkeypatch):
    live = tmp_path / "apps" / "live.db"
    writer = make_db(live, rows=("a", "b"), wal=True)
    writer.execute("INSERT INTO t VALUES ('in the wal only')")
    writer.commit()
    assert (tmp_path / "apps" / "live.db-wal").stat().st_size > 0
    before = live.read_bytes()
    notes = tmp_path / "apps" / "notes"
    (notes / "sub").mkdir(parents=True)
    (notes / "a.MD").write_text("keep", encoding="utf-8")
    (notes / "sub" / "b.json").write_text("{}", encoding="utf-8")
    (notes / "skip.bin").write_bytes(b"x")
    (tmp_path / "apps" / "plain.txt").write_text("as is", encoding="utf-8")
    write_plan(data, {"name": "live", "source": "hypatia", "source_path": "live.db",
                      "files": [{"from": str(live), "as": "live.db"}, {"from": str(tmp_path / "apps" / "plain.txt"), "as": "docs/plain.txt"}],
                      "trees": [{"from": str(notes), "as": "notes", "suffixes": [".md", "json"]}]})
    opened = []
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: opened.append((a, k)) or real(*a, **k))
    runner = Runner()
    out = module.refresh(data, runner=runner)
    untouched = live.read_bytes() == before
    writer.close()
    assert out["ran"] == ["live"]
    snap = data / module.SNAPSHOT_DIR / "live"
    assert rows_of(snap / "live.db") == ["a", "b", "in the wal only"] == runner.seen["hypatia"]
    assert (snap / "docs" / "plain.txt").read_text(encoding="utf-8") == "as is"
    assert sorted(p.relative_to(snap / "notes").as_posix() for p in (snap / "notes").rglob("*") if p.is_file()) == ["a.MD", "sub/b.json"]
    assert any(k.get("uri") and "mode=ro" in a[0] and "live.db" in a[0] for a, k in opened)
    assert untouched
    assert runner.calls[0][1] == str((snap / "live.db").resolve())
    assert not list((data / module.SNAPSHOT_DIR).glob("*.new"))


def test_a_copy_that_fails_integrity_is_refused(data, tmp_path, monkeypatch):
    write_plan(data, source(tmp_path, "one"))
    real = sqlite3.Connection.execute

    class Bad(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith("PRAGMA integrity_check"):
                return real(self, "SELECT 'row 1 missing from index'")
            return real(self, sql, *args)

    real_connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real_connect(*a, **{**k, "factory": Bad}))
    runner = Runner()
    out = module.refresh(data, runner=runner)
    assert out["failed"] == ["one"] and not runner.calls
    assert "integrity_check" in out["results"]["one"]["error"]
    assert not (data / module.SNAPSHOT_DIR / "one").exists()


def test_due_and_not_due(data, tmp_path):
    write_plan(data, source(tmp_path, "fresh", every_hours=12), source(tmp_path, "stale", every_hours=12),
               source(tmp_path, "never", every_hours=12))
    write_state(data, fresh=hours_ago(1), stale=hours_ago(13))
    runner = Runner()
    out = module.refresh(data, runner=runner)
    assert out["not_due"] == ["fresh"] and out["ran"] == ["stale", "never"]
    assert len(runner.calls) == 2
    again = module.refresh(data, runner=runner)
    assert again["ran"] == [] and sorted(again["not_due"]) == ["fresh", "never", "stale"]


def test_force_and_only(data, tmp_path):
    write_plan(data, source(tmp_path, "a"), source(tmp_path, "b"))
    write_state(data, a=hours_ago(1), b=hours_ago(1))
    runner = Runner()
    assert module.refresh(data, runner=runner)["ran"] == []
    assert module.refresh(data, runner=runner, force=True)["ran"] == ["a", "b"]
    out = module.refresh(data, runner=runner, only=["b", "ghost"], force=True)
    assert out["ran"] == ["b"] and out["unknown"] == ["ghost"] and len(runner.calls) == 3
    assert module.refresh(data, runner=runner, only=["a"])["not_due"] == ["a"]


def test_a_failing_prepare_skips_only_that_source(data, tmp_path):
    marker = tmp_path / "prepared.txt"
    bad = source(tmp_path, "far", prepare=[sys.executable, "-c", "import sys; sys.stderr.write('machine is off'); sys.exit(3)"])
    good = source(tmp_path, "near", prepare=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"])
    write_plan(data, bad, good)
    runner = Runner()
    out = module.refresh(data, runner=runner)
    assert out["failed"] == ["far"] and out["ran"] == ["near"]
    record = out["results"]["far"]
    assert record["skipped"] is True and record["ok"] is False and record["stage"] == "prepare"
    assert "prepare failed" in record["error"] and "machine is off" in record["error"]
    assert marker.exists() and len(runner.calls) == 1
    assert not (data / module.SNAPSHOT_DIR / "far").exists()
    missing = module.refresh(data, runner=runner, only=["far"], force=True, prepare_runner=module.run_prepare)
    assert missing["failed"] == ["far"]


def test_a_failing_importer_does_not_stop_the_next_source(data, tmp_path):
    write_plan(data, source(tmp_path, "first"), source(tmp_path, "second", key="links"), source(tmp_path, "third", key="documents"))
    runner = Runner({"hypatia": {"exit_code": 1, "stdout": "", "stderr": "Traceback\nhypatia: run failed (OSError)"},
                     "documents": RuntimeError("boom")})
    out = module.refresh(data, runner=runner)
    assert out["failed"] == ["first", "third"] and out["ran"] == ["second"]
    assert [c[0] for c in runner.calls] == ["hypatia", "links", "documents"]
    assert "run failed (OSError)" in out["results"]["first"]["error"]
    assert "RuntimeError: boom" in out["results"]["third"]["error"]
    state = json.loads((data / module.STATE_FILE).read_text(encoding="utf-8"))
    assert state["version"] == 1 and set(state["sources"]) == {"first", "second", "third"}
    assert state["sources"]["first"]["last_ok"] is None
    assert state["sources"]["second"]["last_ok"] == state["sources"]["second"]["last_run"]["finished"]
    ok = state["sources"]["second"]["last_run"]
    assert ok["ok"] is True and ok["exit_code"] == 0 and ok["summary"] == {"complete": True, "created": 3}
    assert set(ok) >= {"started", "finished", "seconds", "exit_code", "ok", "error", "summary", "stage"}
    assert "stdout" not in json.dumps(state)
    # a failed source is retried soon, not after every_hours
    assert module.is_due({"every_hours": 24}, state["sources"]["first"], datetime.now(timezone.utc) + timedelta(hours=1))
    assert not module.is_due({"every_hours": 24}, state["sources"]["second"], datetime.now(timezone.utc) + timedelta(hours=1))

def test_one_refresh_at_a_time(data, tmp_path):
    write_plan(data, source(tmp_path, "a"))
    inner = {}

    def nested(key, path, data_dir):
        lock = json.loads((data / module.LOCK_FILE).read_text(encoding="utf-8"))
        inner["lock"] = lock
        inner["again"] = module.refresh(data, runner=Runner(), force=True)
        inner["running"] = module.status(data)["running"]
        return {"exit_code": 0, "stdout": "{}", "stderr": ""}

    out = module.refresh(data, runner=nested)
    assert out["ran"] == ["a"]
    assert inner["again"]["busy"] is True and inner["again"]["ran"] == [] and inner["running"] is True
    assert inner["lock"]["pid"] == os.getpid() and inner["lock"]["time"]
    assert not (data / module.LOCK_FILE).exists() and module.status(data)["running"] is False


def test_lock_file_of_another_process_blocks_until_stale(data, tmp_path):
    write_plan(data, source(tmp_path, "a"))
    lock = data / module.LOCK_FILE
    lock.write_text(json.dumps({"pid": 999999, "time": hours_ago(1)}), encoding="utf-8")
    runner = Runner()
    out = module.refresh(data, runner=runner)
    assert out["busy"] is True and not runner.calls and lock.exists()
    assert module.status(data)["running"] is True
    lock.write_text(json.dumps({"pid": 999999, "time": hours_ago(4)}), encoding="utf-8")
    assert module.refresh(data, runner=runner)["ran"] == ["a"]
    assert not lock.exists()


def test_plan_problems_are_reported_not_fatal(data, tmp_path):
    good = source(tmp_path, "good")
    write_plan(data, good, {"name": "x", "source": "nope", "files": [{"from": "a"}]},
               {"name": "esc", "source": "hypatia", "files": [{"from": "a", "as": "../out.db"}]},
               {"name": "good", "source": "hypatia", "files": [{"from": "a"}]},
               {"name": "arc", "source": "operational-a", "files": [{"from": "a"}]},
               {"name": "empty", "source": "hypatia"}, {"name": "slow", "source": "hypatia", "every_hours": 0,
                                                       "files": [{"from": "a"}]})
    status = module.status(data)
    assert [s["name"] for s in status["sources"]] == ["good"] and len(status["problems"]) == 6
    (data / module.PLAN_FILE).write_text("{not json", encoding="utf-8")
    broken = module.status(data)
    assert broken["enabled"] is True and broken["sources"] == [] and len(broken["problems"]) == 1


def test_defaults_of_the_plan(data, tmp_path):
    write_plan(data, {"name": "hypatia", "files": [{"from": "E:\\x\\hypatia-hoard.db"}]},
               {"name": "docs", "source": "documents", "trees": [{"from": "E:\\x\\data", "suffixes": ["MD"]}]})
    one, two = module.load_plan(data)["sources"]
    assert one["source"] == "hypatia" and one["every_hours"] == 24 and one["source_path"] == "hypatia-hoard.db"
    assert two["source_path"] == "." and two["trees"][0]["as"] == "data" and two["trees"][0]["suffixes"] == [".md"]


def test_the_state_names_the_apps_each_source_writes(data, tmp_path):
    write_plan(data, source(tmp_path, "hub", key="hub"), source(tmp_path, "photos", key="data-files-photos"),
               source(tmp_path, "papers", key="documents"),
               source(tmp_path, "kafka-docs", key="documents", apps=["Kafka", "kafka"]))
    answer = {"stdout": json.dumps({"complete": True, "source_app": "coase"})}
    module.refresh(data, runner=Runner({"documents": answer}))
    state = json.loads((data / module.STATE_FILE).read_text(encoding="utf-8"))["sources"]
    assert state["hub"]["apps"] == ["agora"]                                  # not "hub": what the importer writes
    assert state["photos"]["apps"] == ["atlas", "daguerre", "nightingale"]
    assert state["papers"]["apps"] == ["coase"]                               # the one app the run reported reading
    assert state["kafka-docs"]["apps"] == ["kafka"]                           # the plan wins over the report
    assert {s["name"]: s["apps"] for s in module.status(data)["sources"]} == {
        "hub": ["agora"], "photos": ["atlas", "daguerre", "nightingale"], "papers": ["coase"], "kafka-docs": ["kafka"]}
    failed = {"exit_code": 1, "stdout": "", "stderr": "no report"}            # a failed run keeps what was reported
    module.refresh(data, runner=Runner({"documents": failed}), force=True, only=["papers"])
    known = json.loads((data / module.STATE_FILE).read_text(encoding="utf-8"))["sources"]["papers"]
    assert known["last_run"]["ok"] is False and known["apps"] == ["coase"] and known["reported_app"] == "coase"
    lying = {"stdout": json.dumps({"complete": True, "source_app": "ledger"})}  # not an app the importer writes
    module.refresh(data, runner=Runner({"documents": lying}), force=True, only=["papers"])
    assert json.loads((data / module.STATE_FILE).read_text(encoding="utf-8"))["sources"]["papers"]["apps"] == ["coase"]


def test_a_failed_run_still_names_its_apps_without_its_error(data, tmp_path):
    write_plan(data, source(tmp_path, "hub", key="hub"))
    module.refresh(data, runner=Runner({"hub": {"exit_code": 1, "stdout": "", "stderr": "boom at C:/secret/path"}}))
    known = json.loads((data / module.STATE_FILE).read_text(encoding="utf-8"))["sources"]["hub"]
    assert known["apps"] == ["agora"] and known["last_run"]["ok"] is False
    assert module.origin_apps(module.load_plan(data)["sources"][0], known) == ["agora"]


def test_an_old_state_gets_the_apps_even_when_nothing_is_due(data, tmp_path):
    write_plan(data, source(tmp_path, "hub", key="hub"), source(tmp_path, "faustus-memory", key="faustus-memory"))
    write_state(data, hub=hours_ago(1))                                       # written before apps were recorded
    runner = Runner()
    out = module.refresh(data, runner=runner, only=["faustus-memory"])
    assert out["ran"] == ["faustus-memory"] and [key for key, *_ in runner.calls] == ["faustus-memory"]
    state = json.loads((data / module.STATE_FILE).read_text(encoding="utf-8"))["sources"]
    assert state["hub"]["apps"] == ["agora"] and state["faustus-memory"]["apps"] == ["faustus"]
    before = (data / module.STATE_FILE).read_text(encoding="utf-8")
    assert module.refresh(data, runner=runner)["not_due"] == ["hub", "faustus-memory"]
    assert (data / module.STATE_FILE).read_text(encoding="utf-8") == before   # nothing new: nothing rewritten


def test_the_apps_of_a_plan_must_be_among_the_importers(data, tmp_path):
    write_plan(data, source(tmp_path, "a", key="documents", apps=["ledger"]), source(tmp_path, "b", key="hub", apps=[]),
               source(tmp_path, "c", key="hub", apps="agora"), source(tmp_path, "d", key="documents", apps=["cicero"]))
    plan = module.load_plan(data)
    assert [entry["name"] for entry in plan["sources"]] == ["d"] and plan["sources"][0]["apps"] == ["cicero"]
    assert len(plan["problems"]) == 3 and "kafka, coase, cicero" in plan["problems"][0]


def test_every_importer_that_writes_to_the_store_names_its_apps():
    from mopple_hoard.migrate import IMPORTERS, darwin, faustus_brain, faustus_documents, hypatia, links

    for importer in IMPORTERS.values():
        assert bool(importer.apps) == (importer.destination == "store"), importer.key
        assert all(app == app.strip().lower() and app for app in importer.apps)
    assert IMPORTERS["darwin"].apps == (darwin.APP,) and IMPORTERS["links"].apps == (links.APP,)
    assert IMPORTERS["hypatia"].apps == (hypatia._APP,)
    assert IMPORTERS["faustus-brain"].apps == (faustus_brain._APP,) == IMPORTERS["faustus-documents"].apps


def test_summary_is_compact():
    big = {"complete": True, "created": 4, "name": "x" * 500, "items": list(range(900)),
           "counts": {"a": 1, "b": 2}, "wide": {str(i): i for i in range(40)}, "nested": {"a": {"b": 1}}}
    out = module.summarize("noise before\n" + json.dumps(big))
    assert out["created"] == 4 and len(out["name"]) == 120 and out["items_count"] == 900
    assert out["counts"] == {"a": 1, "b": 2} and out["wide_count"] == 40 and out["nested_count"] == 1
    assert module.summarize("not json") is None and module.summarize("[1]") is None


def test_the_real_runner_launches_the_cli(tmp_path):
    done = module.run_importer("hypatia", tmp_path / "missing.db", tmp_path / "data", timeout=120)
    assert done["exit_code"] == 1 and "hypatia: run failed" in done["stderr"]


def test_background_thread_waits_before_its_first_run(data):
    calls = threading.Event()
    quiet = module.Refresher(data, interval_s=0.05, warmup_s=30, step=lambda d: calls.set())
    quiet.start()
    time.sleep(0.3)
    assert not calls.is_set() and quiet.state["status"] == "waiting"
    quiet.stop()
    eager = module.Refresher(data, interval_s=0.05, warmup_s=0, step=lambda d: calls.set())
    eager.start()
    assert calls.wait(5)
    eager.stop()
    assert eager.state["wakes"] >= 1 and eager.state["error"] is None


def test_background_thread_survives_a_failing_step(data):
    seen = threading.Event()

    def step(_):
        seen.set()
        raise RuntimeError("down")

    thread = module.Refresher(data, interval_s=0.05, warmup_s=0, step=step)
    thread.start()
    assert seen.wait(5)
    time.sleep(0.2)
    thread.stop()
    assert thread.state["status"] == "error" and "down" in thread.state["error"] and thread.state["wakes"] >= 2


def wait_idle(client, path="/api/refresh"):
    for _ in range(200):
        body = client.get(path).json()
        if not body["running"]:
            return body
        time.sleep(0.05)
    raise AssertionError("refresh did not finish")


@pytest.fixture
def served(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from mopple_hoard import app as app_module

    monkeypatch.setenv("HOARD_EVENTS", "0")
    runner = Runner()
    monkeypatch.setattr(module, "run_importer", runner)
    data = tmp_path / "profile"
    data.mkdir()
    with TestClient(app_module.create_app(data)) as client:
        client.runner, client.data = runner, data
        yield client


def test_routes(served, tmp_path):
    status = served.get("/api/refresh").json()
    assert status["enabled"] is False and status["sources"] == [] and status["running"] is False
    assert served.post("/api/refresh/run").json()["started"] is False
    plan = source(tmp_path, "alpha", every_hours=6, prepare=[sys.executable, "-c", "pass"])
    write_plan(served.data, plan, source(tmp_path, "beta"))
    listed = served.get("/api/refresh").json()
    assert [s["name"] for s in listed["sources"]] == ["alpha", "beta"] and listed["sources"][0]["prepare"] is True
    assert all(s["due"] and s["last_run"] is None for s in listed["sources"])
    assert str(tmp_path / "apps") not in json.dumps(listed) and "from" not in json.dumps(listed["sources"])
    assert served.post("/api/refresh/run", json={"only": ["ghost"]}).status_code == 400
    assert served.post("/api/refresh/run", json={"surprise": 1}).status_code == 422
    assert served.post("/api/refresh/run", json={"only": ["alpha"]}).json()["started"] is True
    done = wait_idle(served)
    by_name = {s["name"]: s for s in done["sources"]}
    assert by_name["alpha"]["last_run"]["ok"] is True and by_name["alpha"]["due"] is False
    assert by_name["beta"]["last_run"] is None
    assert [c[0] for c in served.runner.calls] == ["hypatia"]
    assert served.post("/api/refresh/run", json={}).json()["started"] is True
    wait_idle(served)
    assert len(served.runner.calls) == 2  # alpha was not due again, beta was
    assert served.post("/api/refresh/run", json={"force": True}).json()["started"] is True
    wait_idle(served)
    assert len(served.runner.calls) == 4


def test_tool(served, tmp_path):
    token = (served.data / "mcp-token").read_text(encoding="utf-8").strip()
    headers = {"Authorization": f"Bearer {token}"}

    def call(**args):
        reply = served.post("/api/agent/mopple_sources_refresh", json=args, headers=headers)
        assert reply.status_code == 200, reply.text
        return reply.json()

    assert call()["enabled"] is False
    write_plan(served.data, source(tmp_path, "alpha"))
    status = call(action="status")
    assert status["ok"] is True and status["enabled"] and status["sources"][0]["name"] == "alpha"
    assert call(action="run", only=["ghost"])["kind"] == "invalid_arguments"
    assert call(action="run", force=True, only=["alpha"])["started"] is True
    wait_idle(served)
    assert call()["sources"][0]["last_run"]["ok"] is True
    assert served.post("/api/agent/mopple_sources_refresh", json={"action": "run"}).status_code == 401
    assert "mopple_sources_refresh" in {t["name"] for t in served.get("/api/agent/tools").json()["tools"]}

def test_each_run_leaves_a_status_item_in_the_store(data, tmp_path):
    from mopple_hoard.store import open_store

    write_plan(data, source(tmp_path, "a"), source(tmp_path, "b", key="links"))
    report = {"status": "complete", "changes": {"added": 2, "unchanged": 5}, "expected": {"items": 2},
              "documents": 1, "acknowledged": {"items": 2}, "note": "free text is never copied"}
    runner = Runner({"hypatia": {"stdout": json.dumps(report)},
                     "links": {"exit_code": 1, "stdout": "", "stderr": "links: run failed (OSError)"}})
    out = module.refresh(data, runner=runner)
    assert out["results"]["a"]["published"] is True and out["results"]["b"]["published"] is True
    store = open_store(data)
    good = store.get_item("hoard://mopple/refresh/a", scope=module.STATUS_SCOPE)
    assert good["kind"] == module.STATUS_KIND
    meta = good["meta"]
    assert meta["ok"] is True and meta["status"] == "complete" and meta["source"] == "a"
    assert meta["finished_at"] == out["results"]["a"]["finished"] == meta["last_ok"]
    assert meta["counts"] == {"documents": 1, "changes.added": 2, "changes.unchanged": 5,
                              "expected.items": 2, "acknowledged.items": 2}
    assert "free text" not in json.dumps(good)
    bad = store.get_item("hoard://mopple/refresh/b", scope=module.STATUS_SCOPE)["meta"]
    assert (bad["ok"], bad["status"], bad["exit_code"], bad["counts"], bad["last_ok"]) == (False, "failed", 1, {}, None)

    module.refresh(data, runner=Runner(), only=["a"], force=True)
    again = open_store(data).get_item("hoard://mopple/refresh/a", scope=module.STATUS_SCOPE)["meta"]
    assert again["finished_at"] >= meta["finished_at"] and again["status"] == "complete"


def test_a_failing_status_write_does_not_fail_the_run(data, tmp_path):
    write_plan(data, source(tmp_path, "a"))

    def broken(*args):
        raise OSError("store unavailable")

    out = module.refresh(data, runner=Runner(), publisher=broken)
    assert out["ran"] == ["a"]
    assert out["results"]["a"]["published"] is False
    assert out["results"]["a"]["publish_error"] == "OSError"


def test_freshness_of_a_skipped_run():
    record = {"started": "s", "finished": "f", "seconds": 0.1, "exit_code": None, "ok": False,
              "skipped": True, "summary": None, "stage": "prepare"}
    meta = module.freshness("x", record)
    assert meta["status"] == "skipped" and meta["counts"] == {} and meta["ok"] is False