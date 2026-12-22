"""HTTP entry points of what is known about a thing."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import known, markdown, note, settle
from ..hoard_link import fam_known
from ..store.routes import Scope, get_store

router = APIRouter(prefix="/api/known", tags=["known"])
Part = Literal["names", "facts", "differs", "links", "mentions", "ahead", "notes", "prefers"]


class KnownRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uri: str = Field("", max_length=2000, description="hoard:// address of the thing on screen")
    title: str = Field("", max_length=600)
    text: str = Field("", max_length=200_000, description="What is on screen, also unsaved; left out, the memory's own copy is read")
    scope: Scope | None = Field(None, description="Stay in this sphere, project or world; by default the sphere of the thing")
    parts: list[Part] | None = None
    limit: int = Field(6, ge=1, le=30)
    exclude_app: str | list[str] | None = Field(None, description="Leave out passages of this app (the one asking)")
    lang: Literal["es", "en"] = "es"


class NoteWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uri: str = Field(min_length=1, max_length=2000, description="hoard:// address of the thing the note is about")
    text: str = Field(min_length=1, max_length=20_000)
    title: str = Field("", max_length=300)
    about: str = Field("", max_length=300, description="Title of that thing, when the memory may not hold it")


class SettleWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=80, description="The figure, as differs names it (budget, rent, delivery...)")
    value: str = Field(min_length=1, max_length=300)
    uris: list[str] = Field(min_length=1, max_length=20, description="The things it is about: the one on screen and the one it was read in")
    source: str = Field("", max_length=2000, description="hoard:// address where that value is written")


def ask(store, data_dir, args: KnownRead) -> dict:
    return known(store, data_dir, uri=args.uri, title=args.title, text=args.text, parts=args.parts, limit=args.limit, lang=args.lang,
                 scope=args.scope.model_dump() if args.scope else None, exclude_app=args.exclude_app)


async def _run(work, *args, **kwargs) -> Any:
    try:
        return await run_in_threadpool(work, *args, **kwargs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("")
async def known_post(request: Request, body: KnownRead) -> dict:
    return await _run(ask, get_store(request), request.app.state.settings.data_dir, body)


@router.get("/markdown")
async def known_markdown(request: Request, uri: str, lang: Literal["es", "en"] = "es") -> dict:
    found = await _run(ask, get_store(request), request.app.state.settings.data_dir, KnownRead(uri=uri, lang=lang, limit=12))
    return {"uri": uri, "title": found["title"], "markdown": markdown(found, lang)}


@router.post("/note")
async def note_post(request: Request, body: NoteWrite) -> dict:
    return await _run(note, get_store(request), **body.model_dump())


@router.post("/settle")
async def settle_post(request: Request, body: SettleWrite) -> dict:
    return await _run(settle, get_store(request), **body.model_dump())


def install_family(app, store_of) -> None:
    """The routes of the shared panel (``<hoard-known>``), answered by this memory itself instead of through the Hub."""
    data_dir = app.state.settings.data_dir

    def attempt(work):
        try:
            return work()
        except ValueError as exc:
            return {"ok": False, "reason": "invalid_arguments", "error": str(exc)}

    def answer(*, uri="", title="", text="", scope=None, parts=None, limit=6, lang="es", timeout_s=0):
        wanted = scope if isinstance(scope, dict) else None
        return attempt(lambda: known(store_of(), data_dir, uri=uri, title=title, text=text, scope=wanted, parts=parts, limit=limit, lang=lang))

    fam_known.install_fastapi(
        app, ask=answer,
        write_note=lambda uri, text, about="": attempt(lambda: {"ok": True, "note": note(store_of(), uri=uri, text=text, about=about)}),
        write_settle=lambda label, value, uris, source="": attempt(
            lambda: {"ok": True, **settle(store_of(), label=label, value=value, uris=uris, source=source)}))
