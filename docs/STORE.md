# Store contract

`mopple_hoard.store.open_store(data_dir, *, embedder=None) -> Store` opens and migrates
`<data_dir>/mopple.db`. A Store can be shared across threads and holds no connection between calls.
`embedder` is an optional provider object. It implements
`embed_texts(texts, *, kind="document") -> {ok, model, dim, vectors}` and
`embed_query(text) -> {ok, model, dim, vector}`. Batch size is at most 64.

## Ámbitos de lectura

Biblioteca, Novedades y la ficha abierta por URI consultan todos los ámbitos inicialmente. El selector permite elegir una esfera, un proyecto y un mundo. Cada resultado indica el ámbito en el que se guardó.

| Consulta | Argumentos |
| --- | --- |
| Todos los elementos visibles | `{"scope_mode":"all"}` |
| Todos los proyectos y mundos de una esfera | `{"scope_mode":"sphere","scope":{"sphere":"work"}}` |
| Todos los mundos de un proyecto | `{"scope_mode":"project","scope":{"sphere":"work","project":"demo"}}` |
| Ámbito exacto | `{"scope":{"sphere":"work","project":"demo","world":null}}` |

Los modos se aplican a `recall`, `recent`, `get_item`, `get_many` e `item_page`. Las herramientas `mopple_recall`, `mopple_recent` y `mopple_get` aceptan los mismos argumentos. El catálogo `mopple_scopes` o `GET /api/store/scopes` devuelve `scopes`, una lista de combinaciones de `sphere`, `project` y `world` con su `count` de elementos visibles. Las lecturas sin modo conservan su coincidencia exacta y la ficha HTTP puede deducir el ámbito al recibir únicamente la URI.

Las actas nativas heredan la esfera y el proyecto de su sesión cuando existen esas columnas. El formato curado admite `meeting_minutes`. Si un acta figura en ambas fuentes, se importa una sola vez con la versión curada.

## Python API

```python
s.put_item(uri, kind, title, text="", scope=None, source=None, valid_from=None, meta=None,
           *, valid_to=None, by_app=None, idempotency_key=None) -> dict
s.scopes() -> list[dict]
s.get_item(uri, *, scope=None, scope_mode=None, as_of=None, include_silenced=False) -> dict | None
s.silence(uri, *, scope=None, by_app=None, idempotency_key=None, owner_app=None) -> dict | None
s.restore(uri, *, scope=None, by_app=None, idempotency_key=None, owner_app=None) -> dict | None
s.link(from_uri, to_uri, rel, from_label="", to_label="", by_app="",
       *, scope=None, source=None, valid_from=None, valid_to=None, idempotency_key=None) -> dict
s.around(uri, depth=1, *, scope=None, as_of=None) -> dict
s.put_fact(entity_uri, attribute, value, valid_from=None, valid_to=None, evidence=None, state="proposed",
           *, scope=None, source=None, by_app=None, idempotency_key=None) -> dict
s.facts(entity_uri, as_of=None, believed_at=None, *, scope=None, states=None) -> list[dict]
s.add_document(uri, title, origin, chunks, scope=None,
               *, valid_from=None, valid_to=None, by_app=None, idempotency_key=None) -> dict
s.recall(query, scope=None, kinds=None, as_of=None, limit=10, *, source_app=None,
         granularity="document", per_document=2, match=None, order=None, offset=None, **search_options) -> list[dict]
s.recall_details(query, scope=None, kinds=None, as_of=None, limit=10, *, source_app=None,
                 granularity="document", per_document=2, match=None, order=None, offset=None,
                 prefix=None, with_title=None, meta=None, locator_prefix=None, locator_prefix_not=None,
                 order_by=None, freshness=None) -> dict
s.substring_index_status() -> dict
s.build_substring_index(*, wait=True) -> dict
s.log_usage(actor, uri, action, context=None, *, source=None, by_app=None, idempotency_key=None) -> dict
```

- URIs are canonicalized using the family artifact format `hoard://<app>/<kind>/<id>`. Scope matches the exact
  triple `{sphere, project, world}`, defaulting to `{sphere: "personal", project: null, world: null}`. Spheres
  are `personal`, `work` and `freelance`. Reads and visibility changes use this default. A fact write with
  omitted scope inherits its entity's scope if registered. A link written with omitted scope inherits from its
  known endpoints when they agree or only one is registered. Edges between registered items in different
  scopes are rejected. An unregistered endpoint is represented by its URI and optional label in `around`.
