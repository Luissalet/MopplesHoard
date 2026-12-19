"""Reconcile complete People and Dorian snapshots without taking ownership of unrelated records."""

from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import json

from . import IdempotencyConflict, Store
from ._records import dump, instant, row_scope, scope_values


class _Session(Store):
    """Run the regular Store writes on one transaction, without embedding under the write lock."""

    def __init__(self, conn):
        self.conn = conn
        self.embedder = None

    @contextmanager
    def _transaction(self, *, write=False):
        yield self.conn


_TABLE = {"put_item": "items", "link": "edges", "put_fact": "facts"}


@contextmanager
def frozen_writer(store, apps, differences):
    """Keep the transition to scheduled refresh exclusive with frozen imports."""
    if not isinstance(store, Store):
        yield store
        return
    with store._transaction(write=True) as db:
        for app in apps:
            if db.execute("SELECT 1 FROM personal_refresh WHERE app=?", (app,)).fetchone():
                differences[f"{app}.snapshot"] = {"error": "already_synchronized"}
        yield _Session(db)


def _previous(db, app, scope):
    row = db.execute("SELECT receipts FROM personal_refresh WHERE app=?", (app,)).fetchone()
    if row:
        return json.loads(row[0])

    # Adopt only receipts from the original frozen import. A shared URI prefix alone
    # never authorizes an update. Do not retain a second copy of the receipt payload.
    previous, hidden = {}, {}
    for key, op, raw in db.execute("""
        SELECT key,operation,result FROM outbox_seen WHERE by_app=? AND key GLOB 'personal-v1:*'
    """, (app,)):
        result = json.loads(raw)
        if not result or result["by_app"] != app or scope_values(result["scope"]) != scope:
            raise ValueError("Invalid personal migration receipt")
        if op == "silence":
            hidden[result["uri"]] = result["silenced_at"]
        else:
            previous[key] = dict(op=op, uri=result["uri"], stamp=result["recorded_from"])
    for receipt in previous.values():
        receipt["hidden"] = hidden.get(receipt["uri"])
    return previous


def _current(db, app, scope, receipt):
    table = _TABLE[receipt["op"]]
    row = db.execute(f"SELECT * FROM {table} WHERE uri=?", (receipt["uri"],)).fetchone()
    if row is None:
        return None
    if (row["by_app"] != app or row_scope(row) != scope or row["recorded_from"] != receipt["stamp"]
            or (table == "facts" and row["recorded_to"] is not None)):
        raise ValueError("Imported row was changed by another writer")
    return row


def _check_new(db, op, args, scope):
    if op == "put_item":
        found = db.execute("SELECT 1 FROM items WHERE uri=?", (args["uri"],))
    elif op == "link":
        found = db.execute("""SELECT 1 FROM edges WHERE from_uri=? AND to_uri=? AND rel=?
            AND sphere=? AND project=? AND world=?""", (args["from_uri"], args["to_uri"], args["rel"], *scope))
    else:
        found = db.execute("""SELECT 1 FROM facts WHERE entity_uri=? AND attribute=? AND recorded_to IS NULL
            AND state!='superseded' AND sphere=? AND project=? AND world=?""",
                           (args["entity_uri"], args["attribute"], *scope))
    if found.fetchone():
        raise ValueError("Personal import would replace an unmanaged row")


def _apply(session, app, entries, counts):
    db = session.conn
    scope = scope_values(entries[0][2]["scope"])
    previous = _previous(db, app, scope)
    archived = {a["uri"] for _, op, a in entries if op == "silence"}
    wanted = {a["idempotency_key"]: (op, a) for _, op, a in entries if op != "silence"}
    active = {}
    for key, receipt in previous.items():
        row = _current(db, app, scope, receipt)
        if row is None:
            if key in wanted:
                raise ValueError("Imported row was deleted by another writer")
            active[key] = receipt
            continue
        if key not in wanted:
            if receipt["op"] == "put_fact":
                db.execute("UPDATE facts SET recorded_to=? WHERE uri=?", (instant(), row["uri"]))
            elif receipt["op"] == "link":
                if row["valid_to"] is None:
                    db.execute("UPDATE edges SET valid_to=? WHERE uri=?", (instant(), row["uri"]))
                    counts["retired"] += 1
                active[key] = dict(receipt, retired=True)
                continue
            else:
                # Only reverse silences we applied, identified by their exact timestamp.
                if row["silenced_at"] is None:
                    hidden = session.silence(row["uri"], scope=entries[0][2]["scope"], by_app=app)
                    receipt["hidden"] = hidden["silenced_at"]
                    counts["retired"] += 1
                active[key] = dict(receipt, retired=True)
                continue
            counts["retired"] += 1
        else:
            active[key] = receipt

    for key, (op, args) in wanted.items():
        args = dict(args)
        del args["idempotency_key"]
        digest = sha256(dump(args).encode()).hexdigest()
        receipt = active.get(key)
        if receipt and receipt["op"] != op:
            raise ValueError("Incompatible personal import operation")
        if receipt and "digest" not in receipt and not receipt.get("retired"):
            # A frozen receipt is still present in this transaction. Let Store compare
            # its original arguments and reuse matching rows without changing history.
            try:
                getattr(session, op)(**args, idempotency_key=key)
            except IdempotencyConflict:
                pass
            else:
                receipt["digest"] = digest
        if not receipt or receipt.get("digest") != digest or receipt.get("retired"):
            if receipt and op == "put_fact":
                db.execute("UPDATE facts SET recorded_to=? WHERE uri=?", (instant(), receipt["uri"]))
            if not receipt or op == "put_fact":
                _check_new(db, op, args, scope)
            result = getattr(session, op)(**args)
            receipt = active[key] = dict(op=op, digest=digest, uri=result["uri"],
                                        stamp=result["recorded_from"], hidden=(receipt or {}).get("hidden"))
            counts["written"] += 1
        else:
            counts["unchanged"] += 1
        if op == "put_item":
            row = _current(db, app, scope, receipt)
            visibility = dict(uri=row["uri"], scope=args["scope"], by_app=app)
            if row["uri"] in archived:
                if row["silenced_at"] is None:
                    receipt["hidden"] = session.silence(**visibility)["silenced_at"]
            elif receipt.get("hidden") and row["silenced_at"] == receipt["hidden"]:
                session.restore(**visibility)
                receipt["hidden"] = None
    db.execute("INSERT OR REPLACE INTO personal_refresh(app, receipts) VALUES (?, ?)", (app, dump(active)))


def reconcile(store, entries):
    counts = Counter()
    with store._transaction(write=True) as db:
        session = _Session(db)
        for app in sorted({args["by_app"] for _, _, args in entries}):
            _apply(session, app, [e for e in entries if e[2]["by_app"] == app], counts)
    return dict(counts)
