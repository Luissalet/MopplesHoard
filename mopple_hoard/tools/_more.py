"""More agent tools and their screens' HTTP routes: the recall quality bench and skill drafts from saved sources.

They are mounted by ``install_more`` right after the main catalogue, before the family contract is installed, so the
contract lists them with the others (``/api/agent/tools``) and the MCP bridge serves them.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from .arguments import Arguments

__all__ = ["install_more", "router"]

router = APIRouter(prefix="/api/quality", tags=["quality"])


class RecallQuality(Arguments):
    action: Literal["run", "list", "get", "compare", "delete"] = "list"
    label: str = Field("", max_length=200, description="run: what changed before this run (model, index, import)")
    embedder: Literal["instance", "none"] = "instance"
    modes: list[Literal["hybrid", "text", "meaning", "phrase"]] | None = None
    run_id: str = Field("", max_length=80, description="get/delete: the run")
    before: str = Field("", max_length=80, description="compare: the earlier run")
    after: str = Field("", max_length=80, description="compare: the later run")
    limit: int = Field(10, ge=1, le=100)


class SkillDraft(Arguments):
    action: Literal["sources", "create", "list", "get", "update", "check", "regenerate", "publish", "discard"] = "list"
    query: str = Field("", max_length=300, description="sources: words to find a saved source")
    uri: str = Field("", max_length=600, description="create: hoard:// URI of a saved item (video digest, document...)")
    path: str = Field("", max_length=600, description="create: absolute path of a file or folder of notes")
    focus: str = Field("", max_length=600, description="create/regenerate: what the skill should be about")
    lang: Literal["es", "en"] = "es"
    draft_id: str = Field("", max_length=20)
    name: str | None = Field(None, max_length=200)
    description: str | None = Field(None, max_length=1000)
    body: str | None = Field(None, max_length=60000)
    tags: list[str] | None = None
    category: str = ""
    apps: list[str] = []
    state: str = ""
    limit: int = Field(20, ge=1, le=60)


def _quality():
    from ..store import quality
    return quality


def _brief_run(record: dict) -> dict:
    """A run for an agent: each mode's numbers and only the questions that went wrong."""
    modes = {}
    for mode, value in (record.get("modes") or {}).items():
        wrong = [{k: q.get(k) for k in ("key", "query", "top", "rr", "forbidden", "other_sphere", "ended", "error")}
                 for q in value.get("questions") or []
                 if (q.get("expected") and not q.get("hit5")) or q.get("forbidden") or q.get("other_sphere")
                 or q.get("ended") or q.get("error")]
        modes[mode] = {"summary": value.get("summary"), "wrong": wrong}
    return {k: record.get(k) for k in ("id", "label", "at", "embedder", "model", "vectors", "corpus", "k")} | {
        "modes": modes}


def recall_quality(data_dir, args: RecallQuality) -> dict:
    quality = _quality()
    try:
        if args.action == "run":
            record = quality.run(data_dir, label=args.label, embedder=args.embedder,
                                 modes=args.modes or quality.MODES)
            return {"ok": True, "run": _brief_run(record)}
        if args.action == "list":
            return {"ok": True, "runs": quality.runs(data_dir, args.limit), "corpus": quality.corpus_size()}
        if args.action == "get":
            return {"ok": True, "run": quality.get(data_dir, args.run_id)}
        if args.action == "delete":
            return {"ok": True, "deleted": quality.remove(data_dir, args.run_id)}
        if not args.before or not args.after:
            raise ValueError("compare needs before and after run ids (see action list).")
        return {"ok": True, **quality.compare(data_dir, args.before, args.after)}
    except KeyError as exc:
        return {"ok": False, "kind": "not_found", "error": f"No such run: {exc.args[0] if exc.args else ''}"}


def _draft_brief(draft: dict) -> dict:
    keep = ("id", "state", "name", "description", "tags", "body", "warnings", "model", "read", "source", "slug",
            "focus", "linked")
    return {k: draft[k] for k in keep if k in draft}


