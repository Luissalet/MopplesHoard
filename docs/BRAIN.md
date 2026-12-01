# Brain

`mopple_hoard/brain/` is the second-brain engine: a markdown vault, typed entities with time, bitemporal
relations, extraction, entity wiki pages, bases, canvas, the note graph and graph questions. It was ported from
the Faustus engine (`src/brain`, `routes/brain_routes.py`, `mcp_servers/brain_server.py`) as code only; no data
was read, copied or moved.

## What was ported

All 23 engine modules keep their code and behaviour; only their imports changed:

| Module | What it does |
|---|---|
| `db.py` | `brain.db` (SQLite, WAL, short-lived connections, corrupt file moved aside) |
| `vault.py`, `notes.py`, `frontmatter.py`, `wikilinks.py`, `render.py` | the vault: `.md` notes with frontmatter and `[[links]]`, two-way sync with the memory sources, trash, note graph, tags, daily notes |
| `entities.py`, `extract.py`, `remember.py` | typed entities, mentions, relations with validity windows; rule and model extraction with grounding |
| `temporal.py`, `temporal_graph.py`, `bitemporal.py`, `relation_history.py`, `fact_history.py` | world time and recorded time: `as_of`, `known_at`, contradiction closing, history of each fact |
| `ratified.py`, `review.py` | what the owner ratified, and the review queue |
| `wiki.py` | short entity pages written by the model from cited facts, with a rule fallback |
| `bases.py`, `canvas.py` | saved table views over notes (`.base`), JSON Canvas export and import |
| `graph_index.py`, `graph_plan.py`, `graph_ask.py`, `galaxy.py` | graph questions answered by the model over the entity graph; the galaxy view |

- `routes.py`: the same `/api/brain/*` routes and response shapes (status, sync, tree, note CRUD and rename,
  trash, search, graph, tags, unresolved, daily, entities CRUD and merge, timeline, facts, fact history,
  review, ratify, galaxy, temporal graph, ask, extract, wiki refresh, canvas, bases, settings), so the brain
  screen ports unchanged. The module exposes `router` for `mopple_hoard.app`.
- `mcp_server.py`: the brain MCP server (`python -m mopple_hoard.brain.mcp_server`), same tools.

## What was replaced

Everything the engine took from its original host now comes from `mopple_hoard/brain/host.py`:

| Before | Now |
|---|---|
| `src.constants.DATA_DIR`, `DATA_DIR/brain/` | Mopple's data dir: the one the app was created with (the routes bind it from `app.state.settings`), else `MOPPLE_DATA_DIR`, else `<repo>/data`. `brain.db` at `<data>/brain.db`, vault at `<data>/vault/<owner>/` (`_shared` for the local owner) |
| `src.settings` | brain defaults in `host.DEFAULT_SETTINGS`, changes saved in `<data>/brain-settings.json`; `GET/PUT /api/brain/settings` unchanged |
| `src.endpoint_resolver` + `src.llm_core` | `host.resolve_endpoint` / `host.llm_call_async` with the same call shape, sent through `hoard_link` (`Link.chat`, app `mopple`). `host.set_llm(fn)` plugs another call in (tests use it). Without `hoard_link` there is no model and every model pass takes its no-endpoint path (rule extraction only, rule-written wiki text, graph questions answer `no_model`) |
| `src.auth_helpers`, `core.middleware` | single local owner: setting `owner` (default `""`); `require_user` / `require_admin` let the local caller through. MCP: `MOPPLE_BRAIN_OWNER` overrides the owner |
| `src.memory_engine`, `src.memory`, `src.memory_journal` | memory interfaces: `host.set_memory(engine, personal, journal)`. Nothing is plugged in |
| `services.projects`, `services.objectives`, `src.project_concepts`, sessions, crew, outputs | projects interface: `host.set_projects(ProjectsSource)`. Nothing is plugged in |
| `src.memory_grounding.extract_specifics` | `host.extract_specifics`: multi-word capitalised names only (the one kind entity discovery reads) |
| `src.typed_decision` | not available; entity typing by typed decision is skipped |
| background residency probes (`background_job_guard`, `context_engine.maintenance`) | `host.background_job_guard` / `host.maintenance`: residency unknown, so background model passes are skipped unless `background_jobs_may_load_models` is on |
| `src.stdio_guard` | the MCP server sends stray prints to stderr while it runs |

The generated-section marker in vault files (`%% faustus:generated … %%`) is kept as is: it is part of the file
format, and the vault written by the original engine has to keep parsing after the move.

## Without a source until the move

- **Memories and personal memories.** No memory is mirrored into `Memories/` or `Personal/`, extraction reads only
  free notes, and the listings say they are incomplete, so a sync never retires a note because a source is
  absent. Editing a mirrored memory note is refused with "this memory no longer exists in the store".
- **Projects, objectives, concepts, sessions, agents, outputs.** `Projects/` notes are not generated and the
  galaxy shows entities and notes only.
- **The model**, until `hoard_link` is vendored by the app skeleton and the Hub serves a model.
- **Scheduling.** The original host ran vault sync, extraction and wiki refresh on a schedule; here they run when
  called (`POST /api/brain/sync`, `/extract`, `/wiki/refresh`).
- **Scopes.** The engine scopes by owner and project. The store's `sphere`/`world` scopes are not mapped into the
  brain yet.

## Tests

`tests/brain/` holds the engine's own tests with the imports renamed, plus `test_brain_host.py` for the host
adapter. `tests/brain/fake_memory.py` is an in-process memory source with the call shapes the engine uses;
`conftest.py` gives every test its own data dir and plugs that fake in.

Not ported, because they test layers of the original host rather than the engine: the chat agent tools
(`BrainTool`, tool schemas and capabilities), the context-engine adapter and conflict ranking, the scheduler
(`test_brain_maintenance.py`), the memory engine's own behaviour (temporal supersession and chronology in
`test_brain_temporal_supersede.py` and `test_brain_temporal_chronology.py`, `correct()` semantics and validity
parsing of technical memories), voice, and the studio JavaScript tests. The MCP owner-refusal tests now simulate an
owner that cannot be told, since Mopple's Hoard always has its local owner.
