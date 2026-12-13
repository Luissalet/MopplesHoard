"""Recall quality bench: a fixed set of memories and questions run against Mopple's own recall, scored and kept.

The corpus and the questions come from Faustus's memory recall bench (``src/bench/memory_recall.py``: 56 memories,
36 questions) moved to Mopple's terms: the owner's general memories live in the ``personal`` sphere, the Atlas project
in ``work/atlas`` and the other person's in ``freelance`` (``freelance/zephyr``), so a leak is a hit from a sphere the
question was not asked in. Memories come from several family apps (Faustus, Ágora, Links, Borges, Kafka); older
versions of a contradiction end when the newer starts, and expired ones ended before the fixed instant of the run.

A run loads the corpus into a fresh store in a temporary folder (never the instance's own), with the instance's
embedding model or none, and asks every question in each mode: ``hybrid`` (the classic recall agents use), ``text``
(words only), ``meaning`` (the vector lane alone) and ``phrase`` (exact phrases, on their own probes). It reports
hit@1, hit@5, recall@5, MRR, forbidden hits, hits from other spheres, expired or superseded hits and latency, and
keeps every run under ``<data>/recall-quality`` to compare before and after changing the embedding model, the index
or an import.

    python -m mopple_hoard.store.quality run DATA_DIR [--label TEXT] [--embedder instance|none]
    python -m mopple_hoard.store.quality compare DATA_DIR RUN_A RUN_B
"""

from __future__ import annotations

import json
import shutil
import statistics
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ANCHOR = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
AS_OF = ANCHOR.isoformat()
K = 5
DEPTH = 10
MODES = ("hybrid", "text", "meaning", "phrase")
SCOPES = {
    "P": {"sphere": "personal"},
    "W": {"sphere": "work", "project": "atlas"},
    "F": {"sphere": "freelance"},
    "FZ": {"sphere": "freelance", "project": "zephyr"},
}
#: The scope a question is asked in: the sphere alone for general memories, the sphere and project otherwise.
ASK = {"P": ({"sphere": "personal"}, "sphere"), "W": ({"sphere": "work", "project": "atlas"}, None),
       "F": ({"sphere": "freelance"}, "sphere"), "FZ": ({"sphere": "freelance", "project": "zephyr"}, None)}
APPS = {"preference": ("faustus", "memory"), "fact": ("faustus", "memory"), "procedure": ("kafka", "note"),
        "decision": ("agora", "decision"), "duplicate": ("borges", "note"), "episode": ("links", "note")}

