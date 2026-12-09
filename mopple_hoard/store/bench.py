"""Time recall on a copy of a store and check that two versions answer the same, printing only ids and times.

    python -m mopple_hoard.store.bench record DATA_DIR OUT.json --queries QUERIES.txt [--vectors VECTORS.json]
    python -m mopple_hoard.store.bench compare BEFORE.json AFTER.json

``record`` runs every query (one per line) with no filter, with ``--app``/``--kinds`` and in each ``--scope`` given,
for both granularities and limits 10, 50 and 100, at one fixed valid time, and writes for each case the hit uris in
order, a digest of the whole answer and the seconds it took. ``--vectors`` holds ``{query: {model, dim, vector}}``
computed beforehand, so the time is the store's own and not the embedding model's; without it the instance's model
embeds each query. ``--paged`` also runs every ``match`` and ``order`` of the paged recall, at offset 0 and at
offset ``limit`` (the second page), and records its ``total``. Opening a store migrates it: point ``DATA_DIR`` at a
copy. ``compare`` says how many cases differ in their hits or order and in their whole answer, and the percentiles of
both runs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

from . import open_store
from ._paged import MATCHES, ORDERS

LIMITS = (10, 50, 100)
GRANULARITIES = ("document", "passage")


class _Vectors:
    def __init__(self, vectors):
        self.vectors = vectors

    def embed_query(self, text):
        vector = self.vectors[text]
        return {"ok": True, "model": vector["model"], "dim": vector["dim"], "vector": vector["vector"]}

    def embed_texts(self, texts, *, kind):
        return {"ok": False, "kind": "not_available"}


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def _percentiles(seconds) -> dict:
    ordered = sorted(seconds)
    at = lambda q: round(ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))], 3)  # noqa: E731
    return {"n": len(ordered), "p50": at(0.5), "p95": at(0.95), "max": round(ordered[-1], 3)}


def record(args) -> dict:
    queries = [line.strip() for line in Path(args.queries).read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.vectors:
        embedder = _Vectors(json.loads(Path(args.vectors).read_text(encoding="utf-8")))
    else:
        from ..embed import provider
        embedder = provider()
    store = open_store(args.data_dir, embedder=embedder)
    filters = {"all": {}}
    if args.app or args.kinds:
        filters["filtered"] = {"source_app": args.app, "kinds": args.kinds.split(",") if args.kinds else None}
    for number, scope in enumerate(args.scope or ()):
        filters[f"scope{number}"] = {"scope": json.loads(scope)}
    store.recall_details(queries[0], limit=5, as_of=args.as_of)        # builds the matrix of the search by meaning
    cases, seconds = {}, {}
    for granularity in GRANULARITIES:
        for limit in LIMITS:
            for name, kw in filters.items():
                for query in queries:
                    start = time.perf_counter()
                    answer = store.recall_details(query, limit=limit, as_of=args.as_of, granularity=granularity, **kw)
                    took = time.perf_counter() - start
                    seconds.setdefault(f"{granularity}|{limit}", []).append(took)
                    cases[f"{granularity}|{limit}|{name}|{query}"] = {
                        "hits": [[hit["uri"], hit.get("chunk_uri"), hit["locator"]] for hit in answer["hits"]],
                        "answer": _digest(answer), "seconds": round(took, 4)}
    for granularity in GRANULARITIES if args.paged else ():
        for limit in LIMITS:
            for match in MATCHES:
                for order in ORDERS:
                    for offset in (0, limit):
                        for name, kw in filters.items():
                            for query in queries:
                                start = time.perf_counter()
                                answer = store.recall_details(query, limit=limit, as_of=args.as_of,
                                                              granularity=granularity, match=match, order=order,
                                                              offset=offset, **kw)
                                took = time.perf_counter() - start
                                seconds.setdefault(f"{granularity}|{limit}|{match}|{order}", []).append(took)
                                hits = [[hit["uri"], hit.get("chunk_uri"), hit["locator"]] for hit in answer["hits"]]
                                cases[f"{granularity}|{limit}|{match}|{order}|{offset}|{name}|{query}"] = {
                                    "hits": hits, "total": answer["total"], "answer": _digest(answer),
                                    "seconds": round(took, 4)}
    timing = {key: _percentiles(values) for key, values in seconds.items()}
    Path(args.out).write_text(json.dumps({"timing": timing, "cases": cases}, indent=1), encoding="utf-8")
    return timing


def compare(args) -> int:
    before, after = (json.loads(Path(path).read_text(encoding="utf-8")) for path in (args.before, args.after))
    if before["cases"].keys() != after["cases"].keys():
        print("the runs have different cases")
        return 2
    order = [key for key in before["cases"] if before["cases"][key]["hits"] != after["cases"][key]["hits"]]
    answer = [key for key in before["cases"] if before["cases"][key]["answer"] != after["cases"][key]["answer"]]
    print(f"cases {len(before['cases'])}, hits or order differ in {len(order)}, whole answer differs in {len(answer)}")
    for key in order[:20]:
        print("  differs:", key)
    for key in before["timing"]:
        print(key, "before", before["timing"][key], "after", after["timing"][key])
    return 1 if order or answer else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mopple_hoard.store.bench", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("record")
    run.add_argument("data_dir")
    run.add_argument("out")
    run.add_argument("--queries", required=True)
    run.add_argument("--vectors")
    run.add_argument("--app")
    run.add_argument("--kinds", help="comma separated")
    run.add_argument("--scope", action="append", help='JSON, e.g. {"world": "w1"}; may repeat')
    run.add_argument("--as-of", default="2026-12-01T00:00:00+00:00")
    run.add_argument("--paged", action="store_true",
                     help="also time every match and order, on the first page and on the next one")
    check = commands.add_parser("compare")
    check.add_argument("before")
    check.add_argument("after")
    args = parser.parse_args(argv)
    if args.command == "record":
        for key, value in record(args).items():
            print(key, value)
        return 0
    return compare(args)


if __name__ == "__main__":
    sys.exit(main())