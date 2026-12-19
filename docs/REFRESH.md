# Refreshing the imported sources

## Darwin workspace

When Darwin binds its workspace to this store, the Darwin refresh reads the
committed rows in `mopple.db` directly. Keep the existing refresh entry. Its
prepare command and file copy are skipped while the binding is active. The
search index still includes only the selected knowledge tables and metadata.
An index pass records the revision only if the workspace stayed unchanged.
A manual refresh can bring the index up to date between scheduled runs.
Imports from the previous local snapshot are refused while the workspace exists.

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
- `apps`: optional, the apps whose items this source holds, among those its importer writes (below). Use it for an
  importer that reads one of several apps when the source holds only some of them.

Each importer declares in the registry (`Importer.apps`, `mopple_hoard/migrate/__init__.py`) the apps whose items it
writes, that is the `<app>` of the `hoard://<app>/...` URIs it creates (their `origin_app`). It is not the importer's
name: `hub` writes `agora`, `data-files-photos` writes `nightingale`, `atlas` and `daguerre`, `documents` writes
`kafka`, `coase` or `cicero`, `personal` writes `people` and `dorian`, `vitruvius` writes `vitruvius` and `babel`,
`writer-library` writes `borges`, `scheherazade` and `writer`, `agents` writes `agents`, and the others write the app of
their name.

A bad entry is left out and listed under `problems` in the status; the other sources still run.

## People and Dorian

Each scheduled `personal` source represents a complete SQLite snapshot of one application.
Use one source per application. The refresh runner supplies `--sync-personal` to reconcile
previously imported items, links and assertions in one transaction. A manual import without
that flag still checks for a frozen snapshot. Once an application has synchronized,
frozen writes for that application are refused. Both modes report conflicts as failures.

The first refresh adopts the original import receipts. The store keeps the row identifiers,
timestamps and digests needed to distinguish subsequent imports from unrelated writes.
Missing items are hidden, obsolete links expire and old assertions leave the current view.
Manual silences are preserved. Historical data is retained. A conflicting external write or deletion
aborts the refresh and leaves the previous snapshot in place.

## Writer library

A configured `writer-library` source represents a complete library. Use a single source per library instance.
Changes to the configured `borges-hoard.db` or its SQLite WAL make the source due on the next background tick.
When Writer sends a different document fingerprint, `mopple_library_search` reports `ready: false` and requests
the due refresh in the background. The reader can serve the query locally while it catches up.

The refresh runner uses `--sync-library` to reconcile the imported folder and saved-page collections. It keeps
the original document URIs and passage locators. A removed source expires in recall after a successful refresh.
A later import can make it current again. Manual silences survive. Regular one-time imports still flag changed
content as a conflict. The background vector worker indexes new passages with the configured model.

`mopple_library_search` takes `query`, optional `mode` (hybrid, bm25 or dense), `limit`, `collection_id`, `source`
(folder or links), `since`, `until` and `expected_digest`. The digest is SHA-256 over the UTF-8 lines
`id:collection_id:hash:chunks` ordered by numeric document ID and joined by LF without a final newline.
Each hit gives the original document ID, chunk ID, score and SHA-256 of the chunk text. Search stays within
the personal library. Chats and fiction worlds are outside this index.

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
  "apps": ["hypatia"],
  "last_ok": "2026-12-09T10:00:00Z",
  "last_run": {"started": "...", "finished": "...", "seconds": 4.2, "exit_code": 0, "ok": true,
               "error": "", "stage": "import", "summary": {"complete": true, "created": 12}}}}}
```

`stage` is where the run ended: `prepare`, `snapshot` or `import`. `skipped` is true when `prepare` failed.
`summary` is the importer's JSON report cut down to scalars, small flat objects and list lengths. `error` is the
tail of stderr (or stdout) of a failed run. An importer whose report says `status: conflict` or `status: partial`
exits with code 1, so such a run is not `ok` and is retried after 30 minutes like any other failure.
`published` says whether the status item below was written (`publish_error` holds the exception class if not).
`apps` names the apps whose items the source writes: the plan's `apps` when given, else the one app the importer's
report named as `source_app` (when it is one the importer declares; `documents` reports it), else every app the
importer declares. The last reported one is kept as `reported_app`, so a failed run, which has no report, keeps it. Every
refresh writes it for each source of the plan already in the state, due or not, so a state from before this field
gets it on the next wake; it never holds error text or paths. The status (`GET /api/refresh`) lists it per source.
Recall's `freshness` reads it to match imports to apps (docs/STORE.md).

## Status items in the store

The state file is private to the instance. For other apps, every run of a source also writes one item in the store
itself, rewritten in place on each run (no idempotency receipt, no history beyond the item's transaction time):

- URI `hoard://mopple/refresh/<name>`, kind `refresh-status`, scope `{"sphere": "personal"}`, title
  `Refresh status: <name>`, empty text, written by `mopple`.
