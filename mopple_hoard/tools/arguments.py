"""Argument schemas for the shared agent tool routes."""

from typing import Annotated, Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1)]
Limit = Annotated[int, Field(ge=1, le=100)]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Scope(Arguments):
    sphere: Literal["personal", "work", "freelance"] = "personal"
    project: str | None = None
    world: str | None = None


class Scoped(Arguments):
    scope: Scope | None = None


class Item(Scoped):
    uri: Text
    kind: Text
    title: Text
    text: str = ""
    source: Any = None
    valid_from: str | None = None
    valid_to: str | None = None
    meta: dict[str, Any] | None = None
    by_app: str | None = None
    idempotency_key: str | None = None


class Remember(Arguments):
    item: Item
    idempotency_key: str | None = None

    @model_validator(mode="before")
    @classmethod
    def accept_item_fields(cls, value):
        if isinstance(value, dict) and "item" not in value:
            return {"item": value}
        return value


class Fact(Scoped):
    entity_uri: Text = Field(validation_alias=AliasChoices("entity_uri", "entity"))
    attribute: Text
    value: Any
    valid_from: str | None = None
    valid_to: str | None = None
    evidence: Any = None
    source: Any = None
    by_app: str | None = None
    idempotency_key: str | None = None



class Relate(Scoped):
    from_uri: Text = Field(validation_alias=AliasChoices("from_uri", "a"))
    to_uri: Text = Field(validation_alias=AliasChoices("to_uri", "b"))
    rel: Text
    from_label: str = Field("", validation_alias=AliasChoices("from_label", "label"))
    to_label: str = ""
    by_app: str = ""
    source: Any = None
    valid_from: str | None = None
    valid_to: str | None = None
    idempotency_key: str | None = None


class Recall(Scoped):
    query: Text
    kinds: list[Text] | None = None
    as_of: str | None = None
    limit: Limit = 10
    source_app: str | None = None


class Ask(Scoped):
    question: Text


class URI(Scoped):
    uri: Text
    as_of: str | None = None


class Around(URI):
    depth: Annotated[int, Field(ge=0, le=3)] = 1


class Where(Scoped):
    thing: Text = Field(validation_alias=AliasChoices("thing", "uri"))
    as_of: str | None = None


class Entity(Scoped):
    name_or_uri: Text = Field(validation_alias=AliasChoices("name_or_uri", "uri", "name"))
    as_of: str | None = None
    believed_at: str | None = None


class Timeline(Entity):
    limit: Limit = 30


class NoteRead(Scoped):
    path: Text


class NoteWrite(NoteRead):
    content: str


class Chunk(Arguments):
    locator: Text
    text: str


class Ingest(Scoped):
    path_or_url: Text | None = None
    uri: Text | None = None
    title: Text | None = None
    origin: Any = None
    chunks: list[Chunk] | None = None
    by_app: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    idempotency_key: str | None = None


class Recommend(Scoped):
    context: dict[str, Any]
    limit: Limit = 10


class Shelf(Scoped):
    name: Text | None = None


class Review(Scoped):
    entity_uri: Text | None = None
    limit: Limit = 20


class Catalog(Arguments):
    source: Text | None = None


class Term(Arguments):
    term: Text


class Query(Scoped):
    question: Text


class Gaps(Scoped):
    limit: Limit = 20


class EmbedTexts(Arguments):
    texts: list[str]
    kind: Literal["document", "query"] = "document"
    normalize: bool = True


class EmbedQuery(Arguments):
    text: str
    normalize: bool = True
