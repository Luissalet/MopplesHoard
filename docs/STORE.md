# Store contract

`mopple_hoard.store.open_store(data_dir, *, embedder=None) -> Store` opens and migrates
`<data_dir>/mopple.db`. A Store can be shared across threads and holds no connection between calls.
`embedder` is an optional provider object. It implements
`embed_texts(texts, *, kind="document") -> {ok, model, dim, vectors}` and
`embed_query(text) -> {ok, model, dim, vector}`. Batch size is at most 64.

## Python API

```python
s.put_item(uri, kind, title, text="", scope=None, source=None, valid_from=None, meta=None,
           *, valid_to=None, by_app=None, idempotency_key=None) -> dict
s.get_item(uri, *, scope=None, as_of=None, include_silenced=False) -> dict | None
s.silence(uri, *, scope=None, by_app=None, idempotency_key=None) -> dict | None
s.restore(uri, *, scope=None, by_app=None, idempotency_key=None) -> dict | None
s.link(from_uri, to_uri, rel, from_label="", to_label="", by_app="",
       *, scope=None, source=None, valid_from=None, valid_to=None, idempotency_key=None) -> dict
s.around(uri, depth=1, *, scope=None, as_of=None) -> dict
s.put_fact(entity_uri, attribute, value, valid_from=None, valid_to=None, evidence=None, state="proposed",
           *, scope=None, source=None, by_app=None, idempotency_key=None) -> dict
s.facts(entity_uri, as_of=None, believed_at=None, *, scope=None, states=None) -> list[dict]
s.add_document(uri, title, origin, chunks, scope=None,
               *, valid_from=None, valid_to=None, by_app=None, idempotency_key=None) -> dict
s.recall(query, scope=None, kinds=None, as_of=None, limit=10, *, source_app=None,
         granularity="document", per_document=2) -> list[dict]
s.recall_details(query, scope=None, kinds=None, as_of=None, limit=10, *, source_app=None,
                 granularity="document", per_document=2) -> dict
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
  Silencing hides an item from item reads, facts, graph traversal and recall. Rewriting the item or its document
  preserves silence and retains the current scope when scope is omitted. `around` returns `{nodes, edges}`, and includes the visible anchor at depth 0.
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

## HTTP API

Mount `mopple_hoard.store.routes.router` in FastAPI. It uses `app.state.store` when supplied. Otherwise it
opens the data directory from `app.state.settings.data_dir`, `app.state.data_dir`, or `MOPPLE_DATA_DIR`
(default `<repo>/data`). In the latter case the router uses `mopple_hoard.embed.provider()` when installed.

`POST /api/store/<operation>` accepts the Python arguments as a JSON object. The operations are
`put_item`, `get_item`, `silence`, `restore`, `link`, `around`, `put_fact`, `facts`,
`add_document`, `recall` and `log_usage`. The response is the Python result as JSON. For `recall`
it is the `recall_details` object. Reads also have `GET /api/store/item`, `/around` and `/facts`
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
