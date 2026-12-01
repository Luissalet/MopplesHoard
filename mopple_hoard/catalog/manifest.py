"""Validation shared by manifest readers and source registration."""

import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def fold_identifier(value: str) -> str:
    return value.translate(_ASCII_LOWER)


def _nonblank(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("must be nonblank and contain no NUL")
    return value


Name = Annotated[str, AfterValidator(_nonblank)]
SourceId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")]


class CatalogDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    engine: Literal["sqlite", "duckdb"]
    path: Name
    tables: list[Name] = Field(min_length=1)
    hidden_columns: list[Name] = Field(default_factory=list)

    @field_validator("path")
    @classmethod
    def path_template(cls, value: str) -> str:
        rest = re.sub(r"^\{DATA_DIR\}(?=[/\\]|$)", "", value)
        if "{" in rest or "}" in rest:
            raise ValueError("{DATA_DIR} is the only supported placeholder and must lead the path")
        return value

    @field_validator("tables")
    @classmethod
    def unique_tables(cls, values: list[str]) -> list[str]:
        if len(values) != len({fold_identifier(value) for value in values}):
            raise ValueError("table and view names must be distinct")
        return values

    @field_validator("hidden_columns")
    @classmethod
    def qualified_columns(cls, values: list[str]) -> list[str]:
        for value in values:
            table, separator, column = value.rpartition(".")
            if not separator or not table.strip() or not column.strip():
                raise ValueError("use table.column or schema.table.column")
        return values


class KnowledgeManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    writes: list[Name] = Field(default_factory=list)
    catalog: CatalogDeclaration | None = None
    events: list[Name] = Field(default_factory=list)

    @field_validator("catalog")
    @classmethod
    def catalog_when_present(cls, value: CatalogDeclaration | None) -> CatalogDeclaration:
        if value is None:
            raise ValueError("catalog must be an object when present")
        return value


def validate_x_knowledge(manifest: dict) -> dict | None:
    """Return a normalized x-knowledge declaration, if present, without opening files."""
    if "x-knowledge" not in manifest:
        return None
    return KnowledgeManifest.model_validate(manifest["x-knowledge"]).model_dump(exclude_none=True)


def resolve_source_path(declaration: CatalogDeclaration, source_data_dir: str | Path | None) -> Path:
    value = declaration.path
    from_data_dir = value.startswith("{DATA_DIR}")
    if from_data_dir:
        value = value.removeprefix("{DATA_DIR}").lstrip("/\\")
    path = Path(value)
    if from_data_dir or not path.is_absolute():
        if source_data_dir is None or not Path(source_data_dir).is_absolute():
            raise ValueError("relative source paths require an absolute source_data_dir")
        if path.anchor:
            raise ValueError("use a fully qualified absolute path or a path relative to source_data_dir")
        path = Path(source_data_dir) / path
    return path.resolve(strict=True)
