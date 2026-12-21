# Mopple's Hoard — architecture

Central memory and knowledge app of the Hoard family: identity, package layout and the interfaces between
packages.

## Identity

| | |
|---|---|
| App id | `mopple` |
| Name | Mopple's Hoard |
| Port | 5255 |
| Health `service` | `mopple-hoard` |
| Python package | `mopple_hoard` (Python 3.11+, FastAPI, SQLite; stdlib `sqlite3`) |
| Data dir | `MOPPLE_DATA_DIR` or `<repo>/data` (git-ignored): `mopple.db`, `vault/`, `library/`, `mcp-token` |
| UI | React + Vite + TypeScript in `client/`, built to `mopple_hoard/static/`, family theme `hoard-theme.css` |
| Family contract | vendored `hoard_link` (via Hub `scripts/sync_vendored.py`), `family.install_fastapi`, `faustus-plugin.json` |

## Layout

| Path | What | Part |
|---|---|---|
| repo root files, `mopple_hoard/__init__.py`, `__main__.py`, `app.py`, `settings.py`, `api/`, `mcp_server.py`, `faustus-plugin.json`, `Start.cmd`, `pyproject.toml`, `requirements.txt`, `tests/test_app_*.py` | App skeleton, HTTP API, agent contract, MCP bridge | skeleton |
| `mopple_hoard/store/`, `tests/store/`, `docs/STORE.md` | Schema and storage API: items, edges, facts, sources, documents, chunks, usage, shelves; hybrid recall | store |
| `mopple_hoard/brain/`, `tests/brain/`, `docs/BRAIN.md` | Port of the second-brain engine (vault, notes, entities, bitemporal relations, extract, wiki, bases, canvas, graph ask) | brain |
| `mopple_hoard/embed/`, `mopple_hoard/tools/`, `tests/tools/`, `tests/embed/` | Embedding service (`embed_texts`, `embed_query`, `embed_status`) and the `mopple_*` agent tools | tools |
| `mopple_hoard/catalog/`, `tests/catalog/`, `docs/CATALOG.md` | Read-only catalog of declared SQLite/DuckDB sources: schema, keys, deterministic profiling. No model calls | catalog |
| `mopple_hoard/skillbank/`, `mopple_hoard/tools/_skills.py`, `tests/skillbank/`, `docs/SKILLBANK.md` | Skill bank: sources, tags, recommendation, feedback, gaps, background growth | skillbank |
| `mopple_hoard/known/`, `mopple_hoard/brain_index.py`, `mopple_hoard/keep.py`, `tests/test_known.py`, `docs/KNOWN.md` | What is known about the thing on screen in any app, the vault's copy in the store, and keeping texts, files, pages and contacts | known |
| `mopple_hoard/family_materials.py`, `mopple_hoard/family_proposals.py` | Mopple's things for the family (preview, export) and the changes an agent proposes to notes, entities, memories and reading lists | family |
| `client/` | Screens: Library, Skills, Brain, Entities, Review, Sources | ui |

The family hub carries the client side: `hoard_link/fam_know.py`, its Node twin, the knowledge-store scanner and
the `x-knowledge` manifest block.

## Interfaces between packages

The store API (full signatures in `docs/STORE.md`):

```python
from mopple_hoard.store import open_store
s = open_store(data_dir)                      # creates/migrates mopple.db, thread-safe
s.put_item(uri, kind, title, text="", scope=None, source=None, valid_from=None, meta=None) -> dict
s.get_item(uri) -> dict | None
s.silence(uri) / s.restore(uri)
s.link(from_uri, to_uri, rel, from_label="", to_label="", by_app="") -> dict
s.around(uri, depth=1) -> {"nodes": [...], "edges": [...]}
s.put_fact(entity_uri, attribute, value, valid_from=None, valid_to=None, evidence=None, state="proposed") -> dict
s.facts(entity_uri, as_of=None, believed_at=None) -> list[dict]
s.add_document(uri, title, origin, chunks, scope=None) -> dict   # chunks: [{"locator": str, "text": str}]
s.recall(query, scope=None, kinds=None, as_of=None, limit=10) -> list[dict]
        # each hit: uri, kind, title, snippet, score, source, why
s.log_usage(actor, uri, action, context=None)
```

- Every stored thing has a `hoard://<app>/<kind>/<id>` URI (`hoard_link.artifacts`). Mopple's own: `hoard://mopple/<kind>/<id>`.
- Every row keeps provenance (`by_app`, `source`, created time) and two times (valid time, recorded time).
- `scope` is a dict: `{"sphere": "personal|work|freelance", "project": str|None, "world": str|None}`.
- Vectors: SQLite blobs with their `model` and `dim`, `hoard_link.docs.vecmath`. The embedder is injected
  (`embed.provider()`); with no model available recall degrades to text search and says so.
- Deleting by hand silences, never forgets.
- Tool descriptions: first line at most 110 characters, what it does plus EN/ES keywords.

## Routers

Each package may expose `routes.py` with a FastAPI `router` (`APIRouter(prefix="/api/<package>")`). `app.py`
includes every router that imports and reports the missing ones in `/api/health` as `modules: {name: bool}`.
The brain keeps the route shapes of the engine it comes from under `/api/brain/*` so its screen ports unchanged.