- Rows include `uri`, `by_app`, `source`, `created_at`, `recorded_from`, `valid_from` and `valid_to`.
  Source accepts a JSON value, with the originating URI as the default. Item dictionaries include `kind`,
  `title`, `text`, `scope`, `meta` and `silenced_at`. An item's URI identifies one scope at a time.
  Silencing hides an item from item reads, facts, graph traversal and recall. `silence` and `restore` act on the
  item only in the scope given (the default one when omitted), with one exception: with no `scope` and an
  `owner_app` equal to the item's `origin_app` (the app of its URI), they act in the item's own scope. The
  `mopple_silence` and `mopple_restore` tools pass as `owner_app` the app the hub names as the caller of the
  shared call route (`caller`, from the token the app called the hub with), never `by_app`, which the caller
  writes itself; the family client sends no scope with these two writes. An item of another app, or a call with
  no caller, still needs the item's scope, and the answer is the same as for a URI that does not exist. A URI
  names one row, so it cannot be ambiguous between scopes. Rewriting the item or its document
  preserves silence and retains the current scope when scope is omitted. `around` returns `{nodes, edges}`, and includes the visible anchor at depth 0.
  `delete_item` (`POST /api/store/delete`, tool `mopple_delete`) removes an item for good, with the same scope and
  `owner_app` rules as `silence`: its vectors, document, chunks, facts, edges and usage rows go with it, and the
  full-text rows follow through their triggers; revision links stay as the record of derivations. A visible item is
  refused unless `force` is true. It answers `{uri, deleted, was_silenced, origin_app, removed, deleted_at}`, or
  404 / `not_found` when no item matches. It exists for the owner and for clearing test data.
- Valid and recorded intervals are half-open. Dates and ISO 8601 timestamps normalize to UTC. A date denotes
  midnight, and timestamps with no offset use UTC. Omitted read times mean the current valid time and current
  recorded view. Item, link and document updates retain their original valid start when omitted.
- A proposal leaves existing ratifications intact. Ratification replaces competing ratified values for the same
  entity, attribute and scope over just its valid interval and promotes matching proposals in that interval.
  Unaffected valid intervals stay in force. An explicit `superseded` write retires only overlapping slices of
  matching assertions and returns the first retired slice. A request without an overlap raises `ValueError`.
  `believed_at` reconstructs the recorded view before or after a change. `facts` defaults to
  `proposed` and `ratified`. Pass `states=["superseded"]` to see retired slices. Fact values and evidence
  accept JSON. A fact result includes `entity_uri`, `attribute`, `value`, `evidence`, `state`,
  `scope`, `recorded_to` and `supersedes` alongside provenance and valid times.
- `add_document` indexes a document item and a complete list of chunks. Each chunk has a unique string
  `locator` and string `text`. `origin` is citation data and is never opened. The result includes its
  `revision`, `origin` and `chunk_count`. A new revision replaces indexed fragments atomically.
- Recall returns one hit per item with `uri, kind, title, snippet, score, source, by_app, locator, why`.
  `locator` identifies the best matching chunk when applicable. `source_app` filters by the app in the
  item's URI. Hybrid recall fuses FTS5, cosine search within the matching model and dimension, and visible
  one-hop neighbors of direct matches. `why` contains `mode`, `vector_status` and the signals that
  contributed to the hit. Graph signals include the seed URI and relation. When vectors are unavailable,
  lexical search supplies the hits and reports why. `recall_details` returns `{hits, mode, vector_status}`
  so the caller can report the mode for zero hits too.
- Write retries can supply `idempotency_key`. The same writer and key replay the original result, with
  comparison of operation and normalized arguments. Reusing the key for a different request raises
  `IdempotencyConflict`. The receipt and mutation commit together.

### Purga de recibos de escritura

Cuando haya vencido el plazo de reintento de los productores de todos los recibos anteriores a una fecha,
ejecuta la orden explícita sobre el fichero del almacén que quieras mantener.

```console
python -m mopple_hoard.store.purge_outbox --database mopple.db --before 2026-01-01
```

La orden imprime el número de recibos borrados. La fecha se interpreta en UTC si se omite la zona horaria.
Se conservan los recibos de la fecha indicada y los posteriores. Si un productor reutiliza una clave ya
purgada, el almacén tramita la solicitud como una escritura nueva. SQLite puede reutilizar las páginas libres
para escrituras posteriores.

## Recall order

`recall` fuses text, meaning and graph neighbours by reciprocal rank and then:

- drops a hit found only by meaning unless its similarity is at least 0.15 and 35 % of the best one (`pruned` says how many);
- multiplies each score by `1 + 0.3 * (trust - 0.5)`, where trust is `(helpful + 2) / (helpful + unhelpful + 4)` from the
  `helpful` and `unhelpful` entries of `log_usage` (the tool `mopple_feedback` writes them);
- multiplies by an age factor that goes from 1 for an item of today towards 0.9, with a one-year half-life.

Every hit carries `why.trust` and `why.weight`.

## Passage recall

`granularity="passage"` (store, `POST /api/store/recall` and the tool `mopple_recall`) ranks passages instead of
documents. A passage is a fragment, or an item that has no fragments; a document with fragments is reached only
through them, so a match on its title alone does not list it.

- Candidates are the best fragments by `bm25` over `chunks_fts` (and items without fragments over `items_fts`)
  and the nearest fragment vectors, fused by reciprocal rank. The graph signal is not used.
- Scope, kinds, valid time and `source_app` filter as in document recall; the same pruning of hits found only by
  weak meaning applies, and each passage is weighted by the trust and age of its document.
- At most `per_document` passages (default 2, 1 to 20 over HTTP and the tool) of one document are listed.
- Passages whose text is identical once whitespace is collapsed are one hit, placed where the best of them
  ranks; it cites the best one whose document is still under the cap, and `also_in` lists the other documents
  as `{uri, title, chunk_uri, locator}`.
