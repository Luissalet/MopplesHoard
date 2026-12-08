"""Tables of the skill bank."""

from __future__ import annotations

VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, location TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
  license TEXT NOT NULL DEFAULT '', default_state TEXT NOT NULL DEFAULT 'candidate',
  trust_prior REAL NOT NULL DEFAULT 0.5, watch INTEGER NOT NULL DEFAULT 1, revision TEXT NOT NULL DEFAULT '',
  root TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, last_scan TEXT, last_result TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS source_files(
  source_id TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL, slug TEXT NOT NULL, seen_at TEXT NOT NULL,
  PRIMARY KEY(source_id, path));
CREATE TABLE IF NOT EXISTS skills(
  slug TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}', files TEXT NOT NULL DEFAULT '[]',
  version TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'candidate', source_id TEXT NOT NULL,
  origin_path TEXT NOT NULL DEFAULT '', origin_url TEXT NOT NULL DEFAULT '', license TEXT NOT NULL DEFAULT '',
  reuse TEXT NOT NULL DEFAULT 'check', sha256 TEXT NOT NULL DEFAULT '', quality REAL NOT NULL DEFAULT 0,
  flags TEXT NOT NULL DEFAULT '[]', served INTEGER NOT NULL DEFAULT 0, opened INTEGER NOT NULL DEFAULT 0,
  uses INTEGER NOT NULL DEFAULT 0, helpful INTEGER NOT NULL DEFAULT 0, unhelpful INTEGER NOT NULL DEFAULT 0,
  duplicate_of TEXT, missing INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  last_used_at TEXT);
CREATE INDEX IF NOT EXISTS skills_source ON skills(source_id);
CREATE INDEX IF NOT EXISTS skills_sha ON skills(sha256);
CREATE TABLE IF NOT EXISTS skill_tags(
  slug TEXT NOT NULL, tag TEXT NOT NULL, origin TEXT NOT NULL DEFAULT 'author', PRIMARY KEY(slug, tag));
CREATE INDEX IF NOT EXISTS skill_tags_tag ON skill_tags(tag);
CREATE TABLE IF NOT EXISTS usage(
  id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT NOT NULL, event TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '',
  app TEXT NOT NULL DEFAULT '', need TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS usage_slug ON usage(slug, at);
CREATE TABLE IF NOT EXISTS gaps(
  norm TEXT PRIMARY KEY, need TEXT NOT NULL, app TEXT NOT NULL DEFAULT '', hits INTEGER NOT NULL DEFAULT 1,
  best REAL NOT NULL DEFAULT 0, best_slug TEXT NOT NULL DEFAULT '', first_at TEXT NOT NULL, last_at TEXT NOT NULL,
  resolved_by TEXT);
CREATE TABLE IF NOT EXISTS probes(repo TEXT PRIMARY KEY, at TEXT NOT NULL, found INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS skill_vecs(slug TEXT PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL, sha256 TEXT NOT NULL, vector BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS apps(id TEXT PRIMARY KEY, name TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT '',
  shelf TEXT NOT NULL DEFAULT '[]', library TEXT NOT NULL DEFAULT '', seen_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gap_reports(norm TEXT PRIMARY KEY, target TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reviews(slug TEXT PRIMARY KEY, sha256 TEXT NOT NULL, model TEXT NOT NULL DEFAULT '',
  procedure INTEGER NOT NULL, quality INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '', at TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5(
  slug UNINDEXED, name, description, tags, body, tokenize = 'unicode61 remove_diacritics 2');
"""


def migrate(conn) -> None:
    for statement in SCHEMA.split(";\n"):
        if statement.strip():
            conn.execute(statement)
    conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('schema', ?)", (str(VERSION),))
