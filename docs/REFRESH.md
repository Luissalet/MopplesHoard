# Refreshing the imported sources

Mopple keeps a copy of what other apps know. Those apps keep writing to their own databases, so the copy goes stale.
`mopple_hoard/migrate/refresh.py` re-imports each source on a schedule: it snapshots the source, then runs the same
importer as `python -m mopple_hoard.migrate run --apply` on the snapshot. Applying a snapshot twice is idempotent.

An instance without `<data-dir>/refresh-sources.json` does nothing. The plan lives in the data folder, outside the repo.

## The plan file

```json
{"sources": [
  {"name": "hypatia", "source": "hypatia", "every_hours": 12,
   "files": [{"from": "E:/apps/hypatia/hypatia-hoard.db", "as": "hypatia-hoard.db"}],
   "trees": [{"from": "E:/apps/hypatia/data/video", "as": "video", "suffixes": [".md", ".json"]}],
   "source_path": "hypatia-hoard.db",
   "prepare": ["python", "pull_from_laptop.py"]}
]}
```

- `name`: letters, digits, `.`, `_`, `-`. Names the snapshot folder and the state entry.
- `source`: the importer key (default: `name`). It must be an importer that writes to the store.
- `every_hours`: minimum hours between successful runs (default 24).
- `files`: `from` is copied to `<data-dir>/refresh/<name>/<as>` (`as` defaults to the file name). A SQLite file is
  copied with the SQLite backup API from a read-only connection (coherent with WAL), and `PRAGMA integrity_check`
  must pass on the copy. Any other file is copied as is.
- `trees`: a folder copied under `as` (`"."` for the snapshot root), only files with the listed `suffixes`
  (all files when omitted).
- `source_path`: what is passed as `--source-path`, relative to the snapshot folder. `"."` is the folder itself.
  Default: the file's `as` when the source has exactly one file and no trees, otherwise `"."`.
- `prepare`: optional command (a list, no shell) run first, 10 minute timeout. If it fails the source is skipped for
  that run and the reason is recorded.

A bad entry is left out and listed under `problems` in the status; the other sources still run.

## Running

- A background thread starts with the app (off with `MOPPLE_SOURCES_REFRESH=0`). It waits two minutes after startup,
  then wakes every five minutes and runs what is due: `every_hours` since the last successful run. A source whose last
  run failed is tried again after 30 minutes, or sooner if it is due sooner.
- Each importer runs as a subprocess of the same interpreter with a one hour timeout. One failing source never stops
  the others.
- Only one refresh runs at a time: a lock in the process plus `<data-dir>/refresh.lock` (pid and time), which is
  ignored once it is three hours old.

## State

`<data-dir>/refresh-state.json`:

```json
{"version": 1, "sources": {"hypatia": {
  "last_ok": "2026-12-09T10:00:00Z",
  "last_run": {"started": "...", "finished": "...", "seconds": 4.2, "exit_code": 0, "ok": true,
               "error": "", "stage": "import", "summary": {"complete": true, "created": 12}}}}}
```

`stage` is where the run ended: `prepare`, `snapshot` or `import`. `skipped` is true when `prepare` failed.
`summary` is the importer's JSON report cut down to scalars, small flat objects and list lengths. `error` is the
tail of stderr (or stdout) of a failed run.

## Routes and tool

- `GET /api/refresh`: the plan without paths, the state of each source, `due`, `running`, and the background thread.
- `POST /api/refresh/run` with `{"only": ["name"], "force": false}`: starts a run in the background and answers at
  once. `only` limits it to named sources (an unknown name is a 400); `force` ignores `every_hours`.
- Agent tool `mopple_sources_refresh` with `action` `status` or `run`, plus `only` and `force` for `run`.

## The brain source (`faustus-brain`)

The brain importer reconciles a later snapshot of the same brain with what the destination already holds. It reads
the destination's brain rows read-only (items, edges and facts under the `hoard://faustus/` note, base, canvas,
vault-trash-file, entity and brain-record URIs) and compares them with the snapshot:

