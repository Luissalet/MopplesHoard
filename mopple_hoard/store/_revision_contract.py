"""Revision reference arguments shared by HTTP and MCP."""

from typing import Literal

from pydantic import BaseModel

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


class DerivativeFields(BaseModel):
    source: ReferenceQuery
    relation: RevisionRelation | None = None
    cursor: str | None = None
    limit: int = 30
    direction: Literal["outgoing", "incoming", "both"] = "outgoing"
