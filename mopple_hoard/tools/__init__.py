"""Agent tool registration shared by HTTP and the MCP bridge.

Install these routes before calling hoard_link.family.install_fastapi. The
family contract discovers their names, descriptions and schemas. MCP consumes
the resulting /api/agent/tools and /api/agent/call contract.
"""

from functools import partial
from inspect import iscoroutinefunction

from starlette.concurrency import run_in_threadpool

from ..store._preview import PreviewRequest
from ..store._reading_lists import ReadingList, SendReadingList
from ..store._saved_searches import SavedSearch
from . import _brain as brain
from . import _known as knowing
from . import _operations as op
from . import _refresh as refresh
from . import _skills as skills
from . import arguments as a

__all__ = ["install_agent_routes"]

TOOLS = (
    *knowing.TOOLS,
    ("mopple_library_search", "Rank Writer library passages / Buscar pasajes de la biblioteca de Writer",
     a.LibrarySearch, op.library_search),
    ("mopple_recall", "Search knowledge and citations; pages, facets, dates / Buscar conocimiento y citas; páginas, facetas, fechas", a.Recall,
     op.recall),
    ("mopple_send_reading_list", "Send reading list references to a project / Enviar referencias de una lista de lectura a un proyecto",
     SendReadingList, op.send_reading_list),
    ("mopple_preview", "Read a lightweight item or passage preview / Leer una vista previa de un elemento o pasaje",
     PreviewRequest, op.item_preview),
    ("mopple_reading_lists", "Manage reading lists, export evidence by id / Gestionar listas de lectura y exportar citas",
     ReadingList, op.reading_list),
    ("mopple_saved_searches", "Save and reuse library searches / Guardar y reutilizar búsquedas de la biblioteca",
     SavedSearch, op.search_shelves),
    ("mopple_scopes", "List spheres and projects with visible items / Listar esferas y proyectos con elementos visibles",
     a.Arguments, op.scopes),
    ("mopple_recent", "What was recorded last, by day, app or kind / Lo último registrado, por día, app o tipo",
     a.Recent, op.recent),
    ("mopple_get", "Read the short card of items by URI / Leer la ficha breve de ítems por URI", a.Get, op.get),
    ("mopple_ask", "Ask the knowledge graph / Preguntar al grafo de conocimiento", a.Ask, brain.ask),
    ("mopple_remember", "Store or update an item / Guardar o actualizar un ítem", a.Remember, op.remember),
    ("mopple_fact", "Propose a dated fact / Proponer un hecho con vigencia", a.Fact, op.fact),
    ("mopple_relate", "Link artifact URIs / Enlazar referencias de artefactos", a.Relate, op.relate),
    ("mopple_ref_status", "Check revisions and locators in memory / Comprobar revisiones y localizadores en la memoria",
     a.RefStatus, op.ref_status),
    ("mopple_link_revision", "Record a revision link / Registrar una derivación, cita o sustitución",
     a.RevisionLink, op.link_revision),
    ("mopple_revision_impact", "Trace direct and indirect revision dependencies / Rastrear dependencias entre revisiones",
     a.RevisionImpact, op.impact),
    ("mopple_impact", "Works to update when a file or item changes, by project, and where they open / Trabajos que actualizar",
     a.Impact, op.source_impact),
    ("mopple_mark_updated", "Record that a work follows its source's current revision / Anotar un trabajo como actualizado",
     a.MarkUpdated, op.mark_updated),
    ("mopple_derivatives", "Find derivatives and citations by revision / Buscar derivados y citas por revisión",
     a.Derivatives, op.derivatives),
    ("mopple_record_procedure_example", "Record a procedure run and its checks / Registrar una ejecución y sus comprobaciones",
     a.ProcedureExample, op.record_procedure_example),
    ("family_delivery_get", "Receipt of an earlier revision link or procedure example by request id / Recibo de una entrega",
     a.DeliveryGet, op.family_delivery_get),
    ("mopple_procedure_examples", "Find checked procedure examples / Buscar ejemplos de procedimientos comprobados",
     a.ProcedureSearch, op.procedure_examples),
    ("mopple_reference_projects", "List destinations for saved references / Listar proyectos para guardar referencias",
     a.Arguments, op.reference_projects),
    ("mopple_send_reference", "Save a memory reference in a family project / Guardar una referencia de memoria en un proyecto",
     a.SendReference, op.send_reference),
    ("mopple_related", "Find related items across family apps / Buscar elementos relacionados en la familia",
     a.Related, op.related),
    ("mopple_around", "Explore linked neighbors / Explorar la vecindad de un enlace", a.Around, op.around),
    ("mopple_where", "Find an item's app and origin / Localizar app y origen de un ítem", a.Where, op.where),
    ("mopple_recommend", "Recommend knowledge and skills for a situation / Recomendar conocimiento y skills", a.Recommend,
     skills.related),
    ("mopple_feedback", "Say whether a recalled item helped; it orders later recalls / Valorar un ítem recuperado", a.Feedback,
     op.feedback),
    ("mopple_silence", "Hide an item from recall without deleting it / Ocultar un ítem sin borrarlo", a.Visibility, op.silence),
    ("mopple_restore", "Show a silenced item again / Volver a mostrar un ítem oculto", a.Visibility, op.restore),
    ("mopple_delete", "Delete a silenced item for good (owner, test cleanup) / Borrar del todo un ítem oculto",
     a.Delete, op.delete),
    ("mopple_declare", "Declare an app's knowledge tables for the catalog / Declarar las tablas de conocimiento de una app",
     a.Declare, op.declare),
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
    ("mopple_term", "Find a business term: tables, joins, reviewed SQL / Buscar un término de negocio", a.Term, op.term),
    ("mopple_query", "Answer from the declared databases with validated SQL / Consultar datos con SQL validado", a.Query,
     op.query),
    ("mopple_ontology", "Compile, list and review terms, joins and SQL / Compilar y revisar la ontología", a.OntologyAct,
     op.ontology),
    ("mopple_gaps", "List missing knowledge / Enumerar carencias de conocimiento", a.Gaps,
     op.unavailable("The knowledge gap registry is not installed.")),
    ("mopple_skills_recommend", "Recommend skills for a described need / Recomendar skills para una necesidad", a.SkillsRecommend,
     skills.recommend),
    ("mopple_skills_search", "Browse the skill bank by text, tags, category / Buscar skills por texto y etiquetas", a.SkillsSearch,
     skills.search),
    ("mopple_skill_read", "Read a skill or one of its files / Leer una skill o uno de sus ficheros", a.SkillRead, skills.read),
    ("mopple_skill_feedback", "Report how a skill did: used, helpful, unhelpful / Valorar una skill usada", a.SkillFeedback,
     skills.feedback),
    ("mopple_skills_tags", "List skill tags by facet with counts / Listar etiquetas de skills por faceta", a.SkillsTags, skills.tags),
    ("mopple_skill_save", "Write a new skill into the bank / Escribir una skill nueva en el banco", a.SkillSave, skills.save),
    ("mopple_skill_curate", "Shelve, retire or retag a skill / Aprobar, retirar o reetiquetar una skill", a.SkillCurate,
     skills.curate),
    ("mopple_skills_sources", "List, add, rescan or remove skill sources / Gestionar fuentes de skills", a.SkillsSources,
     skills.sources),
    ("mopple_skills_gaps", "List needs no skill served, with bank totals / Necesidades sin skill y totales", a.SkillsGaps,
     skills.gaps),
    ("mopple_skills_grow", "Rescan sources and look for new skills now / Reescanear y buscar skills nuevas", a.Arguments,
     skills.grow),
    ("mopple_skills_review", "Have the local model read unread candidates / Que el modelo local lea candidatas", a.SkillsReview,
     skills.review),
    ("mopple_skills_for_app", "Skills a family app carries and could add / Skills que lleva una app y cuáles añadir", a.SkillsForApp,
     skills.for_app),
    ("mopple_skill_assign", "Put a skill on a family app's shelf / Poner una skill en la estantería de una app", a.SkillAssign,
     skills.assign),
    ("mopple_skill_export", "Copy a skill into a folder as SKILL.md / Exportar una skill a una carpeta", a.SkillExport,
     skills.export),
    ("mopple_sources_refresh", "Status or run of the imported-sources refresh / Estado o ejecuci\u00f3n del refresco de fuentes",
     a.SourcesRefresh, refresh.sources_refresh),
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