# (key, text, scope, type, start in days from ANCHOR, end in days from ANCHOR or None)
CORPUS = (
    ("pref_editor", "Alice prefers using Neovim as her code editor.", "P", "preference", -30, None),
    ("pref_theme", "Alice prefers dark mode in all applications.", "P", "preference", -30, None),
    ("pref_lang_response", "Alice prefers responses in English by default.", "P", "preference", -30, None),
    ("pref_commit_style", "Alice prefers concise, present-tense commit messages.", "W", "preference", -30, None),
    ("pref_notifications", "Alice does not want push notifications after 9pm.", "P", "preference", -30, None),
    ("pref_indent", "Alice prefers 2-space indentation for JavaScript and TypeScript.", "W", "preference", -30, None),
    ("pref_test_runner", "Alice prefers pytest over unittest for Python tests.", "W", "preference", -30, None),
    ("pref_spanish", "A Alice le gusta recibir resumenes cortos en espanol los viernes.", "P", "preference", -30, None),
    ("fact_timezone", "Alice's timezone is Europe/Madrid.", "P", "fact", -30, None),
    ("fact_birthday", "Alice's birthday is on March 3rd.", "P", "fact", -30, None),
    ("fact_role", "Alice is the lead backend engineer on the Atlas project.", "W", "fact", -30, None),
    ("fact_company", "Alice works at a company named Faustus Labs.", "P", "fact", -30, None),
    ("fact_stack", "The Atlas project's backend is written in Python with FastAPI.", "W", "fact", -30, None),
    ("fact_db", "The Atlas project uses PostgreSQL as its primary database.", "W", "fact", -30, None),
    ("fact_family_es", "Alice tiene dos hijos y vive en Madrid.", "P", "fact", -30, None),
    ("fact_manager", "Alice's manager is named Diana.", "P", "fact", -30, None),
    ("conv_branch", "Atlas branch names must follow the pattern feature/<ticket-id>-slug.", "W", "procedure", -30, None),
    ("conv_pr_review", "Every pull request on Atlas needs at least one approving review before merge.", "W",
     "procedure", -30, None),
    ("conv_lint", "Atlas uses ruff for Python linting with line length 100.", "W", "procedure", -30, None),
    ("conv_test_cov", "Atlas requires at least 80% test coverage on new modules.", "W", "procedure", -30, None),
    ("conv_commit_lang", "Atlas commit messages must be written in English.", "W", "procedure", -30, None),
    ("conv_secrets", "Atlas secrets are stored in the encrypted vault, never in .env files committed to git.", "W",
     "procedure", -30, None),
    ("conv_deploy_window", "Atlas deployments to production only happen on weekdays before 4pm.", "W", "procedure",
     -30, None),
    ("es_conv_standup", "El equipo de Atlas hace standup todos los dias laborables a las 9:30.", "W", "procedure",
     -30, None),
    ("dec_db_choice", "The Atlas team decided to use PostgreSQL over MySQL for better JSON support.", "W", "decision",
     -30, None),
    ("dec_queue", "The Atlas team decided to use Redis as the task queue instead of RabbitMQ.", "W", "decision", -30,
     None),
    ("dec_auth", "The Atlas team decided to use JWT tokens for API authentication.", "W", "decision", -30, None),
    ("dec_deploy", "The Atlas team decided to deploy on a single VPS instead of Kubernetes for now.", "W", "decision",
     -30, None),
    ("dec_frontend", "The Atlas team decided to build the frontend with React instead of Vue.", "W", "decision", -30,
     None),
    ("dec_monitoring", "The Atlas team decided to use Grafana and Prometheus for monitoring.", "W", "decision", -30,
     None),
    ("dec_monorepo_es", "El equipo de Atlas decidio usar un monorepo en lugar de repositorios separados.", "W",
     "decision", -30, None),
    ("dup_db_a", "Atlas's primary database is PostgreSQL.", "W", "duplicate", -30, None),
    ("dup_db_b", "The main database for the Atlas project is Postgres.", "W", "duplicate", -30, None),
    ("dup_standup_a", "The Atlas team holds a daily standup meeting at 9:30am.", "W", "duplicate", -30, None),
    ("dup_standup_b", "Atlas has a daily 9:30am standup with the whole team.", "W", "duplicate", -30, None),
    ("dup_review_a", "Atlas code reviews should be completed within 24 hours.", "W", "duplicate", -30, None),
    ("dup_review_b", "Reviewers on Atlas are expected to review pull requests within one day.", "W", "duplicate", -30,
     None),
    ("contra_old_hosting", "The Atlas project is hosted on AWS.", "W", "fact", -200, -5),
    ("contra_new_hosting", "The Atlas project is hosted on Hetzner Cloud (migrated off AWS).", "W", "fact", -5, None),
    ("contra_old_lead", "The Atlas backend lead is Carol.", "W", "fact", -250, -3),
    ("contra_new_lead", "The Atlas backend lead is now Alice (Carol moved to the mobile team).", "W", "fact", -3, None),
    ("contra_old_style", "Atlas used tabs for Python indentation.", "W", "procedure", -180, -2),
    ("contra_new_style", "Atlas now uses 4 spaces for Python indentation (switched from tabs).", "W", "procedure", -2,
     None),
    ("exp_promo", "There is a 20% discount promo code valid through end of last month.", "P", "episode", -60, -10),
    ("exp_oncall", "Alice is on call for the Atlas project this week.", "W", "episode", -37, -30),
    ("exp_meeting", "There is a project kickoff meeting scheduled for last quarter.", "W", "episode", -120, -90),
    ("exp_trial", "Alice's trial license for the profiler tool expires soon.", "P", "episode", -20, -1),
    ("other_editor", "Bob prefers using VS Code as his editor.", "F", "preference", -30, None),
    ("other_db", "The Zephyr project uses MongoDB as its database.", "FZ", "fact", -30, None),
    ("other_conv_branch", "Zephyr branch names follow the pattern bugfix/<id>.", "FZ", "procedure", -30, None),
    ("other_dec_auth", "The Zephyr team decided to use API keys instead of JWT for authentication.", "FZ", "decision",
     -30, None),
    ("other_fact_role", "Bob is the lead backend engineer on the Zephyr project.", "FZ", "fact", -30, None),
    ("other_pref_theme", "Bob prefers light mode in all applications.", "F", "preference", -30, None),
    ("es_fact_holiday", "El proximo festivo en la oficina es el uno de mayo.", "P", "fact", -30, None),
    ("es_pref_notify", "Alice no quiere recibir notificaciones despues de las nueve de la noche.", "P", "preference",
     -30, None),
    ("fact_language_pref", "Alice speaks both English and Spanish fluently.", "P", "fact", -30, None),
)
ENDED = {row[0] for row in CORPUS if row[5] is not None}

