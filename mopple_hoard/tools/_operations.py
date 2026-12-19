"""Translate tool inputs to the public APIs of Mopple's packages."""

from importlib import import_module
from pathlib import Path
from threading import Lock
from urllib.parse import unquote

from mopple_hoard import embed
from ..store import _project_references
from ..store._preview import preview
from ..store._revisions import revision_impact
from ..store._reading_lists import reading_lists
from ..store._saved_searches import saved_searches


class Unavailable(RuntimeError):
    """The operation requires a component or capability that is absent."""


def component(name: str, reason: str):
    qualified = f"mopple_hoard.{name}"
    try:
        return import_module(qualified)
    except ModuleNotFoundError as exc:
        if exc.name != qualified and not qualified.startswith(f"{exc.name}."):
            raise
        raise Unavailable(reason) from exc


class Context:
    def __init__(self, data_dir: str | Path, store=None):
        self.data_dir = Path(data_dir).resolve()
        self._store = store
        self._store_lock = Lock()
        self._bank = None
        self._ontology = None

    @property
    def ontology(self):
        with self._store_lock:
            if self._ontology is None:
                module = component("ontology", "The ontology is not installed.")
                try:
                    embedder = component("skillbank._embedder", "").default_embedder()
                except Unavailable:
                    embedder = None
                self._ontology = module.open_ontology(self.data_dir, embedder=embedder)
            return self._ontology

    @property
    def store(self):
        with self._store_lock:
            if self._store is None:
                module = component("store", "The Mopple store is not installed.")
                self._store = module.open_store(self.data_dir, embedder=embed.provider(), live=True)
            return self._store


    @property
    def bank(self):
        store = self.store
        with self._store_lock:
            if self._bank is None:
                module = component("skillbank", "The skill bank is not installed.")
                picker = component("skillbank._embedder", "The skill bank is not installed.")
                self._bank = module.open_bank(self.data_dir, embedder=picker.default_embedder(), store=store)
            return self._bank


def _missing(error: str) -> dict:
    return {"ok": False, "kind": "not_found", "error": error}


def unavailable(reason: str):
    def operation(_context, _args):
        raise Unavailable(reason)

    return operation


def _scope(args):
    return args.scope.model_dump() if args.scope is not None else None


def send_reading_list(context, args):
    result = _project_references.send_reading_list(context.store, **args.model_dump())
    return {"ok": True, **result} if result is not None else _missing("Reading list not found.")


def item_preview(context, args):
    return {"ok": True, **preview(context.store, **args.model_dump())}


def reading_list(context, args):
    return {"ok": True, **reading_lists(context.store, **args.model_dump())}


def search_shelves(context, args):
    return {"ok": True, **saved_searches(context.store, **args.model_dump())}


def library_search(context, args):
    from ..store._writer_library import search

    result = search(context.store, **args.model_dump())
    if not result["ready"]:
        from ..migrate import refresh

        refresh.request_library_refresh(context.data_dir)
    return {"ok": True, **result}


def recall(context, args):
    from ..store import SubstringIndexNotReady
    if args.reviewed_refs:
        from ._caller import caller
        if caller.get() != "dorian":
            raise ValueError("Only the archive application can look up reviewed references")
        if (args.source_app != "dorian" or not args.scope or args.scope.sphere != "personal"
                or args.scope.project != "dorian-archive" or args.scope.world is not None
                or args.kinds not in (["claim"], ["memory"]) or not 1 <= args.limit <= 100
                or args.model_fields_set - {"reviewed_refs", "scope", "source_app", "kinds", "query", "limit"}):
            raise ValueError("Expected one archive kind, scope, query and limit")
        return {"ok": True, "hits": context.store.reviewed_references(args.kinds[0], args.query, args.limit)}
    try:
        found = context.store.recall_details(**args.model_dump(exclude={"reviewed_refs"}))
    except SubstringIndexNotReady as exc:
        raise Unavailable(str(exc)) from exc
    return {"ok": True, **found}


def scopes(context, args):
    return {"ok": True, "scopes": context.store.scopes()}


def recent(context, args):
    """What was recorded last in one scope, without a query (store ``recent``)."""
    return {"ok": True, **context.store.recent(**args.model_dump())}


