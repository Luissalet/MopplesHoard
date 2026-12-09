# Mopple's Hoard

[Español](README.es.md)

Mopple is the local memory and knowledge service for the Hoard family. A Mopple instance exposes the feature modules available in its installation through FastAPI and reports their availability at `GET /api/health`. It serves the web client from `mopple_hoard/static/` when the client is built.

## What it holds

- **Library**: one search over stored items, documents and facts, by text, scope and date.
- **Skills**: a bank of procedures for agents gathered from folders and public repositories, tagged by field, kind of job, technology, result and app. It recommends skills for a described need with the reason for each, records how they did, lists the needs nothing covered, keeps reading its sources and looking for new ones in the background, and shows for each app of the family the skills it carries and the ones it could add. See [the skill bank](docs/SKILLBANK.md).
- **Ontology**: business terms over the databases the apps declare, the tables and columns where each lives, joins confirmed against the data, and SQL validated before it runs read-only (one statement can join two apps). A person ratifies what is trusted. See [the ontology](docs/ONTOLOGY.md).
- **Recall order**: a hit found only by meaning must be close to stay, feedback on an item (`mopple_feedback`) raises or lowers it in later recalls, and age lowers it slightly.
- **Large recall windows**: `limit` 50 or 100 answers in a few tenths of a second on a store of 95,000 items (it took 1 to 2 s), with the same hits in the same order; `python -m mopple_hoard.store.bench` measures it on a copy of a store. See [the store contract](docs/STORE.md#large-recall-windows).
- **Passage recall**: `mopple_recall` (and `POST /api/store/recall`) with `granularity: "passage"` ranks the fragments themselves instead of documents, at most `per_document` (default 2) per document; the same passage found in several documents is listed once, with the others in `also_in`. The default, `"document"`, is unchanged.
- **Search-engine recall**: the same tool and route take `match` (`any`, `all`: every content word, `text`: some content word; with `all` and `text` meaning only reorders), `order` (`relevance` or `recent`) and `offset`, and then answer `total` and `has_more` so an app can page through its own search (see `docs/STORE.md`). Without them the answer is unchanged.
- **Vectors after the fact**: what was imported without a model, or under another model, gets its vector in the background while the app is up; `GET /api/store/vectors` shows the coverage by model. An instance can name the model it measured for its own corpus in `data/embed-model`.
- **Refreshed imports**: each source app's imported copy is re-imported on a schedule from a snapshot, as the plan file `data/refresh-sources.json` says (off with `MOPPLE_SOURCES_REFRESH=0`); `GET /api/refresh`, `POST /api/refresh/run` and the tool `mopple_sources_refresh` show and trigger it; see `docs/REFRESH.md`.
- **Brain**: a markdown vault with notes, wikilinks, bases, canvas and questions to the knowledge graph.
- **Entities** and **Review**: people, projects and things with dated facts, and the facts waiting to be confirmed.
- **Sources**: which modules of this instance are loaded.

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

## Structure and license

`mopple_hoard/` contains the HTTP app, instance settings and vendored Hoard Link library. `mcp_server.py` is the stdio entry point. The [architecture notes](docs/BUILD.md) describe the feature modules and their interfaces.

[MIT license](LICENSE).