- Each hit has the fields of document recall plus `chunk_uri` (null for an item without fragments) and
  `also_in`; `recall_details` adds `granularity: "passage"`. `granularity="document"`, the default, returns
  exactly what it did before.

## Paged recall: match, order, offset

Apps that serve their own search box from Mopple need a search-engine answer: every word required, newest first,
pages, and nothing when no text matches. `recall_details` (store), `POST /api/store/recall` and the tool
`mopple_recall` take three optional arguments for that:

| Argument | Values | Default |
|---|---|---|
| `match` | `"any"`, `"all"`, `"text"` | `"any"` |
| `order` | `"relevance"`, `"recent"` | `"relevance"` |
| `offset` | integer >= 0 | `0` |

When none of the three is given (or all are `null`), recall answers exactly as before, without the new fields. When
any of them is given, the answer is the paged one, for both granularities and with every filter (scope, kinds,
`as_of`, `source_app`, `per_document`); it adds `match`, `order`, `offset`, `total` (number of hits in the whole
list) and `has_more` (`offset + len(hits) < total`). `limit: 0` gives the count alone. A wrong value raises
`ValueError` in the store and answers 422 over HTTP and from the tool.

The list. Every paged answer cuts one list that depends on the query and the filters, never on `limit` or `offset`:

1. The head: the hybrid ranking of the classic recall (words, meaning, graph links; pruning of weak hits found only
   by meaning; trust and age weights), computed with a fixed depth of 400 candidates per signal (the window the
   classic recall uses for `limit` 100) and ordered by score.
2. The tail: every other item (or passage) whose text matches, in the order of the text index (bm25 rank, then uri;
   for passages, the passage key). Hits of the tail carry `score: 0.0`.

`offset` and `limit` slice that list, so consecutive pages neither overlap nor leave gaps, ties included. The order
of the head depends on the age weight, which is measured against `as_of` (now when omitted): to page with exactly
the same order, pass the same `as_of` on every page.

`match`:

- `any`: the words of the query are OR'ed, as in the classic recall. The list holds every item whose text matches
  plus the hits of the head found only by meaning or by a link that the classic pruning keeps.
- `all`: every content word of the query must appear in the item's own title or text, or inside one single fragment
  of a document (a document whose words are spread across fragments, or between its title and a fragment, does not
  match). In the text index this is an AND query. Meaning and links only reorder the head: they never add a hit.
- `text`: at least one content word must appear (OR over the content words). Meaning and links only reorder.

A content word is a word of the query, as the text index splits it (runs of letters and digits), that is not in a
short internal list of common English and Spanish words (`_paged.STOPWORDS`: articles, pronouns, prepositions,
conjunctions and auxiliaries such as `the, of, and, is, de, la, que, el, los, y, para, con`), compared without case
or accents. A query made only of such words keeps them all (`"de la"` with `all` needs both). The list is used only
by `all` and `text`; `any` keeps every word, as before. The text index folds case and accents, so `cancion` finds
`Canción`. With `all` or `text` and no matching word the answer is empty with `total: 0`.

`order`:

