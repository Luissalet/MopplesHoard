"""Revision reference arguments shared by HTTP and MCP."""

from typing import Any, Literal

from pydantic import BaseModel, Field

RevisionRelation = Literal["derived_from", "cites", "supersedes"]


class ReferenceQuery(BaseModel):
    uri: str
    revision: str | None = None
    locator: str | None = None


class RevisionRef(ReferenceQuery):
    revision: str


class RevisionLinkFields(BaseModel):
    request_id: str
    source: RevisionRef
    result: RevisionRef
    relation: RevisionRelation


class ImpactSearch(BaseModel):
    """``uri``: a hoard:// address, the path or name of a file, or a title. Without it, the sources that changed after
    something was made from them."""
    uri: str
    revision: str | None = None
    locator: str | None = None
    scope: dict[str, str | None] | None = None
    depth: int = Field(default=6, ge=1, le=12)
    limit: int = Field(default=300, ge=1, le=1000)
    assume_changed: bool = False
    only_pending: bool = False


class UpdatedFields(BaseModel):
    work_uri: str
    source_uri: str
    request_id: str | None = None


class DerivativeFields(BaseModel):
    source: ReferenceQuery
    relation: RevisionRelation | None = None
    cursor: str | None = None
    limit: int = 30
    direction: Literal["outgoing", "incoming", "both"] = "outgoing"


class RunCheck(BaseModel):
    key: str
    field: str
    op: Literal["eq", "contains", "gte"]
    expected: Any
    passed: bool


class ProcedureExampleFields(BaseModel):
    request_id: str
    goal: str
    result_kind: str
    procedure: RevisionRef
    run: RevisionRef
    output: RevisionRef
    checks: list[RunCheck]


class ProcedureSearchFields(BaseModel):
    goal: str = ""
    result_kind: str | None = None
    limit: int = 20


class RefStatusFields(BaseModel):
    refs: list[ReferenceQuery]


class ImpactFields(BaseModel):
    source: RevisionRef