- added: a note, file, entity, archived row, edge or fact the destination does not have is written.
- changed: an item whose kind, title, text, metadata, scope or source differs is written again under the same URI.
  The valid time is kept and the Store records the new transaction time (`recorded_from`). An edge whose label,
  source or interval differs is rewritten (a closed edge is reopened). A fact projection that differs supersedes
  its old row and asserts the new one.
- removed: nothing is deleted. An edge the snapshot no longer has gets `valid_to` set to the time of the run, a
  fact projection is superseded, and an item is silenced. An item that comes back is restored.

URIs are the same as in the first load, so nothing already imported is duplicated. Applying the same snapshot again
writes nothing, and a stopped run is resumed by running it again. With a destination, a dry run
(`run(source, store, dry_run=True)`) reports the same counts without writing; the command line has no destination
in a dry run, so there it prints only the counts-only plan.

The report keeps the counts-only plan fields and adds `changes` (totals: `added`, `changed`, `removed`,
`unchanged`, plus `silenced`, `restored`, `replaced` and `reasserted` when they occur), `reconcile` (the same by
category), `expected`, `accepted` and `remaining` (writes by category) and `passes`. A Store retires every
overlapping fact row with the same value when one is superseded, so the importer re-asserts the projections that
share it and compares again after writing, up to three passes; `differences.unsettled_after_passes` is set if the
destination still differs.

## The Faustus document index (`faustus-documents`)

Faustus keeps the documents it indexes for retrieval in its vector store (Chroma): one record per chunk with its
text and metadata, often once per embedding lane (`odysseus_rag`, `odysseus_rag_fastembed`, `odysseus_rag_custom`).
The importer reads one of these from the snapshot folder:

- `chroma/chroma.sqlite3`: a SQLite backup of a Chroma persistence directory;
- `chroma/export.json`: the same records read through the Chroma HTTP API (`{"format": "chroma-export",
  "version": 1, "collections": [{"name", "id", "database_id", "records": [{"id", "document", "metadata"}]}]}`).

Lane copies of a chunk are merged (copies that disagree are left out and counted), and chunks are grouped into one
document per Chroma database, owner and `source` (a chunk without a source is a document of its own). Each document
is written with `add_document`: the chunks keep their `locator` (or `chunk:<id>`), and the origin keeps every chunk's
id and metadata, the lanes and the projects. Vectors are not imported; the Store embeds the chunks itself.

Identities are the ones Faustus's shadow comparison computes from a search result:

- URI `hoard://faustus/document/rag-<sha256 of [database id, owner, source]>` (canonical JSON; the source is
  `["source-less", <chunk id>]` for a chunk without one);
- scope `{"sphere": "personal", "project": null, "world": "faustus-owner-<sha256 of owner>"}`
  (`faustus-owner-unassigned` without an owner).

A later snapshot is reconciled with the destination's documents under that URI prefix: new ones are added, a
document whose revision or scope differs is written again (the Store replaces its chunks), one the snapshot no longer
has is silenced, and a silenced one that comes back is restored. The same snapshot applied twice writes nothing. A
snapshot without either file writes nothing and silences nothing (`skipped` in the report), so an index that is
unreachable for a while does not hide what was imported. The `faustus-memory` importer no longer writes these
documents; it only checks the memory vector ids.

The report holds counts only: `source` (format, records per lane, databases, worlds), `expected` (documents,
chunks), `source_differences`, `changes` (`added`, `changed`, `removed`, `restored`, `unchanged`), `accepted`,
`unsettled` (writes still needed after the run) and `complete`.

## Limits

- Whole snapshots are read each time. Deletions in a source are not propagated unless that importer handles them
  (`faustus-brain` and `faustus-documents` do).
- An item has one current row in the Store: a changed note replaces the previous text, which is not kept.
- A source on another machine needs a `prepare` command that brings its files to a path the plan can read.
- The snapshot is taken from files on this computer; a source that is mid-write is copied at a consistent point only
  if it is SQLite. Other files are copied as they are.