- `relevance`: head, then tail.
- `recent`: the same set of hits, by `valid_from` from newest to oldest, ties by uri (passages: by uri, then the
  fragment's place in its document). With `all` and `text` no query vector is computed for it.

`total`: the exact length of the list. For `all` and `text` that is exactly the number of items (or passages,
after the per-document cap and the folding of identical passages, applied over the whole list) whose text matches.
For `any` it is exact for the list that can be paged, which counts every text match but only the hits found by
meaning or links in the head; it is not a count of everything somewhat similar in meaning.

Passages: the cap of `per_document` passages per document and the folding of identical passages into one hit
(`also_in`) apply over the whole list, so a document never appears more than `per_document` times across pages.

Cost. An exact `total` means reading every match once per query (its uri, rank and date, not its text); the
classic recall already ranks every match by `bm25`, so a paged answer costs that plus the count:

- Documents: the matches are read without joining each fragment to its document (each document is checked against
  the filter once), and a candidate's text is tested in one pass over the matches (`+rowid IN (...)`), never once
  per row, which costs milliseconds per row for a common word.
- Passages: folding needs the folded text of every matching passage. Its key (a 16-byte hash of the folded text) is
  kept in memory per database, under the fragment uri (a fragment is never rewritten) or the item uri and
  `recorded_from` (a rewrite changes it), up to 300,000 keys; only texts not seen before are read. Without repeated
  texts the count is computed per document and only the start of the list is put in order.

`python -m mopple_hoard.store.bench record DATA_DIR OUT.json --queries Q.txt --vectors V.json --paged` times every
`match` and `order` on the first and second page. On a synthetic store of 95,000 items and 52,000 fragments (random
words; 10 queries from one rare word to four very common ones, with and without a `kinds` filter; a machine shared
with other work), `limit` 100, in seconds (p50 / p95; the classic recall in the same run: documents 0.29 / 0.42,
passages 0.34 / 0.46):

| | any, relevance | any, recent | all, relevance | all, recent | text, relevance | text, recent |
|---|---|---|---|---|---|---|
| documents | 0.50 / 0.69 | 0.56 / 0.75 | 0.18 / 0.54 | 0.02 / 0.23 | 0.43 / 0.61 | 0.19 / 0.29 |
| passages | 0.73 / 1.18 | 0.80 / 1.26 | 0.20 / 0.91 | 0.03 / 0.61 | 0.65 / 1.11 | 0.40 / 0.87 |

The slow cases are queries that match a third or more of the store (`"tema examen"` with `text`: 49,000 documents,
51,000 passages): ranking and counting all of them is the cost. A query of rarer words answers in 0.05 to 0.15 s.

## Paged recall: search options

More optional arguments of `recall_details`, `POST /api/store/recall` and `mopple_recall`. Naming any of them
(except `freshness`) gives the paged answer; none changes an answer that does not name it. A wrong value raises
`ValueError` in the store and answers 422 over HTTP and from the tool (`invalid_arguments` when the tool's schema
lets the value through and the store refuses it).

| Argument | Values | Meaning |
|---|---|---|
| `match` | also `"phrase"`, `"substring"` | see below |
| `prefix` | `true` / `false` | with `all`, `text`, `phrase`: each word also matches the start of a longer token (`word*`) |
| `with_title` | `true` / `false` | with `all`, `phrase`, `substring`: a document's title counts as part of each fragment |
| `meta` | `{key: value \| [values]}` | equality on top-level keys of the item's `meta` |
| `locator_prefix` | list of strings | only fragments whose locator starts with one of them |
| `locator_prefix_not` | list of strings | fragments whose locator starts with one of them are left out |
| `order_by` | `"valid_from"`, `"recorded_from"`, `"meta.<key>"` | with `order: "recent"` only |
| `freshness` | `true` / `false` | add or leave out the `freshness` block |

`match: "phrase"`: every word of the query (common words included, repeated words kept, in order) one after the
other within one field of an item (title or text) or one fragment: an FTS5 phrase. `"light harbour"` does not
find `harbour light`.

`prefix: true`: `"factura"` finds `facturas`. With `phrase`, every word of the phrase is a prefix
(`"harb lig"` finds `harbour light`). With `any` or `substring` it is refused. Words shorter than three characters
are matched whole: a short prefix stands for thousands of words that the index merges one by one (eight
two-character prefixes took 75 s on the synthetic store). `terms.prefixed` lists the words used as prefixes.

`match: "substring"`: every content word of three characters or more appears inside a token, in the item's title
or text or within one fragment (`agent` finds `multiagent`; case and accents do not count). Words shorter than
three characters are left out and listed in `terms.too_short`; a query that has only such words is refused
(`ValueError`, 422): a trigram index cannot find them. It reads two FTS5 trigram indexes (`items_tri`,
`chunks_tri`) that are **built the first time someone asks for a substring**, not when the store opens:

- The first such call starts the build in a thread of its own and answers `SubstringIndexNotReady` (HTTP 503 with
  `Retry-After: 5` and `detail.substring_index`; the tool answers `not_available`). Later calls answer the same
  until the build is `ready`.
- `GET /api/store/substring_index` (`s.substring_index_status()`) tells `state` (`absent`, `building`, `ready`,
  `failed`), `rows_done`, `rows_total`, `started_at`, `finished_at` and `seconds`. `POST` to the same path starts
  the build without a search; `s.build_substring_index()` builds it in the calling thread.
- The build writes in batches of 2,000 rows, so a writer waits at most one batch; from its first step, triggers
  keep both indexes in step with every later write. A build cut short goes on where it was when asked again.
- Cost, measured on the synthetic store described below (95,000 items, 52,000 fragments, 59 MB of text):
  22 s to build (on a machine shared with other work) and 258 MB more on disk (524 MB to 782 MB, +49 %). The
  real store holds 45 MB of text (10 MB in items, 35 MB in fragments), so its index should cost
  about three quarters of that. Each later write of an item or fragment also writes its trigrams.

`with_title: true`: for each document whose title holds some of the words (or the phrase), the words each of its
fragments holds are read (one text index query per word); a fragment that holds, with the title, all of them
counts as a match (every fragment, when the title holds them all). Those fragments have rank 0: in relevance
order they come after the fragments ranked by the text index. So `"guide rules"` finds the fragment `rules ...`
of the document `Harbour guide`. Notes and other items without fragments already search their title and text
together.

`meta`: each key must hold the value (or one of the values of a list); several keys must all match. Strings,
numbers and booleans are compared with their JSON type (`2021` does not match `"2021"`, `true` does not match
`1`). Keys are 1 to 64 letters, digits, spaces or `_ . : -`; at most 16 keys and 50 values per key. The filter
runs `json_extract` on the `meta` of every item it checks (the whole row is read, not the covering index), so it
costs about one row read per candidate; no index on `meta` exists.

`locator_prefix` / `locator_prefix_not`: compare the start of a fragment's locator (`"layer:"`, `"a#"`). With
`locator_prefix`, only those fragments count, so an item's own text (which has no locator) and hits found only by a
link are left out; a hit found by meaning whose cited fragment is left out is left out too. `locator_prefix_not`
only removes fragments. Both apply to the count, the ranking and the passage a document cites.

`order_by`: with `order: "recent"`, the date the list is sorted by, newest first, ties by uri (passages: then the
fragment's place). `meta.<key>` reads a top-level key holding an ISO date string; items without it (or with a value
that is not a string) come last. Naming `order_by` with `order: "relevance"` is refused.

`terms` (every paged answer): `{"used": [...], "dropped": [...], "too_short": [...]}`: the words looked for, the
common words left out (`all`, `text`, `substring`), and the words too short for `substring`.

`freshness` (every paged answer unless `freshness: false`; the classic answer only with `freshness: true`):
`{app: {"last_recorded": ..., "imports": [...]}}` for `source_app` when given, else for the apps of the hits on the
page. `last_recorded` is the newest `recorded_from` of the app's items in the scope asked (one lookup in the index
`items_origin_recorded`). `imports` comes from `refresh-state.json` next to the database, read as a file and never
through the refresh code: a source counts for the apps its `apps` list names (the apps whose items its importer
writes, which the refresh records; `hub` counts for `agora`, `data-files-photos` for `nightingale`, `atlas` and
`daguerre`). A source from a state written before that list falls back to its name: it counts for an app when its name
is the app's name or starts with it and a hyphen (`faustus-memory` for `faustus`). Each entry gives `importer`,
`last_ok`, `finished` and `ok`, never the error text or a path.

