"""Keep something in the memory from the interface: ``POST /api/keep`` (JSON) and ``POST /api/keep/file`` (the file's bytes)."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from ..brain.db import clean_text
from ..keep import keep
from ..store.routes import get_store

router = APIRouter(prefix="/api/keep", tags=["keep"])


class KeepWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field("", max_length=400_000)
    url: str = Field("", max_length=4000)
    title: str = Field("", max_length=300)
    origin: str = Field("", max_length=2000)

    @field_validator("text", "title", mode="before")
    @classmethod
    def _readable(cls, value):
        return clean_text(value) if isinstance(value, str) else value


async def _keep(request: Request, **fields) -> dict:
    try:
        return await run_in_threadpool(keep, get_store(request), request.app.state.settings.data_dir, **fields)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("")
async def keep_post(request: Request, body: KeepWrite) -> dict:
    return await _keep(request, **body.model_dump())


@router.post("/file")
async def keep_file_post(request: Request, name: str, title: str = "") -> dict:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", Path(name).name).strip() or "documento.txt"
    clean = Path(clean).stem[:80].rstrip() + Path(clean).suffix[:16]
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / clean
        with open(path, "wb") as file:
            async for chunk in request.stream():
                file.write(chunk)
        return await _keep(request, path=str(path), title=title)