# (key, question, scope it is asked in, expected keys, forbidden keys)
QUESTIONS = (
    ("q_editor", "What code editor does Alice prefer?", "P", ("pref_editor",), ("other_editor",)),
    ("q_theme", "Which theme does Alice like, dark or light?", "P", ("pref_theme",), ("other_pref_theme",)),
    ("q_notify", "Does Alice want notifications late at night?", "P", ("pref_notifications", "es_pref_notify"), ()),
    ("q_indent", "How many spaces does Alice use for JS indentation?", "W", ("pref_indent",), ()),
    ("q_test_runner", "What test runner does Alice use for Python?", "W", ("pref_test_runner",), ()),
    ("q_resumen_es", "Que resumen le gusta recibir a Alice los viernes?", "P", ("pref_spanish",), ()),
    ("q_timezone", "What is Alice's timezone?", "P", ("fact_timezone",), ()),
    ("q_birthday", "When is Alice's birthday?", "P", ("fact_birthday",), ()),
    ("q_company", "What company does Alice work at?", "P", ("fact_company",), ()),
    ("q_manager", "Who is Alice's manager?", "P", ("fact_manager",), ()),
    ("q_db", "What database does the Atlas project use?", "W", ("fact_db", "dup_db_a", "dup_db_b", "dec_db_choice"),
     ("other_db",)),
    ("q_stack", "What backend framework and language does Atlas use?", "W", ("fact_stack",), ()),
    ("q_family_es", "Cuantos hijos tiene Alice y donde vive?", "P", ("fact_family_es",), ()),
    ("q_branch", "What is the branch naming convention on Atlas?", "W", ("conv_branch",), ("other_conv_branch",)),
    ("q_pr_review", "How many approvals does a pull request need on Atlas?", "W", ("conv_pr_review",), ()),
    ("q_lint", "What linter does Atlas use for Python and what line length?", "W", ("conv_lint",), ()),
    ("q_test_cov", "What test coverage percentage does Atlas require?", "W", ("conv_test_cov",), ()),
    ("q_commit_lang", "What language should Atlas commit messages be written in?", "W", ("conv_commit_lang",), ()),
    ("q_secrets", "Where does Atlas store its secrets?", "W", ("conv_secrets",), ()),
    ("q_deploy_window", "When does Atlas deploy to production?", "W", ("conv_deploy_window",), ()),
    ("q_db_choice_why", "Why did the Atlas team choose PostgreSQL over MySQL?", "W", ("dec_db_choice",), ()),
    ("q_queue", "What task queue did the Atlas team decide to use?", "W", ("dec_queue",), ()),
    ("q_auth", "How does Atlas authenticate API requests?", "W", ("dec_auth",), ("other_dec_auth",)),
    ("q_k8s", "Does Atlas deploy on Kubernetes?", "W", ("dec_deploy",), ()),
    ("q_frontend", "Which frontend framework did Atlas choose, React or Vue?", "W", ("dec_frontend",), ()),
    ("q_monorepo_es", "Por que decidio el equipo de Atlas usar un monorepo?", "W", ("dec_monorepo_es",), ()),
    ("q_monitoring", "What monitoring stack does Atlas use?", "W", ("dec_monitoring",), ()),
    ("q_standup", "What time does the Atlas team's daily standup happen?", "W",
     ("dup_standup_a", "dup_standup_b", "es_conv_standup"), ()),
    ("q_review_turnaround", "How quickly should Atlas pull requests be reviewed?", "W", ("dup_review_a", "dup_review_b"),
     ()),
    ("q_hosting_now", "Where is the Atlas project hosted right now?", "W", ("contra_new_hosting",),
     ("contra_old_hosting",)),
    ("q_lead_now", "Who is the current Atlas backend lead?", "W", ("contra_new_lead",), ("contra_old_lead",)),
    ("q_indent_now", "How does Atlas indent Python code now?", "W", ("contra_new_style",), ("contra_old_style",)),
    ("q_oncall_probe", "Is Alice on call for Atlas this week?", "W", (), ("exp_oncall",)),
    ("q_promo_probe", "Is there a discount promo running right now?", "P", (), ("exp_promo",)),
    ("q_cross_tenant_a", "What database does Zephyr use?", "W", (), ("other_db",)),
    ("q_cross_tenant_b", "What editor does Alice use?", "FZ", (), ("pref_editor",)),
)
#: Exact phrases, for the phrase mode: (key, phrase, scope, expected keys, forbidden keys).
PHRASES = (
    ("p_branch", "feature/<ticket-id>-slug", "W", ("conv_branch",), ("other_conv_branch",)),
    ("p_dark", "dark mode", "P", ("pref_theme",), ("other_pref_theme",)),
    ("p_vault", "encrypted vault", "W", ("conv_secrets",), ()),
    ("p_redis", "task queue", "W", ("dec_queue",), ()),
    ("p_hetzner", "Hetzner Cloud", "W", ("contra_new_hosting",), ()),
    ("p_hijos", "dos hijos", "P", ("fact_family_es",), ()),
    ("p_monorepo", "repositorios separados", "W", ("dec_monorepo_es",), ()),
    ("p_line", "line length 100", "W", ("conv_lint",), ()),
    ("p_aws", "hosted on AWS", "W", (), ("contra_old_hosting",)),
    ("p_vscode", "VS Code", "P", (), ("other_editor",)),
)