def skill_draft(drafts, args: SkillDraft) -> dict:
    try:
        if args.action == "sources":
            return {"ok": True, "sources": drafts.sources(args.query, args.limit)}
        if args.action == "list":
            return {"ok": True, "drafts": drafts.list(args.state)}
        if args.action == "create":
            draft = drafts.create(uri=args.uri.strip(), path=args.path.strip(), focus=args.focus, lang=args.lang)
            return {"ok": True, "draft": _draft_brief(draft),
                    "next": "Read it, fix it with action update, then publish it (or discard it)."}
        if not args.draft_id:
            raise ValueError("Name the draft with draft_id (see action list).")
        if args.action == "get":
            return {"ok": True, "draft": drafts.get(args.draft_id)}
        if args.action == "update":
            return {"ok": True, "draft": _draft_brief(drafts.update(
                args.draft_id, name=args.name, description=args.description, body=args.body, tags=args.tags))}
        if args.action == "check":
            return {"ok": True, **drafts.check(args.draft_id)}
        if args.action == "regenerate":
            return {"ok": True, "draft": _draft_brief(drafts.regenerate(
                args.draft_id, focus=args.focus if args.focus else None))}
        if args.action == "publish":
            out = drafts.publish(args.draft_id, category=args.category, apps=args.apps, tags=args.tags)
            return {"ok": True, "draft": _draft_brief(out["draft"]),
                    "skill": {k: out["skill"].get(k) for k in ("slug", "name", "state", "tags")}}
        return {"ok": True, "draft": _draft_brief(drafts.discard(args.draft_id))}
    except KeyError as exc:
        return {"ok": False, "kind": "not_found", "error": f"Not found: {exc.args[0] if exc.args else ''}"}


def install_more(app) -> None:
    """Mount the agent tools of this module and the quality screen's routes."""
    from ..skillbank.routes import drafts_of
    data_dir = app.state.settings.data_dir

    async def mopple_recall_quality(args: RecallQuality) -> dict:
        """Recall quality bench: run, list, read or compare scored runs (hit@k, MRR, sphere leaks, latency) / Banco
        de calidad del recuerdo: lanzar, listar, leer o comparar pasadas."""
        try:
            return await run_in_threadpool(recall_quality, data_dir, args)
        except ValueError as exc:
            return {"ok": False, "kind": "invalid_arguments", "error": str(exc)}

    async def mopple_skill_draft(args: SkillDraft) -> dict:
        """Draft a skill from a saved book, notes, video digest, article or podcast, review and publish it / Borrador
        de skill desde una fuente guardada, revisarlo y publicarlo."""
        try:
            return await run_in_threadpool(skill_draft, drafts_of(app), args)
        except ValueError as exc:
            return {"ok": False, "kind": "invalid_arguments", "error": str(exc)}

    for endpoint, schema in ((mopple_recall_quality, RecallQuality), (mopple_skill_draft, SkillDraft)):
        endpoint.__annotations__["args"] = schema
        endpoint.__annotations__["return"] = dict
        app.add_api_route(f"/api/agent/{endpoint.__name__}", endpoint, methods=["POST"])
    app.include_router(router)


def _data_dir(request: Request):
    return request.app.state.settings.data_dir


@router.get("/runs")
def quality_runs(request: Request, limit: int = Query(30, ge=1, le=200)) -> dict:
    quality = _quality()
    return {"runs": quality.runs(_data_dir(request), limit), "corpus": quality.corpus_size(), "modes": quality.MODES}


@router.post("/runs")
def quality_run(request: Request, body: RecallQuality) -> dict:
    return _quality().run(_data_dir(request), label=body.label, embedder=body.embedder,
                          modes=body.modes or _quality().MODES)


@router.get("/runs/{run_id}")
def quality_get(request: Request, run_id: str) -> dict:
    try:
        return _quality().get(_data_dir(request), run_id)
    except KeyError as exc:
        raise HTTPException(404, "No such run") from exc


@router.delete("/runs/{run_id}")
def quality_delete(request: Request, run_id: str) -> dict:
    try:
        return {"deleted": _quality().remove(_data_dir(request), run_id)}
    except KeyError as exc:
        raise HTTPException(404, "No such run") from exc


@router.get("/compare")
def quality_compare(request: Request, before: str, after: str) -> dict:
    try:
        return _quality().compare(_data_dir(request), before, after)
    except KeyError as exc:
        raise HTTPException(404, "No such run") from exc
