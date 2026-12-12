"""Tables of the ontology: what a business term means, where it lives, how tables join and which SQL was reviewed."""

from __future__ import annotations

SCHEMA = """
CREATE TABLE IF NOT EXISTS terms(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, name_es TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
  synonyms TEXT NOT NULL DEFAULT '[]', kind TEXT NOT NULL, family TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'proposed', origin TEXT NOT NULL DEFAULT 'rule',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS term_columns(
  term_id TEXT NOT NULL, source_id TEXT NOT NULL, table_name TEXT NOT NULL, column_name TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'value', PRIMARY KEY (term_id, source_id, table_name, column_name));
CREATE INDEX IF NOT EXISTS term_columns_place ON term_columns(source_id, table_name);
CREATE TABLE IF NOT EXISTS term_joins(
  id TEXT PRIMARY KEY, left_source TEXT NOT NULL, left_table TEXT NOT NULL, left_column TEXT NOT NULL,
  right_source TEXT NOT NULL, right_table TEXT NOT NULL, right_column TEXT NOT NULL,
  kind TEXT NOT NULL, matched_rows INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'proposed',
  checked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS term_join_samples(
  join_id TEXT PRIMARY KEY, sampled INTEGER NOT NULL, non_null INTEGER NOT NULL,
  distinct_keys INTEGER NOT NULL, matched_keys INTEGER NOT NULL, joined_rows INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS term_sql(
  id TEXT PRIMARY KEY, question TEXT NOT NULL, sql TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]',
  terms TEXT NOT NULL DEFAULT '[]', state TEXT NOT NULL DEFAULT 'proposed', origin TEXT NOT NULL DEFAULT 'agent',
  uses INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS term_vecs(term_id TEXT PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL,
  text_hash TEXT NOT NULL, vector BLOB NOT NULL);
"""

STATES = ("proposed", "ratified", "rejected")