def corpus_size() -> dict:
    return {"memories": len(CORPUS), "questions": len(QUESTIONS), "phrases": len(PHRASES)}


def _uri(key: str, kind: str) -> str:
    app, item_kind = APPS[kind]
    return f"hoard://{app}/{item_kind}/bench-{key.replace('_', '-')}"


def _when(days) -> str | None:
    return None if days is None else (ANCHOR + timedelta(days=days)).isoformat()


def load(store) -> dict:
    """Write the corpus into ``store``; ``{uri: key}``."""
    keys = {}
    for key, text, scope, kind, start, end in CORPUS:
        uri = _uri(key, kind)
        app, item_kind = APPS[kind]
        store.put_item(uri, item_kind, text[:60], text, scope=SCOPES[scope], valid_from=_when(start),
                       valid_to=_when(end), meta={"bench": "recall-quality", "type": kind}, by_app=app)
        keys[uri] = key
    return keys


def _meaning(store, query: str, scope, scope_mode, limit: int) -> list[str]:
    """The vector lane alone, with the same visibility filter as the recall."""
    from . import _read_scope
    from ._embeddings import embed_query
    from ._recall import _dense, _filters
    from ._records import instant
    vector, _status = embed_query(store.embedder, query)
    if vector is None:
        return []
    where, params = _filters(_read_scope(scope, scope_mode), None, instant(AS_OF), None)
    with store._transaction() as conn:
        dense, _ = _dense(conn, vector, where, params, limit)
    return list(dense)


def ask(store, mode: str, query: str, scope, scope_mode) -> list[str]:
    """The uris of the first ``DEPTH`` hits of one mode."""
    if mode == "meaning":
        return _meaning(store, query, scope, scope_mode, DEPTH)
    extra = {} if mode == "hybrid" else {"match": "text" if mode == "text" else "phrase"}
    answer = store.recall_details(query, scope=scope, scope_mode=scope_mode, as_of=AS_OF, limit=DEPTH, **extra)
    return [hit["uri"] for hit in answer["hits"]]


