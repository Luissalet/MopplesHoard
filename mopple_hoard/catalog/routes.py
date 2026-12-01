"""HTTP entry points for declaring and reading catalog snapshots."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError

from .manifest import CatalogDeclaration, Name, SourceId, validate_x_knowledge
from .repository import Catalog, open_catalog

router = APIRouter(prefix="/api/catalog", tags=["catalog"])


class RegisterSource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source_id: SourceId
    catalog: CatalogDeclaration
    source_data_dir: Name | None = None


def _catalog(request: Request) -> Catalog:
    return open_catalog(request.app.state.settings.data_dir)


CatalogDependency = Annotated[Catalog, Depends(_catalog)]


@router.post("/sources")
def register_source(body: RegisterSource, catalog: CatalogDependency) -> dict:
    try:
        return catalog.register_source(body.source_id, body.catalog, source_data_dir=body.source_data_dir)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/sources")
def list_sources(catalog: CatalogDependency) -> dict:
    return {"sources": catalog.list_sources()}


@router.get("/sources/{source_id}")
def get_source(source_id: str, catalog: CatalogDependency) -> dict:
    source = catalog.get_source(source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source is not registered")
    return source


@router.post("/validate-manifest")
def validate_manifest(manifest: dict) -> dict:
    try:
        return {"x-knowledge": validate_x_knowledge(manifest)}
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail=exc.errors(include_url=False, include_context=False, include_input=False),
        ) from exc