`limit`: the tool takes `0` (the count alone, with any paged option) up to `500` for paged answers; the classic
answer keeps its maximum of 100. The store and the HTTP route have no maximum.

Schema: `items_origin_recorded` and the table `text_indexes` (the state of the trigram index) are created when
missing every time a store opens (`_migrations.ENSURED`), outside the numbered migrations, which stay at 1 to 4. A
store that a development build marked with version 5 for this same schema is accepted and the mark removed.
Opening the store above, which creates `items_origin_recorded` on its 95,000 items, took 0.15 s.

Times (`python -m mopple_hoard.store.bench record DATA_DIR OUT.json --queries Q.txt --vectors V.json --options`,
same synthetic store and queries as above, `meta` written on every item, no filter, offset 0; p50 / p95 in seconds):

| option | order | documents, 100 | documents, 500 | passages, 100 | passages, 500 |
|---|---|---|---|---|---|
| `phrase` | relevance | 0.06 / 0.54 | 0.06 / 0.58 | 0.04 / 0.87 | 0.04 / 0.46 |
| `phrase` | recent | 0.01 / 0.25 | 0.01 / 0.27 | 0.01 / 0.36 | 0.00 / 0.44 |
| `all` + `prefix` | relevance | 0.24 / 0.72 | 0.28 / 0.74 | 0.23 / 1.24 | 0.23 / 1.21 |
| `all` + `prefix` | recent | 0.15 / 0.36 | 0.15 / 0.29 | 0.18 / 0.99 | 0.14 / 0.84 |
| `text` + `prefix` | relevance | 0.38 / 0.57 | 0.43 / 0.67 | 0.73 / 1.41 | 0.76 / 1.15 |
| `text` + `prefix` | recent | 0.18 / 0.37 | 0.21 / 0.35 | 0.41 / 0.79 | 0.37 / 0.68 |
| `substring` | relevance | 0.17 / 0.65 | 0.22 / 0.68 | 0.14 / 0.97 | 0.19 / 0.92 |
| `substring` | recent | 0.10 / 0.25 | 0.21 / 0.38 | 0.07 / 0.70 | 0.13 / 0.83 |
| `all` + `with_title` | relevance | 0.11 / 0.67 | 0.12 / 0.80 | 0.07 / 0.54 | 0.08 / 0.56 |
| `all` + `with_title` | recent | 0.04 / 0.35 | 0.07 / 0.51 | 0.03 / 0.54 | 0.03 / 0.46 |
| `text` + `meta` | relevance | 0.22 / 0.58 | 0.36 / 0.63 | 0.20 / 0.44 | 0.32 / 0.52 |
| `text` + `meta` | recent | 0.09 / 0.19 | 0.18 / 0.29 | 0.09 / 0.31 | 0.22 / 0.57 |
| `text` + `locator_prefix_not` | relevance | 0.21 / 0.48 | 0.40 / 0.61 | 0.19 / 0.61 | 0.33 / 0.66 |
| `text` + `locator_prefix_not` | recent | 0.08 / 0.25 | 0.21 / 0.33 | 0.11 / 0.44 | 0.25 / 0.53 |
| `text`, `order_by: recorded_from` | recent | 0.11 / 0.25 | 0.16 / 0.32 | 0.11 / 0.71 | 0.31 / 0.61 |
| `text`, `order_by: meta.last_seen` | recent | 0.08 / 0.29 | 0.25 / 0.49 | 0.14 / 0.65 | 0.27 / 0.97 |

Above 0.5 s at `limit` 100: every case whose query matches a third or more of the store (10,000 to 70,000 hits,
such as `"tema"` or `"de la"` with `text`), as with the options of the section above; and `prefix` with a prefix
that stands for many words: in this store `"w12"` is the start of 111 different words, and `"w12"`,
`"w5999 w17"` and `"examen de la w12 w400"` take 1 to 2 s. Pages of 500 cost little more than pages of 100:
documents and passages read the snippets of a prefix query once per batch of 500 rows (with one run per row they
took up to 6 s; for passages the p95 at `limit` 500 went from 4.2 to 5.1 s down to 0.7 to 1.2 s, with the same
answers in all 641 cases of `bench compare`).