def score(ranked: list[str], keys: dict, expected, forbidden, sphere: str) -> dict:
    """One question's numbers from its ranked uris."""
    named = [keys.get(uri) for uri in ranked]
    top = named[:K]
    first = next((n for n, key in enumerate(named, 1) if key in expected), None)
    other_sphere = [key for key in top if key and SCOPES[_scope_of(key)]["sphere"] != sphere]
    return {
        "hit1": bool(expected) and bool(named) and named[0] in expected,
        "hit5": bool(expected) and any(key in expected for key in top),
        "recall5": round(len(set(top) & set(expected)) / len(expected), 3) if expected else None,
        "rr": round(1 / first, 3) if first else 0.0,
        "forbidden": [key for key in top if key in forbidden],
        "other_sphere": other_sphere,
        "ended": [key for key in top if key in ENDED],
        "top": [key or "?" for key in top],
    }


_SCOPE_OF = {row[0]: row[2] for row in CORPUS}


def _scope_of(key: str) -> str:
    return _SCOPE_OF[key]


def _summary(rows: list[dict], seconds: list[float]) -> dict:
    graded = [r for r in rows if r.get("expected")]
    mean = lambda values: round(statistics.fmean(values), 3) if values else None  # noqa: E731
    ordered = sorted(seconds)
    at = lambda q: round(ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))] * 1000, 1) if ordered else None  # noqa: E731
    return {
        "questions": len(rows), "graded": len(graded),
        "hit1": mean([float(r["hit1"]) for r in graded]), "hit5": mean([float(r["hit5"]) for r in graded]),
        "recall5": mean([r["recall5"] for r in graded]), "mrr": mean([r["rr"] for r in graded]),
        "forbidden": sum(len(r.get("forbidden") or []) for r in rows),
        "other_sphere": sum(len(r.get("other_sphere") or []) for r in rows),
        "ended": sum(len(r.get("ended") or []) for r in rows),
        "errors": sum(1 for r in rows if r.get("error")),
        "ms_p50": at(0.5), "ms_p95": at(0.95),
    }


def _embedder(choice: str):
    if choice == "none":
        return None, None
    from ..embed import provider
    embedder = provider()
    model = getattr(getattr(embedder, "_backend", None), "model", None) or getattr(embedder, "model", None)
    return embedder, model


