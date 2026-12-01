"""Migration contract tests using generated source files and a real destination."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from mopple_hoard.migrate.vitruvius import plan, run
from mopple_hoard.store import open_store


# Structural snapshot of the shipped design migrations and Babel schema v2.
# The files below are generated for each test. Every inserted value is synthetic.

DESIGN_SCHEMA = """
CREATE TABLE sources (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT 'git',
  url TEXT NOT NULL DEFAULT '',
  license TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '[]',
  paths TEXT NOT NULL DEFAULT '[]',
  structured INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'idle',
  error TEXT NOT NULL DEFAULT '',
  docs INTEGER NOT NULL DEFAULT 0,
  chunks INTEGER NOT NULL DEFAULT 0,
  commit_sha TEXT NOT NULL DEFAULT '',
  last_ingest_ts REAL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL,
  path TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'other',
  lang TEXT NOT NULL DEFAULT '',
  bytes INTEGER NOT NULL DEFAULT 0,
  hash TEXT NOT NULL DEFAULT '',
  updated_ts REAL NOT NULL DEFAULT 0
);
CREATE INDEX documents_source ON documents(source_id);
CREATE TABLE chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL,
  heading TEXT NOT NULL DEFAULT '',
  ordinal INTEGER NOT NULL DEFAULT 0,
  text TEXT NOT NULL DEFAULT '',
  tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX chunks_document ON chunks(document_id);
CREATE VIRTUAL TABLE chunks_fts USING fts5(heading, text, content='chunks', content_rowid='id');
CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, heading, text) VALUES (new.id, new.heading, new.text);
END;
CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, heading, text) VALUES ('delete', old.id, old.heading, old.text);
END;
CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, heading, text) VALUES ('delete', old.id, old.heading, old.text);
  INSERT INTO chunks_fts(rowid, heading, text) VALUES (new.id, new.heading, new.text);
END;
CREATE TABLE chunk_vectors (
  chunk_id INTEGER PRIMARY KEY,
  dim INTEGER NOT NULL,
  vec BLOB NOT NULL
);
CREATE TABLE styles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  slug TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  keywords TEXT NOT NULL DEFAULT '[]',
  colors TEXT NOT NULL DEFAULT '[]',
  typography TEXT NOT NULL DEFAULT '{}',
  effects TEXT NOT NULL DEFAULT '[]',
  best_for TEXT NOT NULL DEFAULT '[]',
  avoid TEXT NOT NULL DEFAULT '[]',
  css_hints TEXT NOT NULL DEFAULT '',
  raw TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX styles_source ON styles(source_id);
CREATE TABLE palettes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  product_type TEXT NOT NULL DEFAULT '',
  colors TEXT NOT NULL DEFAULT '[]',
  notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX palettes_source ON palettes(source_id);
CREATE TABLE font_pairings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL,
  heading TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  mono TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT '',
  mood TEXT NOT NULL DEFAULT '',
  google_fonts_url TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX font_pairings_source ON font_pairings(source_id);
CREATE TABLE rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL,
  area TEXT NOT NULL DEFAULT 'content',
  severity TEXT NOT NULL DEFAULT 'info',
  title TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  check_id TEXT
);
CREATE INDEX rules_source ON rules(source_id);
CREATE INDEX rules_area ON rules(area);
CREATE INDEX rules_check_id ON rules(check_id);