- `meta`: `source` (the name), `started_at`, `finished_at` (`YYYY-MM-DDTHH:MM:SSZ`, UTC), `seconds`, `ok`, `status`
  (the importer's own `status` when it reports one, otherwise `complete`, `failed` or `skipped`), `stage`,
  `exit_code`, `last_ok` (finish time of the last successful run, or null) and `counts`.
- `counts`: numbers only, as flat `group.key` entries taken from the importer's report: top-level `items`,
  `documents`, `chunks`, `writes`, `edge_requests`, and the numeric entries of `changes`, `expected`,
  `acknowledged`, `accepted`, `remaining`, `differences` and `target` (at most 40). No text from a source is copied.

Read it with `get_item("hoard://mopple/refresh/<name>", scope={"sphere": "personal"})`. A failure to write it never
fails the run.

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

## Darwin (`darwin`)

Darwin is reconciled like the brain: the destination's rows under the URI kinds this importer owns
(`hoard://darwin/<kind>/` for every table kind, `document/capture-*` and the snapshot receipt
`hoard://darwin/migration/knowledge-v1`) are read read-only and compared with the snapshot. Items and capture
documents that are new or differ (title, text, metadata, source, valid time, chunk text) are written again under the
same URI; edges are added, rewritten or reopened; a `darwin.<field>` fact whose value changed is asserted as ratified
from the time of the run (the old value stays valid until then); what the source no longer has is silenced (items,
documents), closed (edges get `valid_to`) or superseded from the time of the run (facts). An item that comes back is
restored. Rows under `hoard://darwin/` of any other kind, or written by another app, are left alone. After writing it
compares again (up to two passes). The receipt only records the snapshot digest; a changed snapshot is no longer a
`conflict`.

Ordering fields for readers:

- a source item (`hoard://darwin/source/<id>`) keeps `valid_from` = `first_seen` (its validity) and carries
  `meta.first_seen` and `meta.last_seen` as fixed-width ISO-8601 UTC (`2026-12-09T10:00:00.000000+00:00`), which sort
  as text; Darwin lists sources by `last_seen`, so a re-scan that moves `last_seen` rewrites the item;
- a capture item carries `meta.source_ids` (sorted Darwin source ids: the primary one plus every association row)
  and `meta.source_uris` (the matching `hoard://darwin/source/<id>`), so captures can be grouped by source without
  asking Darwin.

The report keeps the counts-only plan and adds `status` (`dry_run`, `complete` or `partial`), `changes` (totals:
`added`, `changed`, `removed`, `restored`, `unchanged`), `reconcile` (the same by table, `documents`, `snapshot` and
`edges:<table>`), `expected` and `acknowledged` (writes by category), `passes` and `differences`
(`unresolved_links`, `unsettled`, `removed_edges_not_yet_valid`, `facts_already_retired`).

## Agent knowledge (`agents`)

The snapshot is prepared outside the repo by `pull-agents.ps1` (the entry's `prepare`), which copies only the
selected files of the agents workspace to a folder the entry's tree then copies: the agents' memory `MEMORY.md`, the
protocols (`AGENTS.md`, `CRITERIOS.md`, `Agents/{cursor,faustus-agora,gemini-agora}/AGENTS.md`) and the reviewed
Markdown listed in its selection file, with `agents-migration.json` (path, SHA-256 of the copied bytes, scope). The
script reads each file until it is stable, builds the snapshot aside, refuses it if it holds credentials, keys,
tokens, configuration, session histories, anything not on the list or secret-like text, and only then swaps it in.

```json
{"name": "agents", "source": "agents", "every_hours": 12,
 "trees": [{"from": "<snapshot folder>/agents", "as": ".", "suffixes": [".md", ".json"]}],
 "source_path": ".",
 "prepare": ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             "E:\\Development\\IA\\HoardData\\mopple-refresh\\pull-agents.ps1"]}
```

The importer reconciles: the destination's rows under `hoard://agents/note/` and `hoard://agents/document/` written
by `codex` or `agents` and carrying the importer's citation (`path`, `sha256`, `disposition`) are compared with the
snapshot. New entries are added; an entry whose text, title, metadata, citation, scope or writer differs is written
again under the same URI; an entry the snapshot no longer has is silenced; a silenced entry that comes back is
restored. A memory section that did not change keeps the file digest of the version it was written from, so an edit
elsewhere in the memory rewrites only the sections whose text or line range moved (an append adds only the new
sections). The same snapshot applied twice writes nothing.

Retirement is narrow on purpose:

- a fixed file that is missing or empty keeps its entries (counted as `kept`), so a failed copy never hides memory;
- a fixed file that is present retires its sections past its new end;
- without `agents-migration.json` the library is left alone; with it, a document no longer listed is silenced
  (`{"files": []}` retires them all).

Scopes: the memory and the protocols are general agent knowledge, `{"sphere": "personal"}` with no project and no
world. A selected document carries the scope of its selection; the selection script gives a document under
`Research/<folder>/` the project `<folder>`. Rows written by agents through `mopple_remember` (their own URIs, see
`docs/AGENT_MEMORY.md`) are never touched.

The report keeps the counts-only plan (`files`, `items`, `chunks`, `empty`, `missing`, `selection_manifest`,
`scopes`: `personal_general`, `with_project`, `other`) and adds `changes` (`added`, `changed`, `removed`, `restored`,
`unchanged`, `kept`), `writes`, `accepted`, `error` (exception class only), `unsettled`, `complete` and `status`
(`dry_run`, `complete` or `partial`).

## Links (`links`)

Links lists everything by the date a link was saved. The link item, its highlights, the article document, the digest
item and the digest document all carry `meta.link_id` and `meta.saved_at` (fixed-width ISO-8601 UTC, sortable as
text); the article document adds `meta.document = "article"` and `meta.fetched_at`, the digest item and document
`meta.finished_at` (and the document `meta.document = "digest"`). `add_document` keeps no metadata, so the importer
writes it on the document item right after the document; a document whose metadata is missing is rewritten.

Metadata holds short fields to filter and sort by, never a second copy of a text (`migrate/_meta.py`: no string
longer than `MAX_META_TEXT`, 300 characters, at any depth). The link item keeps `site`, `byline`, `lang`,
`word_count`, `kind`, `tags`, `link_id`, `saved_at` and a short `excerpt`; its article, description and notes are its
text and the article's fragments. A highlight keeps `link_id` and `saved_at` (its text and note are its item text).
The digest keeps the job (`link_digest`), the media's fields without `transcript_text`, the frame and visual
references without their text, the model without long strings, the names of its `layers` and `counts` of segments,
sounds, frames and visuals: the transcript, segments, sounds, screen text and layers are the digest document's
fragments. Items written before this rule (the article in `meta.content_text`, the layers' text in `meta.layers`)
get a new fingerprint, so the next refresh rewrites them under the same URI (`changed`).

Fragment locators. Only the article and the transcript are the source's own text; every other fragment has an
unambiguous prefix (`links.locator_class` classifies them, and the plan reports `locators` by class):

| class | locator | content |
| --- | --- | --- |
| `article` | `p-<16 hex>-<n>` | paragraph `n` of the article version |
| `transcript` | `s<n>`, `transcript` | transcript segment `n`, or the whole transcript when there are no segments |
| `layer` | `layer:<name>` | generated digest view (`card`, `index`, `visual`, `sound`, `transcript`) |
| `sound` | `a<n>` | sound event `n` (label and detail) |
| `screen_text` | `v<n>` | on-screen text and caption of visual `n` |
| `fold` | `fold:<lang>` | generated fold of the current article version |
| `translation` | `translation:<lang>:p-<16 hex>-<n>` | translation of an article paragraph |

## Papers, dossiers and slide sources (`documents`: Kafka, Coase, Cicero)

Every item carries four first-level metadata keys, always present (null when the app has no value): `issuer`,
`state` (Kafka: `ok`, `review`, `archived`...), `kind` (Kafka document kind, Coase source category or `case`, Cicero
source kind) and `year` (from the issue date, period start or creation time; Coase from published/retrieved/created;
Cicero from creation). The issuer (Kafka issuer, Coase source provider) is also the item's own text, so a search at
document granularity finds the document by issuer; the pages stay the fragments. A document whose state, metadata or
any other field changed is written again on the next refresh (archiving and restoring included).

## Limits

- Whole snapshots are read each time. Deletions in a source are not propagated unless that importer handles them
  (including `personal`, `faustus-brain`, `faustus-documents`, `darwin` and `agents`).
- An item has one current row in the Store: a changed note replaces the previous text, which is not kept.
- A source on another machine needs a `prepare` command that brings its files to a path the plan can read.
- The snapshot is taken from files on this computer; a source that is mid-write is copied at a consistent point only
  if it is SQLite. Other files are copied as they are.