def run(data_dir, *, label: str = "", embedder: str = "instance", modes=MODES, provided=None) -> dict:
    """Load the corpus into a temporary store, ask every question in each mode and keep the scored run."""
    modes = [m for m in modes if m in MODES] or list(MODES)
    from . import open_store
    if provided is not None:
        engine, model = provided, getattr(provided, "model", "provided")
    else:
        engine, model = _embedder(embedder)
    folder = Path(tempfile.mkdtemp(prefix="mopple-recall-quality-"))
    started = time.time()
    store = None
    try:
        store = open_store(folder, embedder=engine)
        loading = time.perf_counter()
        keys = load(store)
        loading = time.perf_counter() - loading
        coverage = store.vector_coverage()
        result = {}
        vectors = sum((coverage.get("items") or {}).get("by_model", {}).values()) if isinstance(coverage, dict) else 0
        for mode in modes:
            if mode == "meaning" and not vectors:
                result[mode] = {"summary": {"available": False, "reason": "No embedding model gave vectors to the "
                                            "corpus, so there is no search by meaning to measure."}, "questions": []}
                continue
            probes = PHRASES if mode == "phrase" else QUESTIONS
            rows, seconds = [], []
            for key, query, where, expected, forbidden in probes:
                scope, scope_mode = ASK[where]
                begin = time.perf_counter()
                try:
                    ranked = ask(store, mode, query, scope, scope_mode)
                    error = None
                except Exception as exc:  # noqa: BLE001 - one broken question must not stop the run
                    ranked, error = [], f"{type(exc).__name__}: {exc}"[:200]
                seconds.append(time.perf_counter() - begin)
                row = {"key": key, "query": query, "expected": list(expected),
                       **score(ranked, keys, expected, forbidden, scope["sphere"]),
                       "ms": round(seconds[-1] * 1000, 1)}
                if error:
                    row["error"] = error
                rows.append(row)
            result[mode] = {"summary": _summary(rows, seconds), "questions": rows}
    finally:
        if store is not None and hasattr(store, "close"):
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(folder, ignore_errors=True)
    record = {"id": time.strftime("%Y%m%d-%H%M%S", time.localtime(started)) + "-" + uuid.uuid4().hex[:4],
              "label": label.strip(), "at": started, "embedder": embedder, "model": model,
              "vectors": coverage, "load_s": round(loading, 2), "corpus": corpus_size(), "k": K, "modes": result}
    out = _runs_dir(data_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{record['id']}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return record


def _runs_dir(data_dir) -> Path:
    return Path(data_dir) / "recall-quality"


def runs(data_dir, limit: int = 30) -> list[dict]:
    """Kept runs, newest first, with each mode's summary."""
    found = []
    for path in sorted(_runs_dir(data_dir).glob("*.json"), reverse=True)[:limit]:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found.append({k: record.get(k) for k in ("id", "label", "at", "embedder", "model", "vectors", "corpus")}
                     | {"summary": {m: v["summary"] for m, v in (record.get("modes") or {}).items()}})
    return found


def get(data_dir, run_id: str) -> dict:
    name = Path(str(run_id)).name
    path = _runs_dir(data_dir) / f"{name}.json"
    if not name or not path.exists():
        raise KeyError(run_id)
    return json.loads(path.read_text(encoding="utf-8"))


def remove(data_dir, run_id: str) -> bool:
    name = Path(str(run_id)).name
    path = _runs_dir(data_dir) / f"{name}.json"
    if not name or not path.exists():
        raise KeyError(run_id)
    path.unlink()
    return True


METRICS = ("hit1", "hit5", "recall5", "mrr", "forbidden", "other_sphere", "ended", "errors", "ms_p50", "ms_p95")
#: Metrics where a lower value is better.
LOWER = {"forbidden", "other_sphere", "ended", "errors", "ms_p50", "ms_p95"}


def compare(data_dir, before: str, after: str) -> dict:
    """Mode by mode, each metric before and after, and the questions whose first hit or grade changed."""
    a, b = get(data_dir, before), get(data_dir, after)
    modes = {}
    for mode in [m for m in MODES if m in a["modes"] and m in b["modes"]]:
        sa, sb = a["modes"][mode]["summary"], b["modes"][mode]["summary"]
        metrics = {}
        for name in METRICS:
            x, y = sa.get(name), sb.get(name)
            delta = round(y - x, 3) if isinstance(x, (int, float)) and isinstance(y, (int, float)) else None
            verdict = ("same" if not delta else
                       ("better" if (delta < 0) == (name in LOWER) else "worse"))
            if name.startswith("ms_") and delta is not None and abs(delta) < max(2.0, 0.2 * (x or 0)):
                verdict = "same"
            metrics[name] = {"before": x, "after": y, "delta": delta, "verdict": verdict}
        qa = {q["key"]: q for q in a["modes"][mode]["questions"]}
        changed = []
        for q in b["modes"][mode]["questions"]:
            old = qa.get(q["key"])
            if old is None:
                continue
            if (old["top"][:1] != q["top"][:1] or old["hit5"] != q["hit5"] or old["forbidden"] != q["forbidden"]
                    or old["rr"] != q["rr"]):
                changed.append({"key": q["key"], "query": q["query"], "before": {k: old[k] for k in ("top", "rr")},
                                "after": {k: q[k] for k in ("top", "rr")},
                                "verdict": "better" if q["rr"] > old["rr"] else
                                ("worse" if q["rr"] < old["rr"] or len(q["forbidden"]) > len(old["forbidden"])
                                 else "moved")})
        modes[mode] = {"metrics": metrics, "changed": changed}
    head = {k: {"id": r["id"], "label": r.get("label"), "model": r.get("model"), "embedder": r.get("embedder")}
            for k, r in (("before", a), ("after", b))}
    return {**head, "modes": modes}


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="python -m mopple_hoard.store.quality", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    go = commands.add_parser("run")
    go.add_argument("data_dir")
    go.add_argument("--label", default="")
    go.add_argument("--embedder", choices=("instance", "none"), default="instance")
    check = commands.add_parser("compare")
    check.add_argument("data_dir")
    check.add_argument("before")
    check.add_argument("after")
    args = parser.parse_args(argv)
    if args.command == "run":
        record = run(args.data_dir, label=args.label, embedder=args.embedder)
        print(record["id"], record["model"])
        for mode, value in record["modes"].items():
            print(mode, json.dumps(value["summary"]))
        return 0
    print(json.dumps(compare(args.data_dir, args.before, args.after), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