CREATE TABLE renders (
  id TEXT PRIMARY KEY,
  created_ts REAL NOT NULL,
  kind TEXT NOT NULL DEFAULT 'html',
  input_hash TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  widths TEXT NOT NULL DEFAULT '[]',
  dark INTEGER NOT NULL DEFAULT 0,
  files TEXT NOT NULL DEFAULT '[]',
  metrics TEXT NOT NULL DEFAULT '{}',
  lint TEXT NOT NULL DEFAULT '{}',
  ms REAL NOT NULL DEFAULT 0
);
CREATE INDEX renders_created ON renders(created_ts);
CREATE TABLE critiques (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  render_id TEXT NOT NULL,
  created_ts REAL NOT NULL,
  focus TEXT NOT NULL DEFAULT '',
  score REAL NOT NULL DEFAULT 0,
  heuristic_score REAL NOT NULL DEFAULT 0,
  vision_model TEXT,
  findings TEXT NOT NULL DEFAULT '[]',
  summary TEXT NOT NULL DEFAULT '',
  ms REAL NOT NULL DEFAULT 0
);
CREATE INDEX critiques_render ON critiques(render_id);
CREATE TABLE design_systems (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  created_ts REAL NOT NULL,
  brief TEXT NOT NULL DEFAULT '{}',
  tokens TEXT NOT NULL DEFAULT '{}',
  css TEXT NOT NULL DEFAULT '',
  tailwind TEXT NOT NULL DEFAULT '',
  preview_render_id TEXT
);
CREATE INDEX design_systems_created ON design_systems(created_ts);
CREATE TABLE references_t (
  id TEXT PRIMARY KEY,
  created_ts REAL NOT NULL,
  url TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT '',
  vibe TEXT NOT NULL DEFAULT '',
  files TEXT NOT NULL DEFAULT '{}',
  palette TEXT NOT NULL DEFAULT '[]',
  fonts TEXT NOT NULL DEFAULT '[]',
  libs TEXT NOT NULL DEFAULT '[]',
  motion TEXT NOT NULL DEFAULT '{}',
  analysis TEXT NOT NULL DEFAULT '{}',
  source_id TEXT
);
CREATE INDEX references_created ON references_t(created_ts);
CREATE VIRTUAL TABLE references_fts USING fts5(title, description, tags, note, vibe, fonts, libs, content='references_t', content_rowid='rowid');
CREATE TRIGGER references_ai AFTER INSERT ON references_t BEGIN
  INSERT INTO references_fts(rowid, title, description, tags, note, vibe, fonts, libs)
  VALUES (new.rowid, new.title, new.description, new.tags, new.note, new.vibe, new.fonts, new.libs);
END;
CREATE TRIGGER references_ad AFTER DELETE ON references_t BEGIN
  INSERT INTO references_fts(references_fts, rowid, title, description, tags, note, vibe, fonts, libs)
  VALUES ('delete', old.rowid, old.title, old.description, old.tags, old.note, old.vibe, old.fonts, old.libs);
END;
CREATE TRIGGER references_au AFTER UPDATE ON references_t BEGIN
  INSERT INTO references_fts(references_fts, rowid, title, description, tags, note, vibe, fonts, libs)
  VALUES ('delete', old.rowid, old.title, old.description, old.tags, old.note, old.vibe, old.fonts, old.libs);
  INSERT INTO references_fts(rowid, title, description, tags, note, vibe, fonts, libs)
  VALUES (new.rowid, new.title, new.description, new.tags, new.note, new.vibe, new.fonts, new.libs);
END;
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE vectors (
  hash TEXT NOT NULL,
  model TEXT NOT NULL,
  dim INTEGER NOT NULL,
  vec BLOB NOT NULL,
  PRIMARY KEY (hash, model)
);