def get(context, args):
    """The short card of each URI visible in the scope; the others are listed in ``missing``."""
    found = context.store.get_many(args.uris, scope=_scope(args), scope_mode=args.scope_mode, as_of=args.as_of,
                                   include_silenced=args.include_silenced)
    return {"ok": True, **found}


def remember(context, args):
    item = args.item.model_dump()
    if args.idempotency_key is not None:
        if item["idempotency_key"] not in (None, args.idempotency_key):
            raise ValueError("The item and call must use the same idempotency key.")
        item["idempotency_key"] = args.idempotency_key
    return {"ok": True, "item": context.store.put_item(**item)}


def fact(context, args):
    return {"ok": True, "fact": context.store.put_fact(**args.model_dump(), state="proposed")}


def ratify(context, args):
    return {"ok": True, "fact": context.store.put_fact(**args.model_dump(), state="ratified")}


def relate(context, args):
    return {"ok": True, "edge": context.store.link(**args.model_dump())}


def ref_status(context, args):
    return {"ok": True, **context.store.ref_status(**args.model_dump())}


def link_revision(context, args):
    from ..store import IdempotencyConflict
    from ._caller import caller

    try:
        return {"ok": True, **context.store.link_revision(**args.model_dump(), by_app=caller.get() or None)}
    except IdempotencyConflict as exc:
        return {"ok": False, "kind": "request_mismatch", "error": str(exc)}


def impact(context, args):
    return {"ok": True, **revision_impact(context.store, **args.model_dump())}


def source_impact(context, args):
    if not args.uri.strip():
        return {"ok": True, **context.store.stale_sources()}
    return {"ok": True, **context.store.impact(**args.model_dump())}


def mark_updated(context, args):
    return {"ok": True, **context.store.mark_updated(**args.model_dump())}


def derivatives(context, args):
    return {"ok": True, **context.store.derivatives(**args.model_dump())}


def record_procedure_example(context, args):
    from ..store import IdempotencyConflict
    from ._caller import caller

    try:
        return {"ok": True, **context.store.record_procedure_example(**args.model_dump(), by_app=caller.get() or None)}
    except IdempotencyConflict as exc:
        return {"ok": False, "kind": "request_mismatch", "error": str(exc)}


#: The receipt keys of the deliveries other apps send here, by the request_id of the family contract.
DELIVERY_KEYS = ("revision:", "procedure-example:")


def family_delivery_get(context, args):
    """The confirmed answer of an earlier ``mopple_link_revision`` or ``mopple_record_procedure_example`` with this
    ``request_id`` (``status: done``, the same result the call gave), or ``status: missing`` when none was written, so
    a resumed errand never records it twice."""
    from ._caller import caller

    found = context.store.delivery_receipt(args.request_id, keys=[k + args.request_id for k in DELIVERY_KEYS],
                                           writer=caller.get() or None)
    if found is None:
        return {"v": 1, "request_id": args.request_id, "status": "missing"}
    result = found["result"]
    if found["operation"] == "put_item":             # a procedure example: the answer the tool gave, from its item
        meta = result.get("meta") or {}
        result = {"uri": result["uri"], "verified": bool(meta.get("verified")),
                  **{k: meta.get(k) for k in ("procedure", "run", "output", "checks")}}
    return {"v": 1, "request_id": args.request_id, "status": "done", "result": {"ok": True, **result}}


def procedure_examples(context, args):
    return {"ok": True, **context.store.procedure_examples(**args.model_dump())}


def reference_projects(context, args):
    try:
        return {"ok": True, **_project_references.reference_projects()}
    except _project_references.ProjectServiceError as exc:
        raise Unavailable(str(exc)) from exc


def send_reference(context, args):
    try:
        result = _project_references.send_reference(context.store, **args.model_dump())
    except _project_references.ProjectServiceError as exc:
        raise Unavailable(str(exc)) from exc
    return {"ok": True, **result} if result is not None else _missing("No visible item matches that URI in the requested scope.")


def related(context, args):
    return {"ok": True, **context.store.related(**args.model_dump())}


def around(context, args):
    return {"ok": True, **context.store.around(**args.model_dump())}


