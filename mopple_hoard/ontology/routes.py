"""HTTP for the ontology: ``/api/ontology/*``."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from . import QueryError, open_ontology

router = APIRouter(prefix="/api/ontology", tags=["ontology"])


def ontology_of(app):
    found = getattr(app.state, "ontology", None)
    if found is None:
        from ..skillbank._embedder import default_embedder
        found = app.state.ontology = open_ontology(app.state.settings.data_dir, embedder=default_embedder())
    return found


def _chat():
    from ..hoard_link import family
    return family.chat


class RunIn(BaseModel):
    sql: str = ""
    question: str = ""


class ReviewIn(BaseModel):
    what: str
    id: str
    state: str
    name: str | None = None
    name_es: str | None = None
    description: str | None = None
    synonyms: list[str] | None = None


@router.get("/stats")
def stats(request: Request) -> dict:
    return ontology_of(request.app).stats()


@router.get("/terms")
def terms(request: Request, q: str = "", state: str = "", kind: str = "", source: str = "",
          limit: int = Query(200, ge=1, le=1000)) -> dict:
    ontology = ontology_of(request.app)
    return {"terms": ontology.find(q, min(limit, 50)) if q.strip() else ontology.terms(state=state, kind=kind, source=source, limit=limit)}


@router.get("/term")
def term(request: Request, q: str) -> dict:
    return ontology_of(request.app).term(q)


@router.get("/joins")
def joins(request: Request, state: str = "") -> dict:
    return {"joins": ontology_of(request.app).joins(state=state)}


@router.get("/sql")
def reviewed_sql(request: Request, state: str = "") -> dict:
    return {"sql": ontology_of(request.app).reviewed_sql(state)}


@router.post("/compile")
def compile_(request: Request, describe: bool = True) -> dict:
    from ._model import describer
    ontology = ontology_of(request.app)
    report = ontology.compile()
    return {**report, "describing": describe and (ontology.describe_in_background(describer(_chat())) or True)}


@router.post("/sync")
def sync(request: Request, describe: bool = True) -> dict:
    """Read the declarations in the apps' manifests, profile their tables and recompile."""
    from . import _family
    from ._model import describer
    ontology = ontology_of(request.app)
    report = _family.sync_catalogs(ontology)
    return {**report, "describing": bool(describe and report["compiled"]) and (ontology.describe_in_background(describer(_chat())) or True)}


@router.get("/retrieve")
def retrieve(request: Request, q: str) -> dict:
    return ontology_of(request.app).retrieve(q)


@router.post("/ask")
def ask(request: Request, body: RunIn) -> dict:
    ontology = ontology_of(request.app)
    try:
        if body.sql.strip():
            return {"ok": True, **ontology.run(body.sql, question=body.question, origin="person")}
        from ._model import answer
        return answer(ontology, _chat(), body.question)
    except QueryError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/review")
def review(request: Request, body: ReviewIn) -> dict:
    try:
        return ontology_of(request.app).review(body.what, body.id, body.state, name=body.name, name_es=body.name_es,
                                               description=body.description, synonyms=body.synonyms)
    except KeyError as exc:
        raise HTTPException(404, "Nothing with that id") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
