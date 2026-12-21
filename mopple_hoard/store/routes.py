"""HTTP entry points for the store."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import IdempotencyConflict, Store, SubstringIndexNotReady, open_store

from . import _project_references
from ._preview import PreviewRequest, preview
from ._reading_lists import ReadingList, SendReadingList, reading_lists
from ._saved_searches import SavedSearch, saved_searches
from ._revisions import revision_impact
from ._revision_contract import DerivativeFields, ImpactFields, ImpactSearch, ProcedureExampleFields, ProcedureSearchFields, RefStatusFields, RevisionLinkFields, UpdatedFields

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


ScopeMode = Literal["all", "sphere", "project"]


class ReadScope(Scoped):
    scope_mode: ScopeMode | None = None


def _query_scope(sphere, project, world):
    if sphere is None and project is None and world is None:
        return None
    return Scope(sphere=sphere or "personal", project=project, world=world)


class ProcedureSearch(ReadScope, ProcedureSearchFields):
    pass


class ItemRead(ReadScope):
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


class RefStatus(Scoped, RefStatusFields):
    pass


class RevisionLink(Scoped, RevisionLinkFields):
    pass


class RevisionImpact(Scoped, ImpactFields):
    pass


class Derivatives(Scoped, DerivativeFields):
    pass


class ProcedureExample(Scoped, ProcedureExampleFields):
    pass


class SendReference(Scoped):
    uri: str
    project_id: str
    locator: str | None = None


class RelatedRead(Scoped):
    uri: str
    limit: int = 6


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


class RecallRead(ReadScope):
    query: str
    kinds: list[str] | None = None
    as_of: str | None = None
    limit: int = Field(default=10, ge=0, le=500, strict=True)
    source_app: str | list[str] | None = None
    granularity: Literal["document", "passage"] = "document"
    compact_source: bool = False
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
    # valid_from, valid_to and recorded_from on each hit: paged answers have them unless false, classic ones if true.
    dates: bool | None = Field(default=None, strict=True)
    # Exact counts of the whole list by origin app and kind (gives the paged answer), and the words each hit matched.
    facets: list[Literal["origin_app", "kind"]] | None = None
    matched_terms: bool | None = Field(default=None, strict=True)


class RecentRead(ReadScope):
    """What was recorded last, without a query; see docs/STORE.md "Recent"."""
    since: str | None = None
    until: str | None = None
    source_app: str | list[str] | None = None
    kinds: list[str] | None = None
    include_operational: bool = Field(default=False, strict=True)
    as_of: str | None = None
    limit: int = Field(default=50, ge=0, le=500, strict=True)
    offset: int = Field(default=0, ge=0, strict=True)
    group_by: Literal["app", "kind", "day", "none"] = "none"
    tz_offset_minutes: int = Field(default=0, ge=-840, le=840, strict=True)
    counts: bool = Field(default=True, strict=True)
    order_by: Literal["recorded_from", "valid_from"] = "recorded_from"
    freshness: bool = Field(default=False, strict=True)


class ManyRead(ReadScope):
    uris: list[str] = Field(min_length=1, max_length=100)
    as_of: str | None = None
    include_silenced: bool = Field(default=False, strict=True)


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
        return open_store(data_dir, live=True)
    return open_store(data_dir, embedder=provider(), live=True)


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
def item_query(uri: str, store: StoreDependency, sphere: Sphere | None = None, scope_mode: ScopeMode | None = None,
               project: str | None = None, world: str | None = None, as_of: str | None = None,
               include_silenced: bool = False):
    payload = ItemRead(uri=uri, scope=_query_scope(sphere, project, world), scope_mode=scope_mode,
                       as_of=as_of, include_silenced=include_silenced)
    return get_item(payload, store)


@router.post("/silence")
def silence(payload: VisibilityWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.silence, payload, key)


@router.post("/restore")
def restore(payload: VisibilityWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.restore, payload, key)


class DeleteWrite(VisibilityWrite):
    force: bool = False


@router.post("/delete")
def delete(payload: DeleteWrite, store: StoreDependency, key: IdempotencyKey = None):
    """Remove an item for good (owner and test cleanup); a visible item needs ``force``. 404 when none matches."""
    result = _call(store.delete_item, payload, key)
    if result is None:
        raise HTTPException(404, "No item matches that URI in the requested scope.")
    return result


@router.post("/link")
def link(payload: EdgeWrite, store: StoreDependency, key: IdempotencyKey = None):
    return _call(store.link, payload, key)


@router.post("/ref_status")
def ref_status(payload: RefStatus, store: StoreDependency):
    return _call(store.ref_status, payload)


@router.post("/link_revision")
def link_revision(payload: RevisionLink, store: StoreDependency):
    return _call(store.link_revision, payload)


@router.post("/revision_impact")
def impact(payload: RevisionImpact, store: StoreDependency):
    return _call(lambda **fields: revision_impact(store, **fields), payload)


class ImpactRead(Input, ImpactSearch):
    pass


class UpdatedWrite(Input, UpdatedFields):
    pass


@router.post("/impact")
def source_impact(payload: ImpactRead, store: StoreDependency):
    """The works made from a source, by project: which have to be updated and where each one opens."""
    return _call(store.impact, payload)


@router.get("/impact")
def source_impact_query(uri: str, store: StoreDependency, revision: str | None = None, locator: str | None = None,
                        assume_changed: bool = False, only_pending: bool = False):
    return source_impact(ImpactRead(uri=uri, revision=revision, locator=locator, assume_changed=assume_changed,
                                    only_pending=only_pending), store)


@router.get("/impact/stale")
def stale_sources(store: StoreDependency, limit: Annotated[int, Query(ge=1, le=200)] = 20):
    """The sources that changed after something was made from them."""
    return store.stale_sources(limit=limit)


@router.post("/impact/updated")
def work_updated(payload: UpdatedWrite, store: StoreDependency):
    """Record that a work was brought up to date with what its source is now."""
    return _call(store.mark_updated, payload)


@router.post("/derivatives")
def derivatives(payload: Derivatives, store: StoreDependency):
    return _call(store.derivatives, payload)


@router.post("/record_procedure_example")
def record_procedure_example(payload: ProcedureExample, store: StoreDependency):
    return _call(store.record_procedure_example, payload)


@router.post("/procedure_examples")
def procedure_examples(payload: ProcedureSearch, store: StoreDependency):
    return _call(store.procedure_examples, payload)


@router.get("/reference_projects")
def reference_projects():
    try:
        return _project_references.reference_projects()
    except _project_references.ProjectServiceError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.post("/send_reference")
def send_reference(payload: SendReference, store: StoreDependency):
    try:
        result = _call(lambda **args: _project_references.send_reference(store, **args), payload)
    except _project_references.ProjectServiceError as exc:
        raise HTTPException(503, str(exc)) from exc
    if result is None:
        raise HTTPException(404, "No visible item matches that URI in the requested scope")
    return result


@router.post("/related")
def related(payload: RelatedRead, store: StoreDependency):
    return _call(store.related, payload)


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


@router.post("/send_reading_list")
def send_reading_list(payload: SendReadingList, store: StoreDependency):
    result = _call(lambda **fields: _project_references.send_reading_list(store, **fields), payload)
    if result is None:
        raise HTTPException(404, "Reading list not found")
    return result


@router.post("/preview")
def item_preview(payload: PreviewRequest, store: StoreDependency):
    return _call(lambda **fields: preview(store, **fields), payload)


@router.post("/reading_lists")
def reading_list(payload: ReadingList, store: StoreDependency):
    return _call(lambda **fields: reading_lists(store, **fields), payload)


@router.post("/saved_searches")
def search_shelves(payload: SavedSearch, store: StoreDependency):
    return _call(lambda **fields: saved_searches(store, **fields), payload)


@router.post("/recall")
def recall(payload: RecallRead, store: StoreDependency):
    return _call(store.recall_details, payload)


@router.get("/pulse")
async def pulse(request: Request):
    """Whether the memory is ready, warming, slow or failing. Answered at once, without reading the database, so a
    caller whose search timed out can tell a busy memory from one that is not running."""
    return get_store(request).pace_pulse()


@router.get("/scopes")
def scopes(store: StoreDependency):
    return {"scopes": store.scopes()}


@router.post("/recent")
def recent(payload: RecentRead, store: StoreDependency):
    """What was recorded last in one scope, newest first, with counts by app, kind and day."""
    return _call(store.recent, payload)


@router.get("/recent")
def recent_query(store: StoreDependency, since: str | None = None, until: str | None = None,
                 source_app: Annotated[list[str] | None, Query()] = None,
                 kinds: Annotated[list[str] | None, Query()] = None, include_operational: bool = False,
                 sphere: Sphere | None = None, project: str | None = None, world: str | None = None,
                 scope_mode: ScopeMode | None = None, as_of: str | None = None, limit: Annotated[int, Query(ge=0, le=500)] = 50,
                 offset: Annotated[int, Query(ge=0)] = 0,
                 group_by: Literal["app", "kind", "day", "none"] = "none",
                 tz_offset_minutes: Annotated[int, Query(ge=-840, le=840)] = 0, counts: bool = True,
                 order_by: Literal["recorded_from", "valid_from"] = "recorded_from", freshness: bool = False):
    payload = RecentRead(since=since, until=until, source_app=source_app, kinds=kinds,
                         include_operational=include_operational,
                         scope=_query_scope(sphere, project, world), scope_mode=scope_mode, as_of=as_of, limit=limit,
                         offset=offset, group_by=group_by, tz_offset_minutes=tz_offset_minutes, counts=counts,
                         order_by=order_by, freshness=freshness)
    return recent(payload, store)


@router.get("/feed")
def feed(store: StoreDependency, before: str | None = None, after: str | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 100,
         only: Literal["uris"] | None = None):
    """Everything held, with its text, a page at a time: the newest first, or what was recorded after a cursor."""
    try:
        return store.feed(before=before, after=after, limit=limit, only=only)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/get_many")
def get_many(payload: ManyRead, store: StoreDependency):
    """The short card (title, app, kind, scope, dates) of up to 100 items by URI, each only if visible in the scope."""
    return _call(store.get_many, payload)


@router.get("/cards")
def cards_query(store: StoreDependency, uri: Annotated[list[str], Query(min_length=1, max_length=100)],
                sphere: Sphere | None = None, project: str | None = None, world: str | None = None,
                as_of: str | None = None, scope_mode: ScopeMode | None = None):
    payload = ManyRead(uris=uri, scope=_query_scope(sphere, project, world), scope_mode=scope_mode, as_of=as_of)
    return get_many(payload, store)


@router.get("/item_page")
def item_page(uri: str, store: StoreDependency, sphere: Sphere | None = None, project: str | None = None,
              world: str | None = None, as_of: str | None = None, scope_mode: ScopeMode | None = None,
              locator: str | None = None):
    """Everything the item page shows: the item, its fragments, its links in the scope and its count of facts.

    Without any scope (a URI opened from the hub carries none) the item is shown in the one scope where it is visible,
    and the answer says so with ``scope_inferred: true`` and that ``scope`` when it is not the default personal one.
    When the URI is visible in no scope, or in several, nothing is inferred: the default personal scope is asked, as
    before, so the answer tells nothing about where else it lives (the page then offers its scope picker)."""
    asked = _query_scope(sphere, project, world)
    inferred = None
    if asked is None and scope_mode is None:
        try:
            scopes = store.item_scopes(uri, as_of=as_of)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(422, str(exc)) from exc
        if len(scopes) == 1:
            inferred = Scope(**scopes[0])
    payload = ItemRead(uri=uri, scope=inferred or asked, scope_mode=scope_mode, as_of=as_of)
    found = _page(store, payload, locator=locator)
    if found is None:
        raise HTTPException(404, "No visible item matches that URI in the requested scope")
    if scope_mode == "all" and found["item"]["scope"] != Scope().model_dump():
        return {**found, "scope_inferred": True, "scope": found["item"]["scope"]}
    if inferred is not None and inferred != Scope():
        return {**found, "scope_inferred": True, "scope": inferred.model_dump()}
    return found


def _page(store: Store, payload: ItemRead, *, locator=None):
    try:
        return store.item_page(payload.uri, scope=payload.scope.model_dump() if payload.scope else None,
                               as_of=payload.as_of, scope_mode=payload.scope_mode, locator=locator)
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/open")
def open_target(uri: Annotated[str, Query(min_length=1, max_length=2000)], locator: str | None = None):
    """Where the app that owns ``uri`` opens it (the hub's ``GET /api/open`` relayed with this app's token)."""
    from ._open import open_target as resolve
    return resolve(uri, locator)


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
