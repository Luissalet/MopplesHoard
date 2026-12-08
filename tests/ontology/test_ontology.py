"""The ontology over declared databases: terms and joins from the catalog, read-only validated SQL across sources."""
import sqlite3
from contextlib import closing

import pytest

from mopple_hoard.catalog import open_catalog
from mopple_hoard.ontology import QueryError, _federation, open_ontology
from mopple_hoard.ontology._model import answer, describer
from mopple_hoard.ontology._names import column_term, reference_target, table_term


def _db(path, script, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(script)
        for sql, values in rows:
            conn.executemany(sql, values)


@pytest.fixture
def ontology(tmp_path):
    """Two apps: a shop with customers and orders (a declared key and one only the name suggests), and a ledger whose
    entries point at the shop's orders from another file."""
    _db(tmp_path / "shop" / "shop.db", """
        CREATE TABLE customers(id INTEGER PRIMARY KEY, name TEXT, email TEXT, secret TEXT);
        CREATE TABLE orders(id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(id), total REAL, placed_at TEXT, status TEXT);
        CREATE TABLE order_items(id INTEGER PRIMARY KEY, order_id INTEGER, product TEXT, quantity INTEGER);
        CREATE TABLE notes(id INTEGER PRIMARY KEY, ghost_id INTEGER, status TEXT);
    """, [("INSERT INTO customers(id, name, email, secret) VALUES (?, ?, ?, ?)", [(1, "Ana", "a@x", "s1"), (2, "Blas", "b@x", "s2")]),
          ("INSERT INTO orders(id, customer_id, total, placed_at, status) VALUES (?, ?, ?, ?, ?)",
           [(10, 1, 30.0, "2026-01-05", "sent"), (11, 1, 12.5, "2026-02-01", "open"), (12, 2, 7.0, "2026-02-03", "sent")]),
          ("INSERT INTO order_items(order_id, product, quantity) VALUES (?, ?, ?)", [(10, "filament", 2), (11, "nozzle", 1)]),
          ("INSERT INTO notes(ghost_id, status) VALUES (?, ?)", [(99, "x")])])
    _db(tmp_path / "ledger" / "ledger.db", """
        CREATE TABLE entries(id INTEGER PRIMARY KEY, order_id INTEGER, amount REAL, status TEXT);
    """, [("INSERT INTO entries(order_id, amount, status) VALUES (?, ?, ?)", [(10, -30.0, "paid"), (12, -7.0, "paid"), (500, -1.0, "paid")])])
    catalog = open_catalog(tmp_path / "mopple")
    catalog.register_source("shop", {"engine": "sqlite", "path": "{DATA_DIR}/shop.db", "tables": ["customers", "orders", "order_items", "notes"],
                                     "hidden_columns": ["customers.secret"]}, source_data_dir=tmp_path / "shop")
    catalog.register_source("ledger", {"engine": "sqlite", "path": "{DATA_DIR}/ledger.db", "tables": ["entries"]},
                            source_data_dir=tmp_path / "ledger")
    return open_ontology(tmp_path / "mopple", catalog=catalog)


def test_names_become_the_words_a_person_uses():
    assert table_term("order_items") == "order item" and table_term("Customers") == "customer"
    assert column_term("customer_id") == "customer" and column_term("placedAt") == "placed at"
    assert reference_target("order_id") == "order" and reference_target("total") == ""


def test_compiling_proposes_terms_and_only_joins_the_data_confirm(ontology):
    report = ontology.compile()
    assert report["sources"] == 2 and report["new_terms"] == report["terms"] and report["described"] == 0
    names = {t["name"]: t for t in ontology.terms()}
    assert {"customer", "order", "order item", "entry", "note"} <= set(names)
    assert names["status"]["kind"] == "attribute" and len(names["status"]["tables"]) == 3      # a word three tables share
    assert "secret" not in [c["name"] for c in names["customer"]["tables"][0]["columns"]]      # hidden stays hidden
    joins = {(j["left"]["table"], j["left"]["column"], j["right"]["source"], j["right"]["table"]): j for j in ontology.joins()}
    assert joins[("orders", "customer_id", "shop", "customers")]["kind"] == "declared"
    assert joins[("order_items", "order_id", "shop", "orders")]["kind"] == "inferred"
    crossing = joins[("entries", "order_id", "shop", "orders")]
    assert crossing["kind"] == "inferred" and crossing["matched_rows"] == 2 and crossing["left"]["source"] == "ledger"
    assert not any(j["left"]["column"] == "ghost_id" for j in ontology.joins())               # points at nothing: not kept
    assert ontology.compile()["new_terms"] == 0


def test_a_term_is_found_by_any_of_its_names_and_a_person_has_the_last_word(ontology):
    ontology.compile()
    assert ontology.term("orders")["terms"][0]["id"] == "entity:order"
    assert ontology.term("pedido")["terms"] == []
    ontology.review("term", "entity:order", "ratified", name_es="pedido", synonyms=["compra", "purchase"])
    found = ontology.term("pedidos")
    assert found["terms"][0]["id"] == "entity:order" and found["terms"][0]["state"] == "ratified"
    assert {j["right"]["table"] for j in found["joins"]} >= {"customers", "orders"}
    assert ontology.term("compra")["terms"][0]["id"] == "entity:order"
    ontology.review("term", "entity:note", "rejected")
    assert ontology.term("note")["terms"] == []
    ontology.compile()
    kept = {t["id"]: t for t in ontology.terms()}
    assert kept["entity:order"]["name_es"] == "pedido" and kept["entity:note"]["state"] == "rejected"
    with pytest.raises(KeyError):
        ontology.review("term", "entity:nope", "ratified")
    with pytest.raises(ValueError):
        ontology.review("table", "x", "ratified")


def test_sql_runs_across_sources_read_only_within_what_the_catalog_shows(ontology):
    ontology.compile()
    got = ontology.run('SELECT c.name, SUM(e.amount) AS paid FROM ledger."entries" e JOIN shop."orders" o ON o.id = e.order_id '
                       'JOIN shop."customers" c ON c.id = o.customer_id GROUP BY c.name ORDER BY c.name', question="what did each customer pay")
    assert got["columns"] == ["name", "paid"] and got["rows"] == [["Ana", -30.0], ["Blas", -7.0]]
    assert got["sources"] == ["ledger", "shop"] and got["saved"]["state"] == "proposed"
    assert ontology.run(got["sql"], question="again")["saved"]["id"] == got["saved"]["id"]
    assert ontology.reviewed_sql()[0]["uses"] == 2
    for bad, said in (('SELECT secret FROM shop."customers"', "does not show"),
                      ("SELECT name FROM shop.sqlite_master", "does not show"),
                      ('DELETE FROM shop."orders"', "Only one SELECT"),
                      ('SELECT 1; SELECT 2', "one statement"),
                      ("PRAGMA table_info(orders)", "Only one SELECT"),
                      ('SELECT * FROM shop."nope"', "no such table")):
        with pytest.raises(QueryError, match=said):
            ontology.run(bad)
    with pytest.raises(QueryError, match="does not show"):                              # only what retrieve showed
        ontology.run('SELECT * FROM ledger."entries"', tables=[{"source": "shop", "table": "orders"}])
    with closing(sqlite3.connect(ontology.sources()[0]["path"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 3             # nothing was written


def test_rows_and_time_are_limited(ontology, monkeypatch):
    ontology.compile()
    monkeypatch.setattr(_federation, "ROW_LIMIT", 2)
    got = _federation.run(ontology.sources(), 'SELECT id FROM shop."orders" ORDER BY id', row_limit=2)
    assert got["rows"] == [[10], [11]] and got["truncated"]
    slow = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n"
    with pytest.raises(QueryError, match="took more than"):
        _federation.run(ontology.sources(), slow, time_limit_s=0.2)


def test_retrieve_gives_an_agent_what_it_needs_to_write_the_sql(ontology):
    ontology.compile()
    got = ontology.retrieve("orders of each customer")
    assert [t["id"] for t in got["terms"]][:2] == ["entity:customer", "entity:order"] or {"entity:customer", "entity:order"} <= {t["id"] for t in got["terms"]}
    orders = next(t for t in got["tables"] if t["table"] == "orders")
    assert orders["sql_name"] == 'shop."orders"' and "status" in [c["name"] for c in orders["columns"]]
    assert next(c for c in orders["columns"] if c["name"] == "status")["values"] == ["open", "sent"]
    assert any(j["on"] == 'shop."orders"."customer_id" = shop."customers"."id"' for j in got["joins"])


def test_the_model_words_the_terms_and_writes_sql_it_must_get_right(ontology):
    said = []

    def chat(messages, **_):
        said.append(messages)
        if "name business terms" in messages[0]["content"]:
            return {"ok": True, "json": {"entity:order": {"name_es": "pedido", "description": "A purchase.", "synonyms": ["compra"]},
                                         "entity:nope": {"name_es": "x"}, "entity:note": "not an object"}}
        if len(messages) == 2:
            return {"ok": True, "json": {"sql": 'SELECT COUNT(*) FROM shop."ordrs"'}}
        return {"ok": True, "text": 'here: {"sql": "SELECT COUNT(*) AS n FROM shop.\\"orders\\""}'}

    report = ontology.compile(describe=describer(chat))
    assert report["described"] == 1 and ontology.term("pedido")["terms"][0]["origin"] == "model"
    got = answer(ontology, chat, "how many orders are there")
    assert got["ok"] and got["rows"] == [[3]] and "no such table" in said[-1][-1]["content"]
    assert ontology.reviewed_sql()[0]["origin"] == "model"
    assert answer(ontology, chat, "zzzz qqqq")["kind"] == "not_answerable"
    assert answer(ontology, lambda *a, **k: {"ok": False, "error": "no_model"}, "orders")["kind"] == "no_model"
    assert answer(ontology, lambda *a, **k: {"ok": True, "json": {"sql": "", "reason": "no dates"}}, "orders")["error"] == "no dates"
    assert answer(ontology, lambda *a, **k: {"ok": True, "json": {"sql": "DROP TABLE x"}}, "orders")["kind"] == "invalid_sql"


def test_terms_compiled_without_the_model_are_worded_later_without_blocking(ontology):
    import threading
    asked = threading.Event(); release = threading.Event()

    def chat(messages, **_):
        asked.set(); release.wait(5)
        return {"ok": True, "json": {"entity:order": {"name_es": "pedido", "description": "A purchase.", "synonyms": []}}}

    report = ontology.compile()
    before = ontology.stats()
    assert report["described"] == 0 and before["undescribed"] == before["terms"] and not before["describing"]
    assert ontology.describe_in_background(describer(chat)) and asked.wait(5)
    assert ontology.stats()["describing"] and not ontology.describe_in_background(describer(chat))
    release.set()
    for _ in range(100):
        if not ontology.stats()["describing"]:
            break
        threading.Event().wait(0.05)
    after = ontology.stats()
    assert after["undescribed"] == before["undescribed"] - 1 and ontology.term("pedido")["terms"][0]["origin"] == "model"
