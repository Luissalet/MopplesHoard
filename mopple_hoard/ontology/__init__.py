"""The ontology over the declared databases of the family: business terms, where they live, how tables join, and the
SQL that was reviewed. It is compiled from the catalog, read-only against the sources, and nothing in it is trusted
until a person ratifies it.

    ontology = open_ontology(data_dir)
    ontology.compile()                         # terms and joins from what the catalog profiled
    ontology.term("pedido")                    # where it lives, what it joins to, reviewed SQL
    ontology.run("SELECT ...", question="...")  # validated against the catalog, 100 rows, time limit
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import _federation as federation
from ._federation import QueryError, alias
from ._names import column_term, fold, is_technical, reference_target, singular, table_term, term_id, words
from ._schema import SCHEMA, STATES

__all__ = ["Ontology", "open_ontology", "QueryError"]

SHARED_MIN_TABLES = 2
MATCH_SAMPLE = 2000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


class Ontology:
    def __init__(self, data_dir: Path, catalog=None, embedder=None):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "ontology.db"
        self._catalog = catalog
        self.embedder = embedder
        self._lock = threading.RLock()
        self._describing = False
        with self._tx(write=True) as conn:
            conn.executescript(SCHEMA)

    # ---- plumbing ----------------------------------------------------------------------------------------
    @contextmanager
    def _tx(self, write: bool = False):
        with self._lock, closing(sqlite3.connect(self.path, timeout=30)) as conn:
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                if write:
                    conn.commit()
            except Exception:
                conn.rollback()
                raise

    @property
    def catalog(self):
        if self._catalog is None:
            from ..catalog import open_catalog
            self._catalog = open_catalog(self.data_dir)
        return self._catalog

    def sources(self) -> list[dict]:
        """Every declared source with its tables and columns, as the catalog profiled them."""
        return [s for s in (self.catalog.get_source(row["source_id"]) for row in self.catalog.list_sources()) if s]

    # ---- compiling ---------------------------------------------------------------------------------------
    def compile(self, *, describe=None) -> dict:
        """Rebuild the proposed terms and joins from the catalog. What a person ratified or rejected is kept, and so
        are their names and descriptions. ``describe(terms) -> {id: {name_es, description, synonyms}}`` lets a model
        word the new terms; without it they keep the names the databases use."""
        sources = self.sources()
        now = _now()
        terms: dict[str, dict] = {}
        places: dict[str, set[tuple]] = {}
        by_column: dict[str, set[tuple[str, str]]] = {}
        for source in sources:
            for table in source["tables"]:
                tid = term_id("entity", table_term(table["name"]))
                terms.setdefault(tid, {"id": tid, "name": table_term(table["name"]), "kind": "entity", "family": ""})
                where = places.setdefault(tid, set())
                where.add((source["source_id"], table["name"], "", "table"))
                for column in table["columns"]:
                    role = _role(column, table)
                    where.add((source["source_id"], table["name"], column["name"], role))
                    if role in ("value", "date", "label") and not is_technical(column["name"]):
                        by_column.setdefault(column_term(column["name"]), set()).add((source["source_id"], table["name"]))
        for name, tables in by_column.items():          # a word several tables share is a term of its own
            if len(tables) < SHARED_MIN_TABLES or not name:
                continue
            tid = term_id("attribute", name)
            terms[tid] = {"id": tid, "name": name, "kind": "attribute", "family": ""}
            where = places.setdefault(tid, set())
            for source in sources:
                for table in source["tables"]:
                    for column in table["columns"]:
                        if column_term(column["name"]) == name and (source["source_id"], table["name"]) in tables:
                            where.add((source["source_id"], table["name"], column["name"], _role(column, table)))
        _families(terms, places)
        with self._tx() as conn:
            retained = {r["id"] for r in conn.execute("SELECT id FROM term_joins WHERE state = 'ratified'")}
        joins = self._find_joins(sources, retained)
        with self._tx(write=True) as conn:
            kept = {r["id"]: r for r in conn.execute("SELECT * FROM terms")}
            fresh = [t for tid, t in terms.items() if tid not in kept]
            for term in fresh:
                conn.execute("""INSERT INTO terms(id, name, kind, family, state, origin, created_at, updated_at)
                                VALUES (?, ?, ?, ?, 'proposed', 'rule', ?, ?)""",
                             (term["id"], term["name"], term["kind"], term["family"], now, now))
            for tid, term in terms.items():
                if tid in kept:
                    conn.execute("UPDATE terms SET family = ?, updated_at = ? WHERE id = ?", (term["family"], now, tid))
            gone = [tid for tid, row in kept.items() if tid not in terms and row["origin"] == "rule" and row["state"] == "proposed"]
            conn.executemany("DELETE FROM terms WHERE id = ?", [(tid,) for tid in gone])
            conn.execute("DELETE FROM term_columns WHERE term_id IN (SELECT id FROM terms WHERE origin != 'person') "
                         "OR term_id NOT IN (SELECT id FROM terms)")
            for tid, where in places.items():
                conn.executemany("INSERT OR IGNORE INTO term_columns(term_id, source_id, table_name, column_name, role) "
                                 "VALUES (?, ?, ?, ?, ?)", [(tid, *place) for place in sorted(where)])
            known = {r["id"]: r["state"] for r in conn.execute("SELECT id, state FROM term_joins")}
            conn.execute("DELETE FROM term_joins WHERE state = 'proposed'")
            conn.execute("DELETE FROM term_join_samples")
            for join in joins:
                if join["sample"] is not None:
                    sampled, non_null, distinct_keys, _, matched_keys, joined_rows = join["sample"]
                    conn.execute("INSERT INTO term_join_samples VALUES (?, ?, ?, ?, ?, ?)",
                                 (join["id"], sampled, non_null, distinct_keys, matched_keys, joined_rows))
                if known.get(join["id"], "proposed") != "proposed":
                    conn.execute("UPDATE term_joins SET matched_rows = ?, checked_at = ?, kind = ? WHERE id = ?",
                                 (join["matched_rows"], now, join["kind"], join["id"]))
                    continue
                conn.execute("""INSERT INTO term_joins(id, left_source, left_table, left_column, right_source, right_table,
                                right_column, kind, matched_rows, state, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'proposed', ?)""",
                             (join["id"], *join["left"], *join["right"], join["kind"], join["matched_rows"], now))
        described = 0
        if describe is not None and fresh:
            described = self._describe(fresh, describe)
        self.index_meaning()
        return {"sources": len(sources), "terms": len(terms), "new_terms": len(fresh), "removed_terms": len(gone),
                "joins": len(joins), "described": described}

    def _find_joins(self, sources: list[dict], retained: set[str]) -> list[dict]:
        """Joins the databases declare, plus the ones a column's name suggests. A suggested join is kept only when
        the two columns share values in the data."""
        tables = {(s["source_id"], t["name"]): t for s in sources for t in s["tables"]}
        by_name: dict[str, list[tuple[str, str]]] = {}
        for key in tables:
            by_name.setdefault(singular("_".join(words(key[1]))), []).append(key)
        found: dict[str, dict] = {}

        def add(left, right, kind):
            jid = hashlib.sha1("|".join([*left, *right]).encode()).hexdigest()[:16]
            if jid in found:
                return
            sample = self._join_sample(sources, left, right)
            matched = sample[3] if sample else 0
            if kind == "declared" or matched or jid in retained:
                found[jid] = {"id": jid, "left": left, "right": right, "kind": kind, "matched_rows": matched,
                              "sample": sample}

        for (source_id, name), table in tables.items():
            for key in table["foreign_keys"]:
                columns, target, target_columns = key.get("columns") or [], key.get("target_table") or "", key.get("target_columns") or []
                if len(columns) == 1 and len(target_columns) == 1 and (source_id, target) in tables:
                    left, right = (source_id, name, columns[0]), (source_id, target, target_columns[0])
                    add(left, right, "declared")
            for column in table["columns"]:
                wanted = reference_target(column["name"])
                for other in by_name.get(wanted, []) if wanted else []:
                    if other == (source_id, name):
                        continue
                    key_column = _key_column(tables[other])
                    if key_column is None:
                        continue
                    left, right = (source_id, name, column["name"]), (*other, key_column)
                    add(left, right, "inferred")
        return list(found.values())

    def _join_sample(self, sources: list[dict], left: tuple, right: tuple) -> tuple | None:
        """One bounded sample. Only aggregate counts leave the read-only connection."""
        try:
            sql = (f'WITH sample AS (SELECT "{left[2]}" AS v FROM {alias(left[0])}."{left[1]}" LIMIT {MATCH_SAMPLE}), '
                   f'hits AS MATERIALIZED (SELECT v, (SELECT COUNT(*) FROM {alias(right[0])}."{right[1]}" AS r '
                   f'WHERE r."{right[2]}" = l.v) AS n FROM sample AS l) '
                   'SELECT COUNT(*), COUNT(v), COUNT(DISTINCT v), COUNT(CASE WHEN n > 0 THEN 1 END), '
                   'COUNT(DISTINCT CASE WHEN n > 0 THEN v END), COALESCE(SUM(n), 0) FROM hits')
            return tuple(int(n) for n in federation.run(sources, sql, time_limit_s=4.0)["rows"][0])
        except (QueryError, IndexError, TypeError, ValueError):
            return None

    def _describe(self, fresh: list[dict], describe) -> int:
        try:
            wording = describe([{**t, "where": self._places(t["id"])[:8]} for t in fresh]) or {}
        except Exception:  # noqa: BLE001 - the model is an extra
            return 0
        done = 0
        with self._tx(write=True) as conn:
            for tid, said in wording.items():
                if not isinstance(said, dict):
                    continue
                synonyms = [str(s).strip() for s in said.get("synonyms") or [] if str(s).strip()][:8]
                changed = conn.execute("""UPDATE terms SET name_es = ?, description = ?, synonyms = ?, origin = 'model', updated_at = ?
                                          WHERE id = ? AND origin = 'rule'""",
                                       (str(said.get("name_es") or "")[:80], str(said.get("description") or "")[:400],
                                        _json(synonyms), _now(), tid)).rowcount
                done += changed
        return done

    def undescribed(self, limit: int = 400) -> list[dict]:
        """The terms that still carry only the names the databases use."""
        with self._tx() as conn:
            return [{"id": r["id"], "name": r["name"], "kind": r["kind"]} for r in conn.execute(
                "SELECT id, name, kind FROM terms WHERE origin = 'rule' AND state != 'rejected' ORDER BY name LIMIT ?", (limit,))]

    def describe_pending(self, describe) -> int:
        """Have the model word every term it has not worded yet. Returns how many it worded."""
        pending = self.undescribed()
        done = self._describe(pending, describe) if pending else 0
        if done:
            self.index_meaning()
        return done

    def describe_in_background(self, describe) -> bool:
        """Word the pending terms without making the caller wait for the model. False when it is already running."""
        with self._lock:
            if self._describing:
                return False
            self._describing = True

        def work():
            try:
                self.describe_pending(describe)
            finally:
                self._describing = False

        threading.Thread(target=work, name="ontology-describe", daemon=True).start()
        return True

    # ---- reading -----------------------------------------------------------------------------------------
    def _places(self, tid: str) -> list[dict]:
        with self._tx() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT source_id, table_name, column_name, role FROM term_columns WHERE term_id = ? "
                "ORDER BY source_id, table_name, role = 'table' DESC, column_name", (tid,))]

    def _term(self, conn, row) -> dict:
        places = [dict(r) for r in conn.execute(
            "SELECT source_id, table_name, column_name, role FROM term_columns WHERE term_id = ? "
            "ORDER BY source_id, table_name, role = 'table' DESC, column_name", (row["id"],))]
        tables = sorted({(p["source_id"], p["table_name"]) for p in places})
        return {"id": row["id"], "name": row["name"], "name_es": row["name_es"], "description": row["description"],
                "synonyms": json.loads(row["synonyms"]), "kind": row["kind"], "family": row["family"], "state": row["state"],
                "origin": row["origin"],
                "tables": [{"source": s, "table": t, "sql_name": f'{alias(s)}."{t}"',
                            "columns": [{"name": p["column_name"], "role": p["role"]} for p in places
                                        if (p["source_id"], p["table_name"]) == (s, t) and p["column_name"]]}
                           for s, t in tables]}

    def terms(self, *, state: str = "", kind: str = "", source: str = "", limit: int = 200) -> list[dict]:
        clauses, args = ["1=1"], []
        if state:
            clauses.append("state = ?"); args.append(state)
        if kind:
            clauses.append("kind = ?"); args.append(kind)
        if source:
            clauses.append("id IN (SELECT term_id FROM term_columns WHERE source_id = ?)"); args.append(source)
        with self._tx() as conn:
            rows = conn.execute(f"SELECT * FROM terms WHERE {' AND '.join(clauses)} ORDER BY kind DESC, name LIMIT ?",
                                (*args, int(limit))).fetchall()
            return [self._term(conn, r) for r in rows]

    def joins(self, *, tables: set[tuple[str, str]] | None = None, state: str = "") -> list[dict]:
        with self._tx() as conn:
            rows = conn.execute("""SELECT j.*, s.sampled, s.non_null, s.distinct_keys, s.matched_keys, s.joined_rows
                                   FROM term_joins j LEFT JOIN term_join_samples s ON s.join_id = j.id
                                   WHERE j.state != 'rejected' ORDER BY j.kind, j.left_source, j.left_table""").fetchall()
        targets = {}
        for r in rows:
            targets.setdefault((r["left_source"], r["left_table"], r["left_column"]), []).append(r)
        out = []
        for r in rows:
            left, right = (r["left_source"], r["left_table"]), (r["right_source"], r["right_table"])
            if state and r["state"] != state:
                continue
            if tables is not None and not (left in tables or right in tables):
                continue
            others = [f'{t["right_source"]}.{t["right_table"]}.{t["right_column"]}'
                      for t in targets[(*left, r["left_column"])] if t["id"] != r["id"]]
            sample = None
            if r["sampled"] is not None:
                sample = {"rows": r["sampled"], "null_rows": r["sampled"] - r["non_null"],
                          "unmatched_rows": r["non_null"] - r["matched_rows"], "distinct_keys": r["distinct_keys"],
                          "matched_keys": r["matched_keys"], "extra_rows": r["joined_rows"] - r["matched_rows"]}
            if sample and sample["extra_rows"]:
                basis = "multiplying"
            elif r["kind"] == "declared":
                basis = "declared"
            elif others:
                basis = "ambiguous"
            elif not sample or sample["matched_keys"] < 2 or sample["unmatched_rows"]:
                basis = "limited"
            else:
                basis = "sample"
            out.append({"id": r["id"], "kind": r["kind"], "state": r["state"], "matched_rows": r["matched_rows"],
                        "evidence": {"basis": basis, "sample": sample, "alternatives": others, "checked_at": r["checked_at"]},
                        "left": {"source": left[0], "table": left[1], "column": r["left_column"]},
                        "right": {"source": right[0], "table": right[1], "column": r["right_column"]},
                        "on": f'{alias(left[0])}."{left[1]}"."{r["left_column"]}" = {alias(right[0])}."{right[1]}"."{r["right_column"]}"'})
        return out

    def find(self, text: str, limit: int = 6) -> list[dict]:
        """Terms for a word or a question, in any of their names: exact names first, then shared words, then meaning."""
        wanted = [singular(w) for w in words(fold(text)) if len(w) > 2]
        with self._tx() as conn:
            rows = conn.execute("SELECT * FROM terms WHERE state != 'rejected'").fetchall()
            vectors = {r["term_id"]: r for r in conn.execute("SELECT * FROM term_vecs")}
        meaning = self._meaning(text, vectors)
        scored = []
        for row in rows:
            names = [row["name"], row["name_es"], *json.loads(row["synonyms"])]
            bag = {singular(w) for n in names for w in words(fold(n))}
            exact = any(fold(n) == fold(text).strip() for n in names if n)
            overlap = len(bag & set(wanted)) / max(1, len(bag)) if wanted else 0.0
            score = (2.0 if exact else 0.0) + overlap + 0.8 * max(0.0, meaning.get(row["id"], 0.0) - 0.3)
            score *= 1.1 if row["state"] == "ratified" else 1.0
            if exact or overlap > 0 or meaning.get(row["id"], 0.0) >= 0.5:
                scored.append((score, row["kind"] == "entity", row["id"], row))
        scored.sort(key=lambda item: (-item[0], not item[1], item[2]))
        with self._tx() as conn:
            return [{**self._term(conn, row), "score": round(score, 3)} for score, _, _, row in scored[:limit]]

    def term(self, text: str, limit: int = 4) -> dict:
        """What a term means for the data: where it lives, what those tables join to and the SQL already reviewed."""
        found = self.find(text, limit)
        tables = {(t["source"], t["table"]) for term in found for t in term["tables"]}
        ids = {term["id"] for term in found}
        with self._tx() as conn:
            reviewed = [dict(r) for r in conn.execute("SELECT * FROM term_sql WHERE state != 'rejected' ORDER BY state = 'ratified' DESC, uses DESC")]
        reviewed = [{"id": r["id"], "question": r["question"], "sql": r["sql"], "state": r["state"], "uses": r["uses"]}
                    for r in reviewed if ids & set(json.loads(r["terms"]))][:5]
        return {"terms": found, "joins": self.joins(tables=tables) if tables else [], "sql": reviewed}

    # ---- meaning -----------------------------------------------------------------------------------------
    def index_meaning(self) -> int:
        if self.embedder is None:
            return 0
        from ..hoard_link.docs.vecmath import pack_vec
        with self._tx() as conn:
            rows = conn.execute("SELECT * FROM terms").fetchall()
            have = {r["term_id"]: r["text_hash"] for r in conn.execute("SELECT term_id, text_hash FROM term_vecs")}
        todo = []
        for row in rows:
            text = " · ".join(filter(None, [row["name"], row["name_es"], row["description"], ", ".join(json.loads(row["synonyms"]))]))
            digest = hashlib.sha1(text.encode()).hexdigest()
            if have.get(row["id"]) != digest:
                todo.append((row["id"], text, digest))
        if not todo:
            return 0
        try:
            got = self.embedder.embed_texts([t for _, t, _ in todo], kind="document")
        except Exception:  # noqa: BLE001
            return 0
        if not isinstance(got, dict) or not got.get("ok"):
            return 0
        with self._tx(write=True) as conn:
            for (tid, _, digest), vector in zip(todo, got["vectors"]):
                conn.execute("INSERT OR REPLACE INTO term_vecs(term_id, model, dim, text_hash, vector) VALUES (?, ?, ?, ?, ?)",
                             (tid, got["model"], got["dim"], digest, pack_vec(vector)))
        return len(todo)

    def _meaning(self, text: str, vectors: dict) -> dict[str, float]:
        if self.embedder is None or not vectors or not text.strip():
            return {}
        from ..hoard_link.docs.vecmath import unpack_vec
        try:
            got = self.embedder.embed_query(text)
        except Exception:  # noqa: BLE001
            return {}
        if not isinstance(got, dict) or not got.get("ok"):
            return {}
        query = got["vector"]
        out = {}
        for tid, row in vectors.items():
            if row["model"] != got["model"] or row["dim"] != got["dim"]:
                continue
            vector = unpack_vec(row["vector"], row["dim"])
            out[tid] = sum(a * b for a, b in zip(query, vector))
        return out

    # ---- asking ------------------------------------------------------------------------------------------
    def retrieve(self, question: str, limit: int = 6) -> dict:
        """What an agent needs before it writes SQL for a question: the terms, their tables with every column the
        catalog shows (type, sample values), the joins between them and the reviewed SQL."""
        found = self.find(question, limit)
        sources = {s["source_id"]: s for s in self.sources()}
        tables = []
        for key in sorted({(t["source"], t["table"]) for term in found for t in term["tables"]}):
            table = next((t for t in sources.get(key[0], {}).get("tables", []) if t["name"] == key[1]), None)
            if table is None:
                continue
            tables.append({"source": key[0], "table": key[1], "sql_name": f'{alias(key[0])}."{key[1]}"',
                           "rows_sampled": table["sample_rows"], "primary_key": table["primary_key"],
                           "columns": [{"name": c["name"], "type": c["data_type"], "values": (c["distinct_values"] or [])[:8],
                                        "date_format": c["date_format"]} for c in table["columns"]]})
        shown = {(t["source"], t["table"]) for t in tables}
        reviewed = self.term(question, limit)["sql"]
        joins = self.joins(tables=shown) if shown else []
        usable, review = [], []
        for join in joins:
            if join["state"] == "ratified" or join["evidence"]["basis"] in ("declared", "sample"):
                usable.append(join)
            else:
                review.append(join)
        return {"question": question, "terms": [{k: t[k] for k in ("id", "name", "name_es", "description", "kind", "state")} for t in found],
                "tables": tables, "joins": usable, "sql": reviewed,
                "joins_needing_review": review,
                "rules": f"One SELECT over these tables only, by their sql_name. At most {federation.ROW_LIMIT} rows come back."}

    def run(self, sql: str, *, question: str = "", tables: list[dict] | None = None, origin: str = "agent") -> dict:
        """Run reviewed or freshly written SQL, read-only. ``tables`` (from :meth:`retrieve`) narrows what it may read.
        A statement that works is remembered as proposed SQL for its question."""
        sources = self.sources()
        shown = {(alias(t["source"]), t["table"].casefold()) for t in tables} if tables else None
        result = federation.run(sources, sql, tables_shown=shown)
        saved = self._remember_sql(question, sql, origin) if question.strip() else None
        return {**result, "sql": sql.strip().rstrip(";"), "saved": saved,
                "sources": sorted({s["source_id"] for s in sources if s["engine"] == "sqlite" and alias(s["source_id"]) + "." in sql})}

    def _remember_sql(self, question: str, sql: str, origin: str) -> dict:
        statement = sql.strip().rstrip(";")
        sid = hashlib.sha1(statement.encode()).hexdigest()[:16]
        now = _now()
        terms = [t["id"] for t in self.find(question, 6)]
        with self._tx(write=True) as conn:
            row = conn.execute("SELECT state FROM term_sql WHERE id = ?", (sid,)).fetchone()
            if row is None:
                conn.execute("""INSERT INTO term_sql(id, question, sql, terms, state, origin, uses, created_at, updated_at)
                                VALUES (?, ?, ?, ?, 'proposed', ?, 1, ?, ?)""", (sid, question.strip()[:400], statement, _json(terms), origin, now, now))
                return {"id": sid, "state": "proposed"}
            conn.execute("UPDATE term_sql SET uses = uses + 1, updated_at = ? WHERE id = ?", (now, sid))
            return {"id": sid, "state": row["state"]}

    def reviewed_sql(self, state: str = "") -> list[dict]:
        with self._tx() as conn:
            rows = conn.execute("SELECT * FROM term_sql ORDER BY state = 'ratified' DESC, uses DESC, updated_at DESC").fetchall()
        return [{**dict(r), "terms": json.loads(r["terms"])} for r in rows if not state or r["state"] == state]

    # ---- a person's word ---------------------------------------------------------------------------------
    def review(self, what: str, item_id: str, state: str, **fields) -> dict:
        """Ratify, reject or put back to proposed a term, a join or a statement; for a term, also reword it."""
        table = {"term": "terms", "join": "term_joins", "sql": "term_sql"}.get(what)
        if table is None or state not in STATES:
            raise ValueError("Review a term, a join or sql, as proposed, ratified or rejected.")
        with self._tx(write=True) as conn:
            if conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (item_id,)).fetchone() is None:
                raise KeyError(item_id)
            conn.execute(f"UPDATE {table} SET state = ? WHERE id = ?", (state, item_id))
            if what == "term":
                for column in ("name", "name_es", "description"):
                    if fields.get(column) is not None:
                        conn.execute(f"UPDATE terms SET {column} = ?, origin = 'person', updated_at = ? WHERE id = ?",
                                     (str(fields[column]).strip()[:400], _now(), item_id))
                if fields.get("synonyms") is not None:
                    conn.execute("UPDATE terms SET synonyms = ?, origin = 'person', updated_at = ? WHERE id = ?",
                                 (_json([str(s).strip() for s in fields["synonyms"] if str(s).strip()][:12]), _now(), item_id))
        self.index_meaning()
        return {"what": what, "id": item_id, "state": state}

    def stats(self) -> dict:
        with self._tx() as conn:
            one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
            return {"sources": len(self.catalog.list_sources()), "terms": one("SELECT COUNT(*) FROM terms"),
                    "ratified_terms": one("SELECT COUNT(*) FROM terms WHERE state = 'ratified'"),
                    "joins": one("SELECT COUNT(*) FROM term_joins WHERE state != 'rejected'"),
                    "declared_joins": one("SELECT COUNT(*) FROM term_joins WHERE kind = 'declared'"),
                    "sql": one("SELECT COUNT(*) FROM term_sql WHERE state != 'rejected'"),
                    "ratified_sql": one("SELECT COUNT(*) FROM term_sql WHERE state = 'ratified'"),
                    "undescribed": one("SELECT COUNT(*) FROM terms WHERE origin = 'rule' AND state != 'rejected'"),
                    "describing": self._describing, "meaning_search": self.embedder is not None}


def _role(column: dict, table: dict) -> str:
    name = column["name"]
    if name in (table.get("primary_key") or []):
        return "key"
    if any(name in (key.get("columns") or []) for key in table.get("foreign_keys") or []) or reference_target(name):
        return "reference"
    if column.get("date_format") or words(name)[-1:] in (["date"], ["at"], ["on"], ["day"]):
        return "date"
    if words(name)[-1:] in (["name"], ["title"], ["label"]):
        return "label"
    return "value"


def _key_column(table: dict) -> str | None:
    primary = table.get("primary_key") or []
    if len(primary) == 1:
        return primary[0]
    return next((c["name"] for c in table["columns"] if c["name"].lower() == "id" and c.get("is_unique")), None)


def _families(terms: dict, places: dict) -> None:
    """Tables with the same columns in several sources are one family (apps that share a template)."""
    shapes: dict[tuple, list[str]] = {}
    for tid, term in terms.items():
        if term["kind"] != "entity":
            continue
        by_table: dict[tuple, set] = {}
        for source_id, table, column, _ in places.get(tid, ()):
            if column:
                by_table.setdefault((source_id, table), set()).add(column.casefold())
        for shape in by_table.values():
            if len(shape) >= 3:
                shapes.setdefault(tuple(sorted(shape)), []).append(tid)
    for shape, members in shapes.items():
        if len(set(members)) > 1:
            name = hashlib.sha1("|".join(shape).encode()).hexdigest()[:8]
            for tid in members:
                terms[tid]["family"] = name


def open_ontology(data_dir, *, catalog=None, embedder=None) -> Ontology:
    directory = Path(data_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return Ontology(directory, catalog=catalog, embedder=embedder)
