"""HTTP entry points for the store."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import IdempotencyConflict, Store, SubstringIndexNotReady, open_store

router = APIRouter(prefix="/api/store", tags=["store"])
Sphere = Literal["personal", "work", "freelance"]
State = Literal["proposed", "ratified", "superseded"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Scope(Input):
    sphere: Sphere = "personal"
    project: str | None = None
    world: str | None = None


class Scoped(Input):
    scope: Scope | None = None


class Write(Input):
    by_app: str | None = None
    idempotency_key: str | None = None


class Validity(Input):
    valid_from: str | None = None
    valid_to: str | None = None


class ItemWrite(Scoped, Write, Validity):
    uri: str
    kind: str
    title: str
    text: str = ""
    source: Any = None
    meta: Any = None


class ItemRead(Scoped):
    uri: str
    as_of: str | None = None
    include_silenced: bool = False


class VisibilityWrite(Scoped, Write):
    uri: str


class EdgeWrite(Scoped, Write, Validity):
    from_uri: str
    to_uri: str
    rel: str
    from_label: str = ""
    to_label: str = ""
    source: Any = None


class AroundRead(Scoped):
    uri: str
    depth: int = Field(default=1, ge=0, strict=True)
    as_of: str | None = None


class FactWrite(Scoped, Write, Validity):
    entity_uri: str
    attribute: str
    value: Any
    evidence: Any = None
    state: State = "proposed"
    source: Any = None


class FactsRead(Scoped):
    entity_uri: str
    as_of: str | None = None
    believed_at: str | None = None
    states: list[State] | None = None


class Chunk(Input):
    locator: str
    text: str


class DocumentWrite(Scoped, Write, Validity):
    uri: str
    title: str
    origin: Any
    chunks: list[Chunk]


class RecallRead(Scoped):
    query: str
    kinds: list[str] | None = None
    as_of: str | None = None
    limit: int = Field(default=10, ge=0, strict=True)
    source_app: str | None = None
    granularity: Literal["document", "passage"] = "document"
    per_document: int = Field(default=2, ge=1, le=20, strict=True)
    # Naming any of these gives the paged answer, with total, has_more, terms and freshness; see docs/STORE.md.
    match: Literal["any", "all", "text", "phrase", "substring"] | None = None
    order: Literal["relevance", "recent"] | None = None
    offset: int | None = Field(default=None, ge=0, strict=True)
    prefix: bool | None = Field(default=None, strict=True)
    with_title: bool | None = Field(default=None, strict=True)
    meta: dict[str, Any] | None = None
    locator_prefix: list[str] | None = None
    locator_prefix_not: list[str] | None = None
    order_by: str | None = None
    freshness: bool | None = Field(default=None, strict=True)


class UsageWrite(Write):
    actor: str
    uri: str
    action: str
    context: Any = None
    source: Any = None


@lru_cache(maxsize=32)
def _configured_store(data_dir: Path) -> Store:
    try:
        from mopple_hoard.embed import provider
    except ModuleNotFoundError as exc:
        if exc.name != "mopple_hoard.embed":
            raise
        return open_store(data_dir)
    return open_store(data_dir, embedder=provider())


def get_store(request: Request) -> Store:
    state = request.app.state
    store = getattr(state, "store", None)
    if store is not None:
        return store
    data_dir = getattr(getattr(state, "settings", None), "data_dir", None)
    data_dir = data_dir or getattr(state, "data_dir", None) or os.getenv("MOPPLE_DATA_DIR")
    path = Path(data_dir) if data_dir else Path(__file__).resolve().parents[2] / "data"
    return _configured_store(path.resolve())


StoreDependency = Annotated[Store, Depends(get_store)]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


def _call(operation, payload: Input, key: str | None = None):
    args = payload.model_dump()
    if key is not None:
        if args.get("idempotency_key") not in (None, key):
            raise HTTPException(422, "Header and body idempotency keys disagree")
        args["idempotency_key"] = key
    try:
        return operation(**args)
    except IdempotencyConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except SubstringIndexNotReady as exc:
        raise HTTPException(503, {"error": str(exc), "substring_index": exc.status},
                            headers={"Retry-After": "5"}) from exc
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/put_item")
def put_item(payload: ItemWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.put_item, payload, key)


@router.post("/get_item")
def get_item(payload: ItemRead, store: StoreDependency):
    return _call(store.get_item, payload)


@router.get("/item")
def item_query(uri: str, store: StoreDependency, sphere: Sphere = "personal",
               project: str | None = None, world: str | None = None, as_of: str | None = None,
               include_silenced: bool = False):
    payload = ItemRead(uri=uri, scope=Scope(sphere=sphere, project=project, world=world),
                       as_of=as_of, include_silenced=include_silenced)
    return get_item(payload, store)


@router.post("/silence")
def silence(payload: VisibilityWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.silence, payload, key)


@router.post("/restore")
def restore(payload: VisibilityWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.restore, payload, key)


@router.post("/link")
def link(payload: EdgeWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.link, payload, key)


@router.post("/around")
def around(payload: AroundRead, store: StoreDependency):
    return _call(store.around, payload)


@router.get("/around")
def around_query(uri: str, store: StoreDependency, depth: Annotated[int, Query(ge=0)] = 1,
                 sphere: Sphere = "personal", project: str | None = None, world: str | None = None,
                 as_of: str | None = None):
    payload = AroundRead(uri=uri, depth=depth, scope=Scope(sphere=sphere, project=project, world=world),
                         as_of=as_of)
    return around(payload, store)


@router.post("/put_fact")
def put_fact(payload: FactWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.put_fact, payload, key)


@router.post("/facts")
def facts(payload: FactsRead, store: StoreDependency):
    return _call(store.facts, payload)


@router.get("/facts")
def facts_query(entity_uri: str, store: StoreDependency, sphere: Sphere = "personal",
                project: str | None = None, world: str | None = None, as_of: str | None = None,
                believed_at: str | None = None, states: Annotated[list[State] | None, Query()] = None):
    payload = FactsRead(entity_uri=entity_uri, scope=Scope(sphere=sphere, project=project, world=world),
                        as_of=as_of, believed_at=believed_at, states=states)
    return facts(payload, store)


@router.post("/add_document")
def add_document(payload: DocumentWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.add_document, payload, key)


@router.post("/recall")
def recall(payload: RecallRead, store: StoreDependency):
    return _call(store.recall_details, payload)


@router.get("/substring_index")
def substring_index(store: StoreDependency):
    """The state of the trigram index behind match=substring."""
    return store.substring_index_status()


@router.post("/substring_index")
def build_substring_index(store: StoreDependency):
    """Start building the trigram index behind match=substring, in the background; answers its state."""
    return store.build_substring_index(wait=False)


@router.post("/log_usage")
def log_usage(payload: UsageWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.log_usage, payload, key)