CREATE TABLE theme_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  slug TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  axes TEXT NOT NULL DEFAULT '',
  tokens_id TEXT,
  prompt TEXT NOT NULL DEFAULT '',
  seed TEXT NOT NULL DEFAULT ''
);
CREATE INDEX theme_log_ts ON theme_log(ts);
CREATE TABLE waivers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  render_id TEXT NOT NULL,
  rule_id TEXT NOT NULL,
  reason TEXT NOT NULL,
  reason_key TEXT NOT NULL,
  created_ts REAL NOT NULL,
  UNIQUE (render_id, rule_id)
);
CREATE INDEX waivers_render ON waivers(render_id);
CREATE TABLE kept_snapshots (
  id TEXT PRIMARY KEY,
  created_ts REAL NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX kept_created ON kept_snapshots(created_ts);
CREATE TABLE reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  render_id TEXT NOT NULL,
  created_ts REAL NOT NULL,
  verdict TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '',
  findings TEXT NOT NULL DEFAULT '[]',
  ms REAL NOT NULL DEFAULT 0
);
CREATE INDEX reviews_render ON reviews(render_id);
"""

BABEL_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS environments (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    project_path TEXT,
    python_path TEXT,
    python_version TEXT,
    node_modules_path TEXT,
    node_version TEXT,
    is_builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS libraries (
    id TEXT PRIMARY KEY,
    ecosystem TEXT NOT NULL,       -- python | js | docset | markdown
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    source TEXT NOT NULL,          -- e.g. env:<id>, node_modules:<id>, devdocs, folder
    env_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | indexing | done | partial | error
    entry_count INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    indexed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_libraries_lookup ON libraries(ecosystem, name, version, source);

CREATE TABLE IF NOT EXISTS entries (
    id TEXT PRIMARY KEY,
    library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    qualname TEXT NOT NULL,
    kind TEXT NOT NULL,             -- module|class|function|method|attribute|property|section
    signature TEXT,
    params_json TEXT,
    returns TEXT,
    summary TEXT,
    doc TEXT,
    deprecated INTEGER NOT NULL DEFAULT 0,
    deprecated_note TEXT,
    source_path TEXT,
    source_line INTEGER,
    parent_id TEXT,
    target TEXT,                    -- canonical (definition) path, python only
    meta_json TEXT                  -- completeness / call-shape facts for the checker
);
CREATE INDEX IF NOT EXISTS idx_entries_library ON entries(library_id);
CREATE INDEX IF NOT EXISTS idx_entries_qualname ON entries(qualname);
CREATE INDEX IF NOT EXISTS idx_entries_name ON entries(name);
CREATE INDEX IF NOT EXISTS idx_libraries_env ON libraries(env_id, ecosystem, status);

CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    name, qualname, signature, summary, doc,
    content='entries', content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
    INSERT INTO entries_fts(rowid, name, qualname, signature, summary, doc)
    VALUES (new.rowid, new.name, new.qualname, new.signature, new.summary, new.doc);
END;
CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
    INSERT INTO entries_fts(entries_fts, rowid, name, qualname, signature, summary, doc)
    VALUES ('delete', old.rowid, old.name, old.qualname, old.signature, old.summary, old.doc);
END;
CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN
    INSERT INTO entries_fts(entries_fts, rowid, name, qualname, signature, summary, doc)
    VALUES ('delete', old.rowid, old.name, old.qualname, old.signature, old.summary, old.doc);
    INSERT INTO entries_fts(rowid, name, qualname, signature, summary, doc)
    VALUES (new.rowid, new.name, new.qualname, new.signature, new.summary, new.doc);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS names_trigram USING fts5(
    name, entry_id UNINDEXED, tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS entries_trigram_ai AFTER INSERT ON entries BEGIN
    INSERT INTO names_trigram(rowid, name, entry_id) VALUES (new.rowid, new.name, new.id);
END;
CREATE TRIGGER IF NOT EXISTS entries_trigram_ad AFTER DELETE ON entries BEGIN
    DELETE FROM names_trigram WHERE rowid = old.rowid;
END;

CREATE TABLE IF NOT EXISTS docsets (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version TEXT,
    library_id TEXT REFERENCES libraries(id) ON DELETE CASCADE,
    installed_at TEXT NOT NULL,
    entry_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',  -- queued|running|done|error
    progress REAL NOT NULL DEFAULT 0.0,
    message TEXT,
    result_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    tool TEXT NOT NULL,
    args_summary TEXT,
    duration_ms REAL,
    ok INTEGER NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_calls_ts ON agent_calls(ts);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


class ToyEmbedder:
    def embed_texts(self, texts, *, kind="document"):
        return {"ok": True, "model": "toy-vector", "dim": 2, "vectors": [[1.0, 0.0] for _ in texts]}

    def embed_query(self, text):
        return {"ok": True, "model": "toy-vector", "dim": 2, "vector": [1.0, 0.0]}


def make_database(path, schema, seed):
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(schema)
        conn.executescript(seed)


def query(path, sql, parameters=()):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql, parameters).fetchall()


class MigrationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "library # sample"
        self.design = self.root / "data/design/vitruvius.db"
        self.babel = self.root / "data/babel/babel.db"
        self.target = Path(temp.name) / "target"
        make_database(self.design, DESIGN_SCHEMA, """
            INSERT INTO sources(id, url, license, commit_sha, last_ingest_ts)
                VALUES ('toy', 'https://docs.example.invalid/design', 'MIT', 'example', 1700000000);
            INSERT INTO documents(id, source_id, path, title, kind, updated_ts) VALUES
                (2, 'toy', 'color.md', 'Color decisions', 'guide', 1700000000),
                (3, 'missing', 'orphan.md', 'Orphan', 'guide', 1700000000),
                (4, 'toy', 'empty.md', 'Empty note', 'guide', 1700000000);
            INSERT INTO chunks(id, document_id, heading, ordinal, text, tokens) VALUES
                (5, 2, 'Readability', 0, 'Use legible orange accents.', 8),
                (6, 2, 'Readability', 0, 'A second section.', 4),
                (7, 3, 'Missing', 0, 'Unattributed.', 4);
            INSERT INTO styles(source_id, name, slug, description) VALUES
                ('toy', 'Quiet Cards', 'quiet', 'Broad spacing'), ('toy', 'Quiet Cards II', 'quiet', 'More spacing');
            INSERT INTO palettes(source_id, name, product_type, colors) VALUES
                ('toy', 'Night blue', 'Demo', '["#112233"]');
            INSERT INTO font_pairings(source_id, heading, body, notes) VALUES
                ('toy', 'Display Example', 'Body Example', 'Pairing demo');
            INSERT INTO rules(source_id, area, title, text, check_id) VALUES
                ('toy', 'layout', 'Spacing rule', 'Separate labels.', 'spacing');
            INSERT INTO vectors(hash, model, dim, vec) VALUES ('old', 'legacy', 2, x'0000000000000000');
            INSERT INTO references_t(id, created_ts, title) VALUES ('local-only', 1700000000, 'Local capture');
        """)
        make_database(self.babel, BABEL_SCHEMA, """
            INSERT INTO environments(id, label, created_at)
                VALUES ('toy-env', 'Generated fixture', '2024-01-01T00:00:00Z');
            INSERT INTO libraries(id, ecosystem, name, version, source, env_id, status, created_at) VALUES
                ('lib-1', 'python', 'sample', '1.0', 'env:toy-env', 'toy-env', 'superseded', '2024-01-01T00:00:00Z'),
                ('lib-2', 'python', 'sample', '2.0', 'env:toy-env', 'toy-env', 'done', '2024-01-01T00:00:00Z');
            INSERT INTO entries(id, library_id, name, qualname, kind, signature, doc,
                                parent_id, source_line, target, meta_json) VALUES
                ('module', 'lib-1', 'sample', 'sample', 'module', NULL, 'API module.', NULL, 1, 'sample', NULL),
                ('old', 'lib-1', 'paint', 'sample.paint', 'function', '(old_color)',
                 'Toy old text.', 'module', 3, 'sample.paint', '{"complete":true}'),
                ('new', 'lib-2', 'paint', 'sample.paint', 'function', '(new_color)',
                 'Toy new text.', 'module', 9, 'sample.paint', NULL);
            INSERT INTO docsets(slug, name, version, library_id, installed_at)
                VALUES ('toy-guide', 'Toy Guide', '2.0', 'lib-2', '2024-01-01T00:00:00Z');
            INSERT INTO agent_calls(ts, tool, args_summary, ok)
                VALUES ('2024-01-01T00:00:00Z', 'lookup', 'operational log', 1);
        """)

    def test_plan_and_default_run_read_only(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("The dry run accessed the store")

        class ForbiddenStore:
            __getattr__ = forbidden

        before = (self.design.read_bytes(), self.babel.read_bytes())
        report = plan(self.root)
        self.assertEqual(report, run(self.root / "data", ForbiddenStore()))
        self.assertEqual(report["expected"], {"items": 9, "documents": 5, "chunks": 5, "links": 12})
        self.assertEqual(report["design"]["vectors"]["excluded"], 1)
        self.assertEqual(report["design"]["references_t"]["excluded"], 1)
        self.assertEqual(report["design"]["documents"]["orphaned"], 1)
        self.assertEqual(report["design"]["chunks"]["orphaned"], 1)
        self.assertEqual(report["differences"]["babel_unresolved_parents"], 1)
        self.assertEqual(before, (self.design.read_bytes(), self.babel.read_bytes()))
        self.assertFalse(self.target.exists())

    def test_applies_through_real_store_with_citations_and_version_scopes(self):
        store = open_store(self.target, embedder=ToyEmbedder())
        report = run(self.root, store, dry_run=False)
        self.assertEqual(report["writes"]["documents"]["created"], 2)
        self.assertEqual(report["writes"]["entries"]["created"], 3)
        self.assertEqual(report["writes"]["links_ensured"], 12)
        hit, *_ = store.recall("legible orange", kinds=["document"], source_app="vitruvius")
        self.assertEqual(hit["title"], "Color decisions")
        self.assertEqual(hit["source"]["document"]["path"], "color.md")
        self.assertEqual(hit["source"]["license"], "MIT")
        self.assertEqual(hit["source"]["commit"], "example")
        self.assertTrue(hit["locator"].startswith("section:0:1:"))
        for version, signature in (("1.0", "(old_color)"), ("2.0", "(new_color)")):
            scope = {"project": "babel:" + json.dumps(["python", "sample", version])}
            symbol, = store.recall(signature.strip("()"), scope=scope, kinds=["document"], limit=1)
            self.assertEqual(symbol["source"]["entry"]["signature"], signature)
            self.assertEqual(symbol["source"]["version"], version)
            self.assertEqual(symbol["locator"], f"symbol:sample.paint:line:{3 if version == '1.0' else 9}")
            edges = store.around(symbol["uri"], scope=scope)["edges"]
            self.assertEqual({edge["rel"] for edge in edges},
                             {"documented-in", "member-of"} if version == "1.0" else {"documented-in"})
        self.assertEqual(store.recall("sample paint", source_app="babel"), [])
        target_db = self.target / "mopple.db"
        self.assertEqual(query(target_db, "SELECT count(*) FROM chunks"), [(5,)])
        self.assertEqual(query(target_db, "SELECT DISTINCT model, dim FROM chunk_vecs"), [("toy-vector", 2)])
        self.assertEqual(query(target_db, "SELECT count(*) FROM usage"), [(0,)])

    def test_resumes_after_partial_write_and_applies_reverted_content(self):
        store = open_store(self.target)
        original = store.link
        with patch.object(store, "link", side_effect=RuntimeError("simulated interruption")):
            with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
                run(self.root, store, dry_run=False)
        self.assertEqual(store.link, original)
        result = run(self.root, store, dry_run=False)
        self.assertEqual(result["writes"]["documents"]["unchanged"], 1)
        self.assertEqual(result["writes"]["documents"]["created"], 1)
        counts = "SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM edges), (SELECT count(*) FROM outbox_seen)"
        before = query(self.target / "mopple.db", counts)
        repeated = run(self.root, store, dry_run=False)
        self.assertEqual(repeated["writes"]["entries"]["unchanged"], 3)
        self.assertEqual(repeated["writes"]["styles"]["unchanged"], 2)
        self.assertEqual(query(self.target / "mopple.db", counts), before)

        for text in ("Try cobalt.", "Use legible orange accents."):
            with closing(sqlite3.connect(self.design)) as conn, conn:
                conn.execute("UPDATE chunks SET text = ? WHERE id = 5", (text,))
            result = run(self.root, store, dry_run=False)
            self.assertEqual(result["writes"]["documents"]["updated"], 1)
            self.assertEqual(result["writes"]["documents"]["unchanged"], 1)
            self.assertEqual(query(self.target / "mopple.db", "SELECT count(*) FROM chunks WHERE text LIKE ?",
                                   (f"%{text}",)), [(1,)])
            self.assertEqual(query(self.target / "mopple.db", counts)[0][:2], before[0][:2])

    def test_existing_unmanaged_item_is_reported_as_conflict(self):
        store = open_store(self.target)
        run(self.root, store, dry_run=False)
        (uri,), = query(self.target / "mopple.db", "SELECT uri FROM items WHERE kind = 'palette'")
        store.put_item(uri, "palette", "Manual replacement", source={"owner": "fixture"})
        changed = run(self.root, store, dry_run=False)
        self.assertEqual(changed["writes"]["palettes"]["conflicts"], 1)
        self.assertEqual(changed["writes"]["palettes"]["updated"], 0)
        self.assertEqual(changed["writes"]["links_ensured"], 11)
        self.assertEqual(store.get_item(uri)["title"], "Manual replacement")

    def test_missing_source_does_not_create_database(self):
        self.babel.unlink()
        with self.assertRaises(FileNotFoundError):
            plan(self.root)
        self.assertFalse(self.babel.exists())


if __name__ == "__main__":
    unittest.main()
