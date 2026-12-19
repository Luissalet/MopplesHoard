"""Argument schemas for the shared agent tool routes."""

from typing import Annotated, Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StrictBool, model_validator

Text = Annotated[str, Field(min_length=1)]
Limit = Annotated[int, Field(ge=1, le=100)]


from ..store._revision_contract import DerivativeFields, ImpactFields, ImpactSearch, ProcedureExampleFields, ProcedureSearchFields, RefStatusFields, RevisionLinkFields, UpdatedFields


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LibrarySearch(Arguments):
    query: Text
    mode: Literal["hybrid", "bm25", "dense"] = "hybrid"
    limit: int = Field(default=10, ge=1, le=200)
    collection_id: int | None = None
    source: Literal["folder", "links"] | None = None
    since: str | None = None
    until: str | None = None
    expected_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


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


class Delete(Visibility):
    force: StrictBool = Field(False, description="Delete even if the item is still visible in recall.")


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


MetaValue = str | int | float | bool
#: The classic recall lists at most this many hits; the paged one (any paged option named) up to 500.
CLASSIC_LIMIT = 100


class ReadScope(Scoped):
    scope_mode: Literal["all", "sphere", "project"] | None = Field(
        default=None, description="All scopes, a whole sphere, or one project across its worlds. "
                                  "Leave out for an exact (sphere, project, world) match.")


class ProcedureSearch(ReadScope, ProcedureSearchFields):
    pass


class Recall(ReadScope):
    query: Text
    reviewed_refs: StrictBool = Field(default=False, description=(
        "Dorian only: look up reviewed claim or memory references in the personal archive. Returns IDs only."))
    kinds: list[Text] | None = None
    as_of: str | None = None
    limit: Annotated[int, Field(ge=0, le=500)] = Field(
        default=10, description="Hits to list: up to 100, or up to 500 when a paged option is named. 0 lists none: "
                                "with a paged option the answer is the count alone (total).")
    source_app: Text | list[Text] | None = Field(
        default=None, description="Only hits of this origin app, or of any of these apps (a list of up to 50).")
    granularity: Literal["document", "passage"] = Field(
        default="document",
        description="document: each document once, citing its best passage. passage: rank the passages themselves "
                    "(fragments, and items without fragments); each hit adds chunk_uri, and also_in lists the other "
                    "documents that hold the same passage text.")
    compact_source: bool = Field(default=False, description=(
        "For Chroma passages keep only the cited locator in source.chunks, preserving the original chunk ID."))
    per_document: Annotated[int, Field(ge=1, le=20)] = Field(
        default=2, description="With granularity=passage, the most passages listed from one document.")
    match: Literal["any", "all", "text", "phrase", "substring"] | None = Field(
        default=None,
        description="any (default): any word, plus hits close in meaning. all: every content word must appear in "
                    "the item's text or title, or within one fragment. text: at least one content word must appear. "
                    "phrase: the words, common ones included, one after the other in one field or fragment. "
                    "substring: every content word of 3+ characters appears inside a word (agent finds multiagent); "
                    "its index is built the first time it is asked for, and until then the call says not_available. "
                    "Except with any, meaning and links only reorder; a query without any match gives no hits. "
                    "Content words leave out common English and Spanish words such as the, of, de, la, que.")
    order: Literal["relevance", "recent"] | None = Field(
        default=None, description="relevance (default), or recent: the same hits, newest first (see order_by).")
    offset: Annotated[int, Field(ge=0)] | None = Field(
        default=None, description="Hits to skip, to page through the results. Naming match, order, offset or any "
                                  "option below gives the paged answer: total (hits in the whole list), has_more, "
                                  "terms (words used and left out) and freshness.")
    prefix: StrictBool | None = Field(
        default=None, description="With match all, text or phrase: each word also matches the start of a longer "
                                  "word (factura finds facturas).")
    with_title: StrictBool | None = Field(
        default=None, description="With match all, phrase or substring: a document's title counts as part of each "
                                  "of its fragments, so the words may be split between the title and one fragment.")
    meta: dict[str, MetaValue | list[MetaValue]] | None = Field(
        default=None, description="Only items whose meta has these top-level keys equal to the value (or to one of "
                                  "the values of a list).")
    locator_prefix: list[Text] | None = Field(
        default=None, description="Only fragments whose locator starts with one of these; hits that cite no "
                                  "fragment are left out.")
    locator_prefix_not: list[Text] | None = Field(
        default=None, description="Leave out fragments whose locator starts with one of these.")
    order_by: str | None = Field(
        default=None, description="With order recent: valid_from (default), recorded_from, or meta.<key> holding an "
                                  "ISO date (items without it come last); ties by uri.")
    freshness: StrictBool | None = Field(
        default=None, description="Add (true) or leave out (false) the freshness block: per app of the hits (or "
                                  "source_app) its newest item and its last import. Paged answers have it unless "
                                  "false.")
    dates: StrictBool | None = Field(
        default=None, description="Add (true) or leave out (false) valid_from, valid_to and recorded_from on each hit "
                                  "(the item's; a passage's document's). Paged answers have them unless false; "
                                  "the classic answer only with true.")
    facets: list[Literal["origin_app", "kind"]] | None = Field(
        default=None, description="Counts excluding history by origin_app and/or kind, in the same "
                                  "call (facets: {origin_app: {app: n}, kind: {kind: n}}). Gives the paged answer.")
    matched_terms: StrictBool | None = Field(
        default=None, description="Add to each hit matched_terms (the query words found in the text it cites) and "
                                  "matched_words (the words of that text they matched, by prefix or inside a word "
                                  "too), to highlight.")

    @model_validator(mode="after")
    def classic_limit(self):
        paged = any(getattr(self, name) is not None for name in (
            "match", "order", "offset", "prefix", "with_title", "meta", "locator_prefix", "locator_prefix_not",
            "order_by", "facets"))
        if not paged and self.limit > CLASSIC_LIMIT:
            raise ValueError(f"limit above {CLASSIC_LIMIT} needs a paged option (match, order or offset)")
        return self