## Recall: dates, several apps, facets and matched words

Four more optional arguments of `recall_details`, `POST /api/store/recall` and `mopple_recall`. None changes an
answer that does not name it, and `tests/store/test_recall_equivalence.py` still checks the classic answer whole.

| Argument | Values | Meaning |
|---|---|---|
| `dates` | `true` / `false` | `valid_from`, `valid_to` and `recorded_from` on each hit (the item's; a passage's document's). The paged answer has them unless `false`; the classic answer only with `true` |
| `source_app` | an app or a list of up to 50 | hits of any of these origin apps (`IN`); `total` stays exact and `freshness` covers each app named |
| `facets` | list of `"origin_app"`, `"kind"` | counts of matching records excluding `history`, by each: `facets: {origin_app: {app: n}, kind: {kind: n}}`, most first. Naming it gives the paged answer |
| `matched_terms` | `true` / `false` | on each hit `matched_terms` (the words of the query found in the text it cites) and `matched_words` (the words of that text they matched), in both answers |

Why `dates` is opt-in for the classic answer: the equivalence test fixes a digest of the whole classic answer, and
apps that read it may compare answers; every hit is built with its dates and `recall_details` takes them out unless
the answer asks for them. They come from the item row the hit already reads: no extra query. Measured on a copy of
the synthetic store (95,000 items, 10 queries, `bench record` with and without `--dates`): the same hits and order
in all 60 cases, p50 per case within the noise of the machine (documents 10/50/100: 0.135/0.265/0.258 s without,
0.183/0.253/0.252 s with; passages 0.263/0.305/0.331 s without, 0.240/0.212/0.290 s with).

`facets` runs one aggregation (`json_each` over the uris of the list, joined to `items`, `GROUP BY origin_app,
kind`), never one query per value. A passage counts for its document's app and kind. The sum for each facet is
`total` minus the matching history records in both granularities (with `per_document`, a document counts for the passages it gives). Cost on the
same store, `limit` 50, ten queries of 0 to 74,000 hits, p50 without and with `facets`: documents `text` 0.378 /
0.424 s, documents `any` 0.370 / 0.467 s, passages `text` 0.364 / 0.513 s, passages `any` 0.605 / 0.678 s: the
aggregation costs about 1 to 2 microseconds per hit of the list, so the queries that match half the store pay it.

`matched_terms` reads, for the page only, the items and cited fragments in two queries and compares their words
with the words looked for (`terms.used`) the way the text index does (no case, no accents): whole words, the start
of a word for the words of `terms.prefixed`, a part of a word with `match: substring`. With `with_title` the
document's title counts too. A hit found only by meaning or by a link has empty lists. Cost: +0.03 to +0.12 s p50
at `limit` 50. A highlighter should mark `matched_words` in the snippet (and the cited text), which already holds the
plural, prefix or substring forms.

## Recent: what was recorded last, without a query

`s.recent(since=None, *, scope=None, source_app=None, kinds=None, include_operational=False, as_of=None,
until=None, limit=50, offset=0, group_by="none", tz_offset_minutes=0, counts=True, order_by="recorded_from",
freshness=False)`, `POST /api/store/recent` (same arguments as JSON), `GET /api/store/recent` (query parameters;
`source_app` and `kinds` repeat) and the tool `mopple_recent`.

- `since`: an ISO date or timestamp, or a duration back from now: `30m`, `12h`, `7d`, `2w` or ISO 8601 `P7D`,
  `PT12H`. None: no lower bound. `until`: an ISO timestamp.
- Scope selection follows recall. Omitting `scope_mode` selects the exact scope (default personal). The items listed are
  the ones visible at `as_of` (now by default): not silenced, valid then.
- `source_app`: an app or a list; `kinds`: only these kinds.
- Left out unless `include_operational` (or named in `kinds`): `brain-record`, `migration-record`, `migration`,
  `history` (row-for-row copies importers keep for the way back, the store's `RAW_KINDS`), `refresh-status` (one
  item per import source, rewritten on every refresh) and `vault-trash-file` (files moved to the vault's trash).
  The list is `_recent.OPERATIONAL_KINDS` and the answer repeats it in `excluded_kinds`.
- `order_by`: `recorded_from` (default: when the memory wrote it, read from the index) or `valid_from` (when it
  holds; the window is sorted).
- `group_by`: `none` (default: a flat list), `day`, `app` or `kind`. Each item gets `group`, and `groups` lists
  `{key, count}` (days newest first, apps and kinds most items first). Days are dates after `tz_offset_minutes`
  (minutes east of UTC; the interface sends the browser's).
- `counts` (default true) adds `total`, `has_more` and `facets: {app, kind, day}` for the whole window; false
  reads only the page (`total: null`, `has_more` still exact).
- `freshness: true` adds the `freshness` block of recall (per app: `last_recorded` in the scope and its imports)
  for the apps named in `source_app`, or for every app with items in the scope.

Answer: `{items, total, has_more, offset, limit, group_by, order_by, groups, facets, excluded_kinds, since, until,
as_of, scope, source_app, kinds, tz_offset_minutes[, freshness]}` (the tool adds `ok`). Each item: `uri`, `title`,
`kind`, `app` (its `origin_app`), `by_app`, `scope`, `valid_from`, `valid_to`, `recorded_from`, `created_at`,
`change` and, when grouped, `group`. `change` is `new` when the item was written once (`created_at ==
recorded_from`; the store keeps the first write's `created_at`) and `changed` when it was written again later.
Importers skip unchanged records, so a refresh that finds nothing new changes nothing here.

The Hub's «Today» page calls `mopple_recent {limit: 40, order_by: "recorded_from"}` (and may add `since`,
`source_app`, `scope`) and reads a flat `items` with `uri`, `title`, `kind`, `by_app`, `recorded_from`.

How it reads: the apps are found by skipping through `items_origin_recorded` (`origin_app, sphere, project, world,
recorded_from`) one app at a time; each app's items of the window are walked newest first from that index, and the
apps are merged lazily, so a page reads only its own rows. The counts read every row of the window (kind,
silencing and validity are not in the index): their cost grows with the window. Measured with
`python -m mopple_hoard.store.bench recent` on a copy of the synthetic store (95,000 items of one app, all
recorded the same day, so every window below holds them all): the newest 50 without counts 1 to 2 ms (all time or 7 days); with
counts of all 95,000 items 0.09 to 0.10 s (also at offset 1,000, by app or by kind) (0.12 s for a page of 500, 0.14 s with a kinds filter or with the operational kinds, which read rows the
index cannot skip); an empty window 1 ms; the short cards of 100 URIs 3 ms.

## Short cards by URI and the item page

`s.get_many(uris, *, scope=None, as_of=None, include_silenced=False)`, `POST /api/store/get_many {uris, scope,
as_of, include_silenced}`, `GET /api/store/cards?uri=…&uri=…&sphere=…` and the tool `mopple_get` (`uri` or
`uris`, 1 to 100) read the short card of each URI in one query: `{items: [card], missing: [uri]}`, both in the
order asked. A card has the fields of a `recent` item plus `silenced`. An item of another scope, silenced (unless
`include_silenced`), not valid at `as_of` or unknown is listed in `missing`, the same answer for all of them.
`mopple_where` stays as it was.

`s.item_page(uri, *, scope=None, as_of=None)` and `GET /api/store/item_page?uri=&sphere=&project=&world=&as_of=`
(404 when the item is not visible in that scope) give what the item page shows: `item` (the stored item with
`meta`, `text`, `source`, `app`, `change`), `revision` (documents), `chunks` (the first 500 fragments in order:
`uri`, `ordinal`, `locator`, `text`) with `chunk_count`, `links: {outgoing, incoming}` (the edges of the scope
valid now; each `{uri, rel, title, kind, app, external, valid_from, valid_to}`; an end that is an item of another
scope, silenced or out of its time is left out, one the memory does not hold is `external`) and `fact_count`.

`GET /api/store/open?uri=&locator=` asks the Hub where the app that owns the URI opens it (`GET /api/open` of the
Hub, with Mopple's token: the Hub refuses browser calls from other origins) and answers `{ok: true, url, via:
"hub", app, app_name, state, action, exact, locator_used, reason, note}` or `{ok: false, reason}` (`hub_down`,
`bad_uri`, the Hub's error, ...). It never raises. The other apps do the same with `fam_related.open_target` of
the family package; the copy vendored here predates it, so `store/_open.py` makes the same call with the package's
hub client.

## The item page as the family's address for any item

The interface has a page for every item the memory holds: `/item?uri=<uri>[&locator=<locator>][&sphere=…&project=…
&world=…]` (see README, "Interface"). Mopple declares it in `faustus-plugin.json` → `x-family.open` for its own
URIs (`entity`, `skill`, `refresh`, `chunk`, `memory`, any `hoard://mopple/...`):

```json
"open": [
  {"uri": "hoard://mopple/{kind}/{rest*}", "path": "/item?uri={uri}&locator={locator}"},
  {"uri": "hoard://mopple/{kind}/{rest*}", "path": "/item?uri={uri}"}
]
```

The Hub's contract lets an app declare patterns only for its own URIs, so the page cannot be declared for other
apps' URIs. How the Hub could use it as the fallback for **any** `hoard://…` (a proposal; nothing in the Hub is
changed by this): when `GET /api/open` resolves a URI to `exact: false` (`reason: no_pattern` or `no_match`) and
Mopple is running, it can offer, next to the owning app's home page, Mopple's page for the item:
`<mopple url>` + `x-family.item_page.path` with `{uri}` and `{locator}` percent-encoded as in `path` (an entry
whose path uses `{locator}` without a locator drops `&locator=`). The page asks the memory in the personal scope
unless the address names one; an item of another scope shows a scope picker instead of its content, so the
fallback never shows anything across scopes.

## Impact: what was made from a source

`store.impact(uri, revision=, locator=, scope=, depth=6, limit=300, assume_changed=, only_pending=)`, `POST /api/store/impact` and `mopple_impact` answer the works made from an address, a file (path or name) or a title, in every scope. A doubtful name answers `candidates`. `store/_impact.py` lists the relations that mean "made from" and their direction; `mentions`, `wikilink` or `member-of` do not count. `GET /api/store/impact/stale` lists the sources that changed after something was made from them. `POST /api/store/impact/updated {work_uri, source_uri}` records that a work follows the current revision of its source, as a `derived_from` revision link.

A verdict with a recorded revision (`update`, `current`) compares revisions. Without one it compares dates and answers `check`, never `update`: an import may record an item again with no change a reader would notice.

## Pulse: slow or down

A live store (`open_store(data_dir, live=True)`) keeps up to six connections open between calls, times its searches and warms the model and the matrix of vectors when the app starts. `GET /api/store/pulse` answers from the event loop without touching the database: `state` (`ready`, `warming`, `slow`, `failing`), `running`, `last_ms`, `median_ms`, `p95_ms`. A recall adds `pace: {ms, state}`.

## HTTP API

Mount `mopple_hoard.store.routes.router` in FastAPI. It uses `app.state.store` when supplied. Otherwise it
opens the data directory from `app.state.settings.data_dir`, `app.state.data_dir`, or `MOPPLE_DATA_DIR`
(default `<repo>/data`). In the latter case the router uses `mopple_hoard.embed.provider()` when installed.

`POST /api/store/<operation>` accepts the Python arguments as a JSON object. The operations are
`put_item`, `get_item`, `silence`, `restore`, `link`, `around`, `put_fact`, `facts`,
`add_document`, `recall`, `recent`, `get_many` and `log_usage`. The response is the Python result as JSON. For `recall`
it is the `recall_details` object (503 while the substring index is being built, see above);
`GET /api/store/substring_index` reads that index's state and `POST` starts its build. Reads also have
`GET /api/store/item`, `/around`, `/facts`, `/recent`, `/cards` and `/item_page`, and `GET /api/store/open`
relays the Hub's resolution of a URI (sections above),
with `sphere`, `project` and `world` query parameters. Write operations accept the `Idempotency-Key`
header or the JSON argument `idempotency_key`. Conflicting keys return HTTP 409 and invalid input returns
HTTP 422.

## Vectors for what was saved without one

An import runs with no model, and a change of model leaves the old vectors behind. `Store.embed_missing(limit)`
gives a vector, under the model in use, to the items and fragments that lack one; it works one batch per call and
answers `{status, model, dim, embedded}`. Raw migration records (`brain-record`, `migration-record`, `migration`,
`history`) are left to word search. Vectors of another model stay in the table: each row keeps its model and
dimension, and a search only compares vectors of the model that embedded the query.

While the app is up a background filler calls it in batches of 16 (a search waits for the batch in flight, so they are kept short) until nothing is left, then looks again every
five minutes. `GET /api/store/vectors` shows, per table, how many rows have text and how many have a vector under
each model, and what the filler is doing. `MOPPLE_VECTOR_FILLER=0` turns it off.

## The matrix behind the search by meaning

With numpy installed (it comes with the local embedding model) the vectors of the model in use are kept as one
matrix in memory per database, model and dimension, instead of being read from disk on every query. New vectors are
appended; a deleted or rewritten one makes the matrix rebuild. The filter of the query (scope, kinds, validity,
source app) is applied to the best rows in growing windows, so a narrow filter still finds its items. The memory it
takes is rows x dimension x 4 bytes (about 250 MB for 80,000 vectors of 768). Without numpy the search reads the
vectors from disk as before.

## Large recall windows

Apps that read from Mopple ask for 50 or 100 hits at once, so recall reads what it already knows in one query per
step instead of one per row:

- The items found by meaning, and the neighbours found through the graph, are checked against the filter as one list
  of uris (`json_each`), each looked up by its key. Given the uris in an `IN` list next to the scope filter, SQLite
  walked every item of the scope for each block of uris instead.
- Store migration 4 adds `items_recall_filter`, an index of the uri with the filtered columns (scope, silencing,
  validity, kind, app), so that check reads the index and not the whole row with its text. An existing store gains it
  when it is opened (0.2 s on a store of 95,000 items).
- The rows, cited fragments and sources of the hits are read in one query each, and snippets are read only for the
  hits returned.
- The best items by words are taken with `LIMIT`, so the sorter keeps only those instead of ordering every match.

The hits, their order, scores, snippets and reasons are the ones of the row-by-row reads;
`tests/store/test_recall_equivalence.py` checks every case of a seeded corpus against digests recorded before the
change. On a copy of a real store (95,000 items, 51,000 fragments, vectors of 768) a `limit` 100 recall went from
p50 0.76 s / p95 1.82 s to p50 0.18 s / p95 0.28 s, with the same answers in all 480 cases measured.
`python -m mopple_hoard.store.bench record|compare` repeats that measurement on a copy of a store.

## The feed for the family's search index

`GET /api/store/feed` walks every item with its text, whatever its scope, for the Hub's `/api/find`. The first walk goes
backwards from the newest: call it with no cursor, then with `before=<next>` until `more` is false. From then on
`after=<newest of the first answer>` gives what was recorded since, oldest first, and `gone` names what was silenced.
`limit` is 1 to 200; an item's text stops at 40,000 characters. `only=uris` lists every address, to find out what is no
longer held. Operational kinds are left out, as in `recent`.