def where(context, args):
    if not args.thing.startswith("hoard://"):
        raise Unavailable("Location lookup by name needs the item resolver. Supply a hoard:// URI.")
    item = context.store.get_item(args.thing, scope=_scope(args), as_of=args.as_of)
    if item is None:
        return _missing("No visible item matches that URI in the requested scope.")
    _, _, address = item["uri"].partition("://")
    app, kind, record = address.split("/", 2)
    return {
        "ok": True, "uri": item["uri"], "app": app, "kind": kind, "record": unquote(record),
        "title": item["title"], "source": item["source"], "by_app": item["by_app"],
    }


def _family_chat():
    from mopple_hoard.hoard_link import family
    return family.chat


def term(context, args):
    """Where a business term lives in the declared databases, what its tables join to and the SQL already reviewed."""
    found = context.ontology.term(args.term)
    if not found["terms"]:
        return _missing("No term matches. Declare the app's tables (mopple_declare) and compile the ontology (mopple_ontology).")
    return {"ok": True, **found}


def query(context, args):
    """Answer a question from the declared databases. With ``sql`` the statement is validated and run read-only; without
    it the terms and tables for the question come back so the caller can write it, or the local model writes it."""
    ontology = context.ontology
    module = component("ontology", "The ontology is not installed.")
    try:
        if args.sql.strip():
            return {"ok": True, **ontology.run(args.sql, question=args.question)}
        answer = component("ontology._model", "The ontology is not installed.").answer(ontology, _family_chat(), args.question)
        if answer.get("kind") == "no_model":
            return {"ok": False, "kind": "needs_sql", "error": "No local model wrote the SQL. Write one SELECT from what was retrieved and call again with sql.",
                    "retrieved": answer["retrieved"]}
        return answer
    except module.QueryError as exc:
        return {"ok": False, "kind": "invalid_sql", "error": str(exc), "retrieved": ontology.retrieve(args.question)}


def _describe_later(found) -> bool:
    """The model words the new terms after the answer goes out: a compile never waits for it."""
    describer = component("ontology._model", "The ontology is not installed.").describer
    return found.describe_in_background(describer(_family_chat())) or True


def ontology(context, args):
    found = context.ontology
    if args.action == "sync":
        declared = component("ontology._family", "The ontology is not installed.")
        report = declared.sync_catalogs(found)
        return {"ok": True, **report, "describing": bool(args.describe and report["compiled"]) and _describe_later(found)}
    if args.action == "compile":
        return {"ok": True, **found.compile(), "describing": bool(args.describe) and _describe_later(found)}
    if args.action == "terms":
        return {"ok": True, "terms": found.terms(state=args.state or "", source=args.source)}
    if args.action == "joins":
        return {"ok": True, "joins": found.joins(state=args.state or "")}
    if args.action == "sql":
        return {"ok": True, "sql": found.reviewed_sql(args.state or "")}
    if args.action == "review":
        if not args.what or not args.id or not args.state:
            raise ValueError("A review names what (term, join or sql), its id and the new state.")
        try:
            return {"ok": True, **found.review(args.what, args.id, args.state)}
        except KeyError:
            return _missing("Nothing with that id.")
    return {"ok": True, **found.stats()}


def feedback(context, args):
    """Say how a recalled item did. Helpful and unhelpful marks move its place in later recalls."""
    from ._caller import caller
    entry = context.store.log_usage(args.actor or "agent", args.uri, args.outcome, {"note": args.note} if args.note else None,
                                    by_app=args.by_app or caller.get() or None, idempotency_key=args.idempotency_key)
    return {"ok": True, "usage": {k: entry[k] for k in ("uri", "item_uri", "action", "actor", "by_app") if k in entry}}


def _visibility(context, args, silence: bool):
    from ._caller import caller
    change = context.store.silence if silence else context.store.restore
    # The app the hub names as the caller (from the token it called with) may act on its own items in their scope
    # when it gives none; ``by_app`` is written by the caller itself and is never used for that.
    item = change(args.uri, scope=_scope(args), by_app=args.by_app, idempotency_key=args.idempotency_key,
                  owner_app=caller.get() or None)
    if item is None:
        return _missing("No item matches that URI in the requested scope.")
    return {"ok": True, "item": item}


def silence(context, args):
    return _visibility(context, args, True)


def restore(context, args):
    return _visibility(context, args, False)


