"""HTTP entry points of the skill bank, used by the Skills screen."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import SkillBank, open_bank
from . import _harvest
from ._embedder import default_embedder

router = APIRouter(prefix="/api/skillbank", tags=["skillbank"])
_lock = threading.Lock()


def bank_of(app) -> SkillBank:
    """The one bank of this app instance."""
    with _lock:
        bank = getattr(app.state, "skillbank", None)
        if bank is None:
            from .. import embed
            store = getattr(app.state, "store", None)
            if store is None:
                try:
                    from ..store import open_store
                    store = open_store(app.state.settings.data_dir, embedder=embed.provider(), live=True)
                except Exception:  # noqa: BLE001 - the bank works without the general store
                    store = None
            bank = app.state.skillbank = open_bank(app.state.settings.data_dir, embedder=default_embedder(), store=store)
        return bank


def start_keeper(app) -> None:
    """Begin the background growth cycle, unless MOPPLE_SKILLS_KEEPER=0."""
    if os.environ.get("MOPPLE_SKILLS_KEEPER", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    keeper = getattr(app.state, "skill_keeper", None)
    if keeper is None:
        keeper = app.state.skill_keeper = _harvest.Keeper(lambda: bank_of(app), also=lambda: _family_data(app))
    keeper.start()


def _family_data(app) -> dict:
    """The other half of a growth cycle: the tables the apps declare, into the catalog and the ontology."""
    from ..hoard_link import family
    from ..ontology import _family as declared
    from ..ontology._model import describer
    from ..ontology.routes import ontology_of
    return declared.sync_catalogs(ontology_of(app), describe=describer(family.chat))


def _bank(request: Request) -> SkillBank:
    return bank_of(request.app)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecommendIn(Input):
    need: str = Field(min_length=1, max_length=2000)
    app: str = ""
    actor: str = "person"
    limit: int = Field(5, ge=1, le=25)
    include_candidates: bool = True


class FeedbackIn(Input):
    outcome: Literal["used", "helpful", "unhelpful"]
    need: str = ""
    note: str = ""
    actor: str = "person"
    app: str = ""


class CurateIn(Input):
    state: Literal["candidate", "shelved", "retired"] | None = None
    category: str | None = None
    add_tags: list[str] = []
    remove_tags: list[str] = []
    duplicate_of: str | None = None


class WriteIn(Input):
    name: str
    description: str
    body: str
    tags: list[str] = []
    category: str = ""
    apps: list[str] = []


class SourceIn(Input):
    kind: Literal["folder", "github"]
    location: str = Field(min_length=1, max_length=600)
    label: str = ""
    license: str = ""
    state: Literal["candidate", "shelved"] = "candidate"
    watch: bool = True
    scan: bool = True


class SettingsIn(Input):
    rescan_hours: float | None = None
    discovery_feed: bool | None = None
    discovery_batch: int | None = None
    review_batch: int | None = None
    family_sync: bool | None = None


class AssignIn(Input):
    slug: str
    on: bool = True
    export: bool = False


class ExportIn(Input):
    folder: str = Field(min_length=1, max_length=600)


class GapIn(Input):
    need: str
    slug: str = ""


def _guard(call, *args, **kwargs) -> Any:
    try:
        return call(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, f"Not in the bank: {exc.args[0] if exc.args else ''}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/stats")
def stats(request: Request) -> dict:
    bank = _bank(request)
    keeper = getattr(request.app.state, "skill_keeper", None)
    return {**bank.stats(), "settings": bank.settings(), "last_cycle": getattr(keeper, "last", {}) or {}}


@router.get("/skills")
def skills(request: Request, q: str = "", tags: list[str] = Query(default=[]), category: str = "", state: str = "",
           source: str = "", app: str = "", copies: bool = False, limit: int = Query(30, ge=1, le=200),
           offset: int = Query(0, ge=0)) -> dict:
    return _guard(_bank(request).search, q, tags=tags, category=category, state=state, source=source, app=app,
                  include_copies=copies, limit=limit, offset=offset)


@router.get("/skills/{slug}")
def skill(request: Request, slug: str) -> dict:
    found = _bank(request).get(slug, actor="person")
    if found is None:
        raise HTTPException(404, "Not in the bank")
    return found


@router.get("/skills/{slug}/file")
def skill_file(request: Request, slug: str, path: str) -> dict:
    return _guard(_bank(request).read_file, slug, path)


@router.post("/recommend")
def recommend(request: Request, body: RecommendIn) -> dict:
    return _guard(_bank(request).recommend, body.need, app=body.app, actor=body.actor, limit=body.limit,
                  include_candidates=body.include_candidates)


@router.post("/skills/{slug}/feedback")
def feedback(request: Request, slug: str, body: FeedbackIn) -> dict:
    return _guard(_bank(request).feedback, slug, body.outcome, actor=body.actor, app=body.app, need=body.need,
                  note=body.note)


@router.patch("/skills/{slug}")
def curate(request: Request, slug: str, body: CurateIn) -> dict:
    return _guard(_bank(request).curate, slug, **body.model_dump())


@router.post("/skills")
def write(request: Request, body: WriteIn) -> dict:
    data = body.model_dump()
    return _guard(_bank(request).write, data.pop("name"), data.pop("description"), data.pop("body"), **data)


@router.post("/skills/{slug}/export")
def export(request: Request, slug: str, body: ExportIn) -> dict:
    return _guard(_bank(request).export, slug, body.folder)


@router.get("/tags")
def tags(request: Request, facet: str = "", lang: str = "en") -> dict:
    bank = _bank(request)
    return {"facets": bank.facets(), "tags": bank.tags(facet, lang=lang)}


@router.get("/sources")
def sources(request: Request) -> dict:
    bank = _bank(request)
    have = {(s["kind"], s["location"].lower()) for s in bank.sources()}
    suggested = [dict(s) for s in _harvest.SUGGESTED if (s["kind"], s["location"].lower()) not in have]
    try:
        from ..hoard_link import skills as family_skills
        library = family_skills.find_library()
    except Exception:  # noqa: BLE001
        library = None
    if library is not None and ("folder", str(Path(library).resolve()).lower()) not in have:
        suggested.insert(0, {"kind": "folder", "location": str(Path(library).resolve()), "label": "Faustus library",
                             "license": "own", "state": "shelved"})
    return {"sources": bank.sources(), "suggested": suggested}


@router.post("/sources")
def add_source(request: Request, body: SourceIn) -> dict:
    bank = _bank(request)
    source = _guard(bank.add_source, body.kind, body.location, label=body.label, license=body.license,
                    state=body.state, watch=body.watch)
    report = bank.scan(source["id"]) if body.scan else None
    return {"source": bank.source(source["id"]), "scan": report}


@router.post("/sources/{source_id}/scan")
def scan(request: Request, source_id: str, force: bool = False) -> dict:
    return _guard(_bank(request).scan, source_id, force=force)


@router.delete("/sources/{source_id}")
def remove_source(request: Request, source_id: str, keep_skills: bool = False) -> dict:
    return _guard(_bank(request).remove_source, source_id, keep_skills=keep_skills)


@router.get("/gaps")
def gaps(request: Request, limit: int = Query(30, ge=1, le=200), resolved: bool = False) -> dict:
    return {"gaps": _bank(request).gaps(limit, include_resolved=resolved)}


@router.post("/gaps/close")
def close_gap(request: Request, body: GapIn) -> dict:
    return {"closed": _bank(request).close_gap(body.need, body.slug)}


@router.post("/grow")
def grow(request: Request) -> dict:
    """Run one growth cycle now: rescan the watched sources and look for new ones."""
    report = _harvest.cycle(_bank(request))
    keeper = getattr(request.app.state, "skill_keeper", None)
    if keeper is not None:
        keeper.last = report
    return report


@router.get("/apps")
def apps(request: Request) -> dict:
    return {"apps": _bank(request).apps()}


@router.post("/apps/sync")
def sync_apps(request: Request) -> dict:
    from . import _family
    return _family.sync_apps(_bank(request))


@router.get("/apps/{app_id}")
def app_view(request: Request, app_id: str, limit: int = Query(8, ge=0, le=25)) -> dict:
    found = _bank(request).app(app_id, limit=limit)
    if found is None:
        raise HTTPException(404, "The bank does not know that app")
    return found


@router.post("/apps/{app_id}/assign")
def assign(request: Request, app_id: str, body: AssignIn) -> dict:
    from . import _family
    return _guard(_family.assign, _bank(request), app_id, body.slug, on=body.on, export=body.export)


@router.post("/review")
def review_candidates(request: Request, limit: int = Query(25, ge=1, le=200)) -> dict:
    """Have the local model read candidates nobody has read yet."""
    from ._review import review
    return review(_bank(request), limit=limit)


def drafts_of(app):
    """The skill drafts folder of this app instance (drafts written from saved sources)."""
    from ._draft import Drafts
    with _lock:
        drafts = getattr(app.state, "skill_drafts", None)
        if drafts is None:
            drafts = app.state.skill_drafts = Drafts(
                app.state.settings.data_dir, bank=lambda: bank_of(app), store=lambda: bank_of(app).store)
        return drafts


class DraftIn(Input):
    uri: str = Field("", max_length=600)
    path: str = Field("", max_length=600)
    focus: str = Field("", max_length=600)
    lang: Literal["es", "en"] = "es"


class DraftEditIn(Input):
    name: str | None = Field(None, max_length=200)
    description: str | None = Field(None, max_length=1000)
    body: str | None = Field(None, max_length=60000)
    tags: list[str] | None = None


class DraftPublishIn(Input):
    category: str = ""
    apps: list[str] = []
    tags: list[str] | None = None


class DraftAgainIn(Input):
    focus: str | None = Field(None, max_length=600)


@router.get("/draft-sources")
def draft_sources(request: Request, q: str = "", limit: int = Query(20, ge=1, le=60)) -> dict:
    """Saved sources a draft can start from: video digests, documents, links and notes of the family."""
    return {"sources": _guard(drafts_of(request.app).sources, q, limit)}


@router.get("/drafts")
def drafts(request: Request, state: str = "") -> dict:
    return {"drafts": drafts_of(request.app).list(state)}


@router.post("/drafts")
def draft_create(request: Request, body: DraftIn) -> dict:
    return _guard(drafts_of(request.app).create, uri=body.uri.strip(), path=body.path.strip(), focus=body.focus,
                  lang=body.lang)


@router.get("/drafts/{draft_id}")
def draft(request: Request, draft_id: str) -> dict:
    return _guard(drafts_of(request.app).get, draft_id)


@router.patch("/drafts/{draft_id}")
def draft_edit(request: Request, draft_id: str, body: DraftEditIn) -> dict:
    return _guard(drafts_of(request.app).update, draft_id, **body.model_dump())


@router.get("/drafts/{draft_id}/check")
def draft_check(request: Request, draft_id: str) -> dict:
    return _guard(drafts_of(request.app).check, draft_id)


@router.post("/drafts/{draft_id}/regenerate")
def draft_again(request: Request, draft_id: str, body: DraftAgainIn) -> dict:
    return _guard(drafts_of(request.app).regenerate, draft_id, focus=body.focus)


@router.post("/drafts/{draft_id}/publish")
def draft_publish(request: Request, draft_id: str, body: DraftPublishIn) -> dict:
    return _guard(drafts_of(request.app).publish, draft_id, category=body.category, apps=body.apps, tags=body.tags)


@router.delete("/drafts/{draft_id}")
def draft_discard(request: Request, draft_id: str) -> dict:
    return _guard(drafts_of(request.app).discard, draft_id)


@router.put("/settings")
def settings(request: Request, body: SettingsIn) -> dict:
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    return _guard(_bank(request).configure, **changes)
