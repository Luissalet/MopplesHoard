"""Agent tool registration shared by HTTP and the MCP bridge.

Install these routes before calling hoard_link.family.install_fastapi. The
family contract discovers their names, descriptions and schemas. MCP consumes
the resulting /api/agent/tools and /api/agent/call contract.
"""

from functools import partial
from inspect import iscoroutinefunction

from starlette.concurrency import run_in_threadpool

from . import _brain as brain
from . import _operations as op
from . import arguments as a

__all__ = ["install_agent_routes"]

TOOLS = (
    ("mopple_recall", "Search knowledge and citations / Buscar conocimiento y citas", a.Recall, op.recall),
    ("mopple_ask", "Ask the knowledge graph / Preguntar al grafo de conocimiento", a.Ask, brain.ask),
    ("mopple_remember", "Store or update an item / Guardar o actualizar un ítem", a.Remember, op.remember),
    ("mopple_fact", "Propose a dated fact / Proponer un hecho con vigencia", a.Fact, op.fact),
    ("mopple_relate", "Link artifact URIs / Enlazar referencias de artefactos", a.Relate, op.relate),
    ("mopple_around", "Explore linked neighbors / Explorar la vecindad de un enlace", a.Around, op.around),
    ("mopple_where", "Find an item's app and origin / Localizar app y origen de un ítem", a.Where, op.where),
    ("mopple_recommend", "Recommend related knowledge / Recomendar conocimiento relacionado", a.Recommend,
     op.unavailable("The recommendation engine and usage signals are not installed.")),
    ("mopple_entity", "Read an entity and its facts / Consultar una entidad y sus hechos", a.Entity, op.entity),
    ("mopple_timeline", "Read an entity timeline / Consultar la cronología de una entidad", a.Timeline, brain.timeline),
    ("mopple_note_read", "Read a vault note / Leer una nota de la bóveda", a.NoteRead, brain.note_read),
    ("mopple_note_write", "Write a vault note / Escribir una nota en la bóveda", a.NoteWrite, brain.note_write),
    ("mopple_ingest", "Index a document and its chunks / Incorporar un documento y sus fragmentos", a.Ingest, op.ingest),
    ("mopple_shelf", "Read knowledge shelves / Consultar estanterías de conocimiento", a.Shelf,
     op.unavailable("The store has no shelf API.")),
    ("mopple_review", "List facts for review / Enumerar hechos para revisión", a.Review, op.review),
    ("mopple_ratify", "Ratify a dated fact / Ratificar un hecho con vigencia", a.Fact, op.ratify),
    ("mopple_catalog", "Inspect catalogued sources / Consultar las fuentes del catálogo", a.Catalog, op.catalog),
    ("mopple_term", "Find a business term / Buscar un término de negocio", a.Term,
     op.unavailable("The semantic term index is not installed.")),
    ("mopple_query", "Ask for an answer from reviewed SQL / Consultar datos con SQL revisado", a.Query,
     op.unavailable("The reviewed SQL query service is not installed.")),
    ("mopple_gaps", "List missing knowledge / Enumerar carencias de conocimiento", a.Gaps,
     op.unavailable("The knowledge gap registry is not installed.")),
    ("embed_texts", "Embed a batch of texts / Generar vectores para un lote de textos", a.EmbedTexts, op.embed_texts),
    ("embed_query", "Embed a search query / Generar el vector de una consulta", a.EmbedQuery, op.embed_query),
    ("embed_status", "Check the embedding model / Consultar el estado del modelo vectorial", a.Arguments, op.embed_status),
)


def _endpoint(context, name, description, schema, operation):
    invoke = partial(operation, context)
    is_async = iscoroutinefunction(operation)

    async def endpoint(args):
        try:
            if is_async:
                return await invoke(args)
            return await run_in_threadpool(invoke, args)
        except op.Unavailable as exc:
            return {"ok": False, "kind": "not_available", "error": str(exc)}
        except ValueError as exc:
            return {"ok": False, "kind": "invalid_arguments", "error": str(exc)}

    endpoint.__name__ = name
    endpoint.__doc__ = description
    endpoint.__annotations__["args"] = schema
    return endpoint


def install_agent_routes(app, *, data_dir, store=None):
    """Mount the single catalogue on an app with its own data directory."""
    context = op.Context(data_dir, store if store is not None else getattr(app.state, "store", None))
    for name, description, schema, operation in TOOLS:
        app.add_api_route(
            f"/api/agent/{name}", _endpoint(context, name, description, schema, operation),
            methods=["POST"],
        )
