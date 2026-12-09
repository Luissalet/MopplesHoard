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


class Feedback(Arguments):
    uri: Text
    outcome: Literal["used", "helpful", "unhelpful"]
    actor: str = "agent"
    note: str = ""
    by_app: str | None = None
    idempotency_key: str | None = None


class Visibility(Scoped):
    uri: Text = Field(validation_alias=AliasChoices("uri", "thing"))
    by_app: str | None = None
    idempotency_key: str | None = None


class Declare(Arguments):
    catalog: dict[str, Any]
    app: str = ""
    source_id: str = ""
    data_dir: str = ""
    idempotency_key: str | None = None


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
    granularity: Literal["document", "passage"] = Field(
        default="document",
        description="document: each document once, citing its best passage. passage: rank the passages themselves "
                    "(fragments, and items without fragments); each hit adds chunk_uri, and also_in lists the other "
                    "documents that hold the same passage text.")
    per_document: Annotated[int, Field(ge=1, le=20)] = Field(
        default=2, description="With granularity=passage, the most passages listed from one document.")
    match: Literal["any", "all", "text"] | None = Field(
        default=None,
        description="any (default): any word, plus hits close in meaning. all: every content word must appear in "
                    "the item's text or title, or within one fragment. text: at least one content word must appear. "
                    "With all and text, meaning and links only reorder; a query without any match gives no hits. "
                    "Content words leave out common English and Spanish words such as the, of, de, la, que.")
    order: Literal["relevance", "recent"] | None = Field(
        default=None, description="relevance (default), or recent: the same hits, newest valid_from first.")
    offset: Annotated[int, Field(ge=0)] | None = Field(
        default=None, description="Hits to skip, to page through the results. Naming match, order or offset adds "
                                  "total (hits in the whole list) and has_more to the answer.")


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
    sql: str = ""


class OntologyAct(Arguments):
    action: Literal["status", "sync", "compile", "terms", "joins", "sql", "review"] = "status"
    what: Literal["term", "join", "sql"] | None = None
    id: str = ""
    state: Literal["proposed", "ratified", "rejected"] | None = None
    source: str = ""
    describe: bool = True


class Gaps(Scoped):
    limit: Limit = 20


class EmbedTexts(Arguments):
    texts: list[str]
    kind: Literal["document", "query"] = "document"
    normalize: bool = True


class EmbedQuery(Arguments):
    text: str
    normalize: bool = True


Outcome = Literal["used", "helpful", "unhelpful"]
SkillState = Literal["candidate", "shelved", "retired"]


class SkillsRecommend(Arguments):
    need: Text = Field(validation_alias=AliasChoices("need", "task", "query"))
    app: str = ""
    actor: str = ""
    limit: Annotated[int, Field(ge=1, le=25)] = 5
    include_candidates: bool = True


class SkillsSearch(Arguments):
    query: str = ""
    tags: list[Text] = []
    category: str = ""
    state: Literal["", "candidate", "shelved", "retired"] = ""
    source: str = ""
    app: str = ""
    limit: Limit = 20
    offset: Annotated[int, Field(ge=0)] = 0


class SkillRead(Arguments):
    slug: Text
    file: str = ""
    actor: str = ""
    app: str = ""


class SkillFeedback(Arguments):
    slug: Text
    outcome: Outcome
    need: str = ""
    note: str = ""
    actor: str = ""
    app: str = ""


class SkillsTags(Arguments):
    facet: str = ""
    lang: Literal["en", "es"] = "en"
    limit: Annotated[int, Field(ge=1, le=1000)] = 200


class SkillSave(Arguments):
    name: Text
    description: Text
    body: Text
    tags: list[Text] = []
    category: str = ""
    apps: list[Text] = []


class SkillCurate(Arguments):
    slug: Text
    state: SkillState | None = None
    category: str | None = None
    add_tags: list[Text] = []
    remove_tags: list[Text] = []
    duplicate_of: str | None = None


class SkillsSources(Arguments):
    action: Literal["list", "add", "scan", "remove"] = "list"
    kind: Literal["folder", "github"] | None = None
    location: str = ""
    label: str = ""
    license: str = ""
    state: Literal["candidate", "shelved"] = "candidate"
    source_id: str = ""
    force: bool = False


class SkillsGaps(Arguments):
    limit: Limit = 30


class SkillExport(Arguments):
    slug: Text
    folder: Text


class SkillsReview(Arguments):
    limit: Annotated[int, Field(ge=1, le=200)] = 25


class SkillsForApp(Arguments):
    app: str = ""
    limit: Annotated[int, Field(ge=0, le=25)] = 8


class SourcesRefresh(Arguments):
    action: Literal["status", "run"] = "status"
    only: list[Text] | None = None
    force: bool = False


class SkillAssign(Arguments):
    app: Text
    slug: Text
    on: bool = True
    export: bool = False
