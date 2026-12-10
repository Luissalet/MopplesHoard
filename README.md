# Mopple's Hoard

[Español](README.es.md)

Mopple is the local memory and knowledge service for the Hoard family. A Mopple instance exposes the feature modules available in its installation through FastAPI and reports their availability at `GET /api/health`. It serves the web client from `mopple_hoard/static/` when the client is built.

## What it holds

- **Procedure examples**: the Skills screen can find completed runs by goal, scope and output type, with links to the procedure, run and result and their reported checks.
- **Library**: one search over stored items, documents and facts, by text, scope, type, source app and date. It lists documents or passages: a passage shows the quoted text, where it is in its document (page, paragraph, lines...) and the other documents that hold the same text. Match any word, all the words, only text matches, an exact phrase or text inside words (with "word starts" and "count the title" where they apply), order by relevance or by date (validity or recorded), and page through the whole list with its exact total. Searches have reusable addresses with their filters and page. The Library can keep named searches and reopen them from any browser connected to the same instance. Reading lists collect family items and passages with their original scope, revision and locator. Each list has a direct address. The Library can also save a note directly to memory with a family address as its source. Document results show how many match the text and how many were added by meaning or relationships when both methods are used. A line under the box says which words were searched and which were left out, each app on the page shows its newest data and last import (with a warning when old or failed), folded "advanced filters" take metadata (`key=value`) and locator prefixes, and the screen follows the build of the inside-word index and runs the search when it is ready.
- **Skills**: a bank of procedures for agents gathered from folders and public repositories, tagged by field, kind of job, technology, result and app. It recommends skills for a described need with the reason for each, records how they did, lists the needs nothing covered, keeps reading its sources and looking for new ones in the background, and shows for each app of the family the skills it carries and the ones it could add. See [the skill bank](docs/SKILLBANK.md).
- **Ontology**: business terms over the databases the apps declare, the tables and columns where each lives, joins confirmed against the data, and SQL validated before it runs read-only (one statement can join two apps). A person ratifies what is trusted. See [the ontology](docs/ONTOLOGY.md).
- **Recall order**: a hit found only by meaning must be close to stay, feedback on an item (`mopple_feedback`) raises or lowers it in later recalls, and age lowers it slightly.
- **Large recall windows**: `limit` 50 or 100 answers in a few tenths of a second on a store of 95,000 items (it took 1 to 2 s), with the same hits in the same order; `python -m mopple_hoard.store.bench` measures it on a copy of a store. See [the store contract](docs/STORE.md#large-recall-windows).
- **Passage recall**: `mopple_recall` (and `POST /api/store/recall`) with `granularity: "passage"` ranks the fragments themselves instead of documents, at most `per_document` (default 2) per document; the same passage found in several documents is listed once, with the others in `also_in`. The default, `"document"`, is unchanged.
- **Search-engine recall**: the same tool and route take `match` (`any`, `all`: every content word, `text`: some content word; with `all` and `text` meaning only reorders), `order` (`relevance` or `recent`) and `offset`, and then answer `total` and `has_more` so an app can page through its own search (see `docs/STORE.md`). Without them the answer is unchanged.
- **Search options**: paged recall also takes `match: "phrase"` (words in order, common words kept), `match: "substring"` (inside words, from a trigram index built the first time it is asked for), `prefix`, `with_title`, `meta` filters, `locator_prefix`/`locator_prefix_not`, `order_by` (`valid_from`, `recorded_from`, `meta.<key>`), `limit: 0` for a count and pages of up to 500; the answer adds `terms` (words used and left out) and `freshness` (newest item and last import of each app). See `docs/STORE.md`.
- **News and item pages**: "News" lists what the memory recorded last, without a query, by day, app or type, with filters for the period, apps, types, scope and the operational records (left out by default); each result opens the page of its item (`/item?uri=…`, also for any `hoard://` URI the memory holds): title, app, type, scope, dates, metadata, text and fragments (with `&locator=` the page jumps to that fragment), links in and out, "Open in its app" (where the Hub says the owning app shows it) and "Copy URI". Library results link to that page and say how old they are. The item page also records and lists citations, derivations and replacements between specific revisions and locators. Revision addresses show when the requested revision is unavailable, and a direct fragment address includes the requested fragment even in long documents. The item page links family addresses in its text and shows related items from other apps in the same scope, with a link to their native destination when available. The page can save a reference with its locator in a shared project. The page also turns an item or passage into a note that links back to the cited revision and locator. Mopple declares the page in `x-family.open` for its own URIs.
- **Family links and scope of an opened URI**: in the Library and in News each item's URI is a link «app · title» that opens the exact place in the app that owns it (through `/api/store/open`, or this app's item page when the hub cannot say). When the vendored package brings `fam_open`, its routes (`/api/family/open`, `/api/family/uri-links.js`) are mounted too and the shared script also links the URIs written in an item's text. An item page opened without a scope (a URI from the hub) shows the item in the one scope where it lives and says so; when it lives in no scope or in several, nothing is inferred and the scope picker is offered.
- **Feed, cards and dates for the family**: `mopple_recent` (and `/api/store/recent`) lists what was recorded since a date or a duration (`7d`), one scope at a time, flat or grouped, with counts by app, type and day and the freshness of each app; `mopple_get` (and `/api/store/get_many`) reads the short card of up to 100 URIs at once; recall answers carry `valid_from` and `recorded_from` (paged answers always, classic ones with `dates: true`), take several `source_app` at once, `facets` (exact counts by app and type of the whole result) and `matched_terms` (the words each hit matched, to highlight). See [the store contract](docs/STORE.md#recent-what-was-recorded-last-without-a-query).
- **Vectors after the fact**: what was imported without a model, or under another model, gets its vector in the background while the app is up; `GET /api/store/vectors` shows the coverage by model. An instance can name the model it measured for its own corpus in `data/embed-model`.
- **Refreshed imports**: each source app's imported copy is re-imported on a schedule from a snapshot, as the plan file `data/refresh-sources.json` says (off with `MOPPLE_SOURCES_REFRESH=0`); `GET /api/refresh`, `POST /api/refresh/run` and the tool `mopple_sources_refresh` show and trigger it; see `docs/REFRESH.md`.
- **Brain**: a markdown vault with notes, wikilinks, bases, canvas and questions to the knowledge graph.
- **Entities** and **Review**: people, projects and things with dated facts, and the facts waiting to be confirmed.
- **Sources**: the periodic refresh of the imported sources (last run, result, duration, added / changed / removed, next run, and a "Refresh now" button per source with confirmation and live state), how much of the store has a vector for search by meaning and what the background filler is doing, and which modules of this instance are loaded.

## Run locally

Use Python 3.11 or later. On Windows, run `Start.cmd` from the repository. It prepares the `.venv` environment and serves the app on `http://127.0.0.1:5255`.

To run it from a Python environment, install and launch it from the repository root.

```sh
python -m pip install -r requirements.txt
python -m mopple_hoard --no-browser
```

Search by meaning uses an embedding model: `Start.cmd` installs a small multilingual one that runs on the processor (`pip install fastembed` elsewhere), or set `MOPPLE_EMBED_URL` and `MOPPLE_EMBED_MODEL` to use an OpenAI-compatible endpoint. Without either, search works by words and tags.

The default data directory is `data/`. Set `MOPPLE_DATA_DIR` and `MOPPLE_PORT` to run a separate instance, or pass `--data-dir` and `--port` on the command line.

## Agent connection

Clients such as Faustus can use the stdio MCP definition in `faustus-plugin.json`. Configure `python mcp_server.py` as the stdio command from the same Python environment. Start the Mopple instance before connecting. Set `MOPPLE_URL` for a custom address and `MOPPLE_DATA_DIR` or `MOPPLE_TOKEN_FILE` for the matching instance token.

`GET /api/agent/tools` lists the live catalogue. `POST /api/agent/call` accepts a tool `name` and `arguments` with the bearer token from `<data-dir>/mcp-token`. The bridge calls the same API. The `mopple_status` tool returns service health and module availability. An agent that needs a procedure asks `mopple_skills_recommend` with the work it has to do, reads its pick with `mopple_skill_read` and reports the result with `mopple_skill_feedback`.

Graph and vault tools include `mopple_ask`, `mopple_entity`, `mopple_timeline`, `mopple_relate`, `mopple_around`, `mopple_note_read`, `mopple_note_write`, `mopple_ingest`, `mopple_shelf`, `mopple_review`, `mopple_ratify`, `mopple_gaps`.

## Checking the interface

The interface lives in `client/` (React, built into `mopple_hoard/static/` with `npm run build`). `npm test` runs its unit tests. `node e2e/headless.mjs` walks every screen headless against a stub server; `node e2e/library-sources-live.mjs <url> <folder> <query> <passage-query> <source>` walks the Library and Sources screens of a running instance (searches, every selector, paging, `also_in`, the refresh panel and "Refresh now", Spanish, 390 px wide, the other screens) and saves screenshots; `node e2e/library-options-live.mjs <url> <folder>` walks the search options of the Library (phrase, inside words with the index build, word starts, title, recent by date, metadata and locator filters, words used, freshness, keyboard, Spanish, 390 px) on an instance whose inside-word index is not built yet. `node e2e/item-recent-live.mjs <url> <folder>` walks the item page (direct address, jump to a fragment, "Open in its app", "Copy URI", links, another scope), News (by day, operational records, period, by app, an app chip, Spanish, 390 px) and the dates of the Library. Run them against a test instance with invented data (`MOPPLE_DATA_DIR` and `MOPPLE_PORT`), since the first starts a refresh and the second builds an index; each skips itself when no headless browser is installed.

## Structure and license

`mopple_hoard/` contains the HTTP app, instance settings and vendored Hoard Link library. `mcp_server.py` is the stdio entry point. The [architecture notes](docs/BUILD.md) describe the feature modules and their interfaces.

[MIT license](LICENSE).