class Recent(ReadScope):
    since: str | None = Field(
        default=None, description="From when: an ISO date or timestamp, or a duration back from now (30m, 12h, 7d, "
                                  "2w, P7D). Leave out for no lower bound.")
    until: str | None = Field(default=None, description="Up to this ISO timestamp (default: now and later).")
    source_app: Text | list[Text] | None = Field(
        default=None, description="Only items of this app, or of these apps (the <app> of hoard://<app>/...).")
    kinds: list[Text] | None = Field(default=None, description="Only these kinds (note, document, entity...).")
    include_operational: StrictBool = Field(
        default=False, description="Also list operational kinds (raw migration copies, refresh status, vault trash), "
                                   "left out by default.")
    as_of: str | None = Field(default=None, description="List what is valid at this time (default now).")
    limit: Annotated[int, Field(ge=0, le=500)] = 50
    offset: Annotated[int, Field(ge=0)] = 0
    group_by: Literal["app", "kind", "day", "none"] = Field(
        default="none", description="Name each item's group and order groups: day (newest first), app or kind (most "
                                    "items first); none (default) leaves items flat.")
    order_by: Literal["recorded_from", "valid_from"] = Field(
        default="recorded_from", description="Newest first by when the memory recorded it (default) or by when it "
                                             "holds (valid_from).")
    freshness: StrictBool = Field(
        default=False, description="Add per app (of the window, or source_app) its newest item in the scope and its "
                                   "last import, without a query.")
    tz_offset_minutes: Annotated[int, Field(ge=-840, le=840)] = Field(
        default=0, description="Minutes east of UTC for the days (120 for UTC+2).")
    counts: StrictBool = Field(
        default=True, description="Count the whole window (total, facets by app, kind and day, groups). False reads "
                                  "only the page; has_more stays exact.")


class Get(ReadScope):
    uris: list[Text] = Field(min_length=1, max_length=100, validation_alias=AliasChoices("uris", "uri"),
                             description="One URI or up to 100.")
    as_of: str | None = None
    include_silenced: StrictBool = False

    @model_validator(mode="before")
    @classmethod
    def one_uri(cls, value):
        if isinstance(value, dict) and isinstance(value.get("uri"), str) and "uris" not in value:
            return {**value, "uri": [value["uri"]]}
        return value


class Ask(Scoped):
    question: Text


class URI(Scoped):
    uri: Text
    as_of: str | None = None


class RefStatus(Scoped, RefStatusFields):
    pass


class RevisionLink(Scoped, RevisionLinkFields):
    pass


class RevisionImpact(Scoped, ImpactFields):
    pass


class Impact(Arguments, ImpactSearch):
    uri: str = ""


class MarkUpdated(Arguments, UpdatedFields):
    pass


class Derivatives(Scoped, DerivativeFields):
    pass


class ProcedureExample(Scoped, ProcedureExampleFields):
    pass


class DeliveryGet(Arguments):
    request_id: str = Field(min_length=1, max_length=200)


class SendReference(Scoped):
    uri: str
    project_id: str
    locator: str | None = None


class Related(Scoped):
    uri: str
    limit: int = 6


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
