"""Time recall on a copy of a store and check that two versions answer the same, printing only ids and times.

    python -m mopple_hoard.store.bench record DATA_DIR OUT.json --queries QUERIES.txt [--vectors VECTORS.json]
    python -m mopple_hoard.store.bench compare BEFORE.json AFTER.json
    python -m mopple_hoard.store.bench recent DATA_DIR [--repeat 5]

``recent`` times the feed without a query (``Store.recent``) on the cases of ``RECENT_CASES`` and the short cards of
100 URIs (``Store.get_many``). ``record --dates`` asks the classic recall for the dates of each hit, to compare its
time with a run without them.

``record`` runs every query (one per line) with no filter, with ``--app``/``--kinds`` and in each ``--scope`` given,
for both granularities and limits 10, 50 and 100, at one fixed valid time, and writes for each case the hit uris in
order, a digest of the whole answer and the seconds it took. ``--vectors`` holds ``{query: {model, dim, vector}}``
computed beforehand, so the time is the store's own and not the embedding model's; without it the instance's model
embeds each query. ``--paged`` also runs every ``match`` and ``order`` of the paged recall, at offset 0 and at
offset ``limit`` (the second page), and records its ``total``. ``--options`` builds the substring index (timed) and
times each search option of ``OPTION_CASES`` at limits 100 and 500; ``--skip-classic`` leaves out the classic recall.
``open`` is the time to open the store (its migrations and ensured schema included). Opening a store migrates it: point ``DATA_DIR`` at a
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
#: The search options ``--options`` times, each at both orders unless it names one, with no filter but ``--kinds``.
OPTION_CASES = (
    ("phrase", {"match": "phrase"}),
    ("all+prefix", {"match": "all", "prefix": True}),
    ("text+prefix", {"match": "text", "prefix": True}),
    ("substring", {"match": "substring"}),
    ("all+with_title", {"match": "all", "with_title": True}),
    ("text+meta", {"match": "text", "meta": {"type": "a"}}),
    ("text+locator_prefix_not", {"match": "text", "locator_prefix_not": ["p1", "p2"]}),
    ("text+recent+recorded_from", {"match": "text", "order": "recent", "order_by": "recorded_from"}),
    ("text+recent+meta.last_seen", {"match": "text", "order": "recent", "order_by": "meta.last_seen"}),
)
OPTION_LIMITS = (100, 500)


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
    opened = time.perf_counter()
    store = open_store(args.data_dir, embedder=embedder)
    opened = time.perf_counter() - opened
    filters = {"all": {}}
    if args.app or args.kinds:
        filters["filtered"] = {"source_app": args.app, "kinds": args.kinds.split(",") if args.kinds else None}
    for number, scope in enumerate(args.scope or ()):
        filters[f"scope{number}"] = {"scope": json.loads(scope)}
    store.recall_details(queries[0], limit=5, as_of=args.as_of)        # builds the matrix of the search by meaning
    cases, seconds = {}, {"open": [opened]}
    for granularity in () if args.skip_classic else GRANULARITIES:
        for limit in LIMITS:
            for name, kw in filters.items():
                for query in queries:
                    start = time.perf_counter()
                    answer = store.recall_details(query, limit=limit, as_of=args.as_of, granularity=granularity,
                                                  **({"dates": True} if args.dates else {}), **kw)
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
    if args.options:
        start = time.perf_counter()
        built = store.build_substring_index()
        seconds["substring index build"] = [time.perf_counter() - start]
        cases["substring index build"] = {"hits": [], "answer": _digest(built.get("state")), "seconds": 0}
    for granularity in GRANULARITIES if args.options else ():
        for name, options in OPTION_CASES:
            for order in ((options["order"],) if "order" in options else ORDERS):
                for limit in OPTION_LIMITS:
                    kw = {**options, "order": order}
                    for query in queries:
                        begin = time.perf_counter()
                        try:
                            answer = store.recall_details(query, limit=limit, as_of=args.as_of, offset=0,
                                                          granularity=granularity, kinds=args.kinds.split(",")
                                                          if args.kinds else None, **kw)
                        except ValueError:
                            answer = {"hits": [], "total": None}
                        took = time.perf_counter() - begin
                        seconds.setdefault(f"{granularity}|{limit}|{name}|{order}", []).append(took)
                        hits = [[hit["uri"], hit.get("chunk_uri"), hit["locator"]] for hit in answer["hits"]]
                        cases[f"{granularity}|{limit}|{name}|{order}|{query}"] = {
                            "hits": hits, "total": answer["total"], "answer": _digest(answer),
                            "seconds": round(took, 4)}
    timing = {key: _percentiles(values) for key, values in seconds.items()}
    Path(args.out).write_text(json.dumps({"timing": timing, "cases": cases}, indent=1), encoding="utf-8")
    return timing


#: The feed cases ``recent`` times: (name, arguments of ``Store.recent``).
RECENT_CASES = (
    ("page 50, all time", {}),
    ("page 50, all time, no counts", {"counts": False}),
    ("page 50, 1h", {"since": "1h"}),
    ("page 50, 1d", {"since": "1d"}),
    ("page 50, 7d, by app", {"since": "7d", "group_by": "app"}),
    ("page 50, 7d, by kind", {"since": "7d", "group_by": "kind"}),
    ("page 50 at offset 1000, 7d", {"since": "7d", "offset": 1000}),
    ("page 500, 7d", {"since": "7d", "limit": 500}),
    ("page 50, 7d, no counts", {"since": "7d", "counts": False}),
    ("page 50, 7d, kinds=document", {"since": "7d", "kinds": ["document"]}),
    ("page 50, 7d, operational too", {"since": "7d", "include_operational": True}),
)


def recent(args) -> dict:
    """Time ``Store.recent`` (the feed without a query) on each of ``RECENT_CASES``; prints totals and times."""
    store = open_store(args.data_dir)
    timing = {}
    for name, kw in RECENT_CASES:
        seconds = []
        for _ in range(args.repeat):
            start = time.perf_counter()
            answer = store.recent(**kw)
            seconds.append(time.perf_counter() - start)
        timing[f"{name} (total {answer['total']}, {len(answer['items'])} items)"] = _percentiles(seconds)
    for name, kw in (("cards of 100 uris", {}),):
        uris = [item["uri"] for item in store.recent(limit=100, counts=False)["items"]]
        seconds = []
        for _ in range(args.repeat):
            start = time.perf_counter()
            store.get_many(uris, **kw)
            seconds.append(time.perf_counter() - start)
        timing[name] = _percentiles(seconds)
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
    run.add_argument("--options", action="store_true",
                     help="also build the substring index and time the search options (phrase, prefix, substring, "
                          "with_title, meta, locator prefixes, order_by) at limits 100 and 500")
    run.add_argument("--skip-classic", action="store_true", help="do not time the classic recall")
    run.add_argument("--dates", action="store_true", help="ask the classic recall for the dates of each hit")
    feed = commands.add_parser("recent")
    feed.add_argument("data_dir")
    feed.add_argument("--repeat", type=int, default=5)
    check = commands.add_parser("compare")
    check.add_argument("before")
    check.add_argument("after")
    args = parser.parse_args(argv)
    if args.command == "record":
        for key, value in record(args).items():
            print(key, value)
        return 0
    if args.command == "recent":
        for key, value in recent(args).items():
            print(key, value)
        return 0
    return compare(args)


if __name__ == "__main__":
    sys.exit(main())