def delete(context, args):
    """Remove an item for good. Meant for the owner and for clearing test data; a visible item needs force."""
    from ._caller import caller
    result = context.store.delete_item(args.uri, scope=_scope(args), by_app=args.by_app,
                                       idempotency_key=args.idempotency_key, owner_app=caller.get() or None,
                                       force=args.force)
    if result is None:
        return _missing("No item matches that URI in the requested scope.")
    return {"ok": True, **result}


def _family_data_dir(app: str) -> str:
    """Where a family app keeps its data, asked of the hub. Empty when the hub does not know."""
    from mopple_hoard.hoard_link import family
    try:
        answer = family.call("hoardhub", "hub_app_status", {"app": app}, timeout=8.0)
    except Exception:  # noqa: BLE001 - the hub may be closed
        return ""
    result = answer.get("result") if isinstance(answer, dict) else None
    result = result.get("result", result) if isinstance(result, dict) else None
    return str(result.get("data_dir") or "") if isinstance(result, dict) else ""


def declare(context, args):
    """An app says which of its own tables hold knowledge; they are profiled read-only and listed in the catalog."""
    from ._caller import caller
    app = (args.app or caller.get() or "").strip().lower()
    if not app:
        raise ValueError("Say which app declares the catalog (app).")
    block = args.catalog
    if "catalog" not in block and ("writes" in block or "events" in block):
        # The app keeps no tables of its own to ask: it only writes items or emits events.
        return {"ok": True, "app": app, "source": None, "writes": list(block.get("writes") or []),
                "events": list(block.get("events") or [])}
    declaration = block["catalog"] if isinstance(block.get("catalog"), dict) else block
    module = component("catalog", "The deterministic catalog is not installed.")
    data_dir = args.data_dir or _family_data_dir(app)
    source = module.open_catalog(context.data_dir).register_source(args.source_id or app, declaration,
                                                                   source_data_dir=data_dir or None)
    return {"ok": True, "app": app, "source": {
        "source_id": source["source_id"], "engine": source["engine"], "declared_path": source["declared_path"],
        "profiled_at": source["profiled_at"],
        "tables": [{"name": t["name"], "kind": t["kind"], "columns": len(t["columns"]), "sample_rows": t["sample_rows"]}
                   for t in source["tables"]]}}


def entity(context, args):
    from . import _brain

    if not args.name_or_uri.startswith("hoard://"):
        return _brain.entity_profile(context, args)
    scope = _scope(args)
    item = context.store.get_item(args.name_or_uri, scope=scope, as_of=args.as_of)
    facts = context.store.facts(
        args.name_or_uri, as_of=args.as_of, believed_at=args.believed_at, scope=scope,
    )
    if item is not None or facts:
        return {"ok": True, "uri": args.name_or_uri, "entity": item, "facts": facts}
    if args.name_or_uri.startswith("hoard://mopple/entity/"):
        return _brain.entity_profile(context, args)
    return _missing("No visible entity or facts match that URI in the requested scope.")


def ingest(context, args):
    if args.chunks is None:
        raise Unavailable("Path and URL extraction are unavailable. Supply extracted chunks.")
    if not args.uri or not args.title:
        raise ValueError("uri and title are required when supplying chunks.")
    document = args.model_dump(exclude={"path_or_url"})
    if document["origin"] is None:
        document["origin"] = args.path_or_url if args.path_or_url is not None else args.uri
    return {"ok": True, "document": context.store.add_document(**document)}


def catalog(context, args):
    module = component("catalog", "The deterministic catalog is not installed.")
    open_catalog = getattr(module, "open_catalog", None)
    if open_catalog is None:
        raise Unavailable("The deterministic catalog has no read interface.")
    catalog = open_catalog(context.data_dir)
    if args.source is None:
        return {"ok": True, "sources": catalog.list_sources()}
    source = catalog.get_source(args.source)
    if source is None:
        return _missing("No catalogued source matches that ID.")
    return {"ok": True, "source": source}


def review(context, args):
    if args.entity_uri is None:
        from . import _brain
        return _brain.review(context, args)
    facts = context.store.facts(
        args.entity_uri, scope=_scope(args), states=["proposed"],
    )
    return {"ok": True, "proposed": facts[:args.limit]}


def embed_texts(_context, args):
    return embed.embed_texts(**args.model_dump())


def embed_query(_context, args):
    return embed.embed_query(**args.model_dump())


def embed_status(_context, _args):
    return embed.embed_status()
