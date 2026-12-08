"""Translate tool inputs to the public APIs of Mopple's packages."""

from importlib import import_module
from pathlib import Path
from threading import Lock
from urllib.parse import unquote

from mopple_hoard import embed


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

    @property
    def store(self):
        with self._store_lock:
            if self._store is None:
                module = component("store", "The Mopple store is not installed.")
                self._store = module.open_store(self.data_dir, embedder=embed.provider())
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


def recall(context, args):
    return {
        "ok": True,
        **context.store.recall_details(**args.model_dump()),
    }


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
