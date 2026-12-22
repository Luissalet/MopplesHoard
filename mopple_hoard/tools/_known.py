"""Agent tools over what is known about a thing, and to keep new things."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from ..known.routes import KnownRead, NoteWrite, SettleWrite, ask
from .arguments import Arguments


class Known(KnownRead):
    format: Literal["json", "markdown"] = Field("json", description="markdown: a dossier with its sources")


class Keep(Arguments):
    """One of text, path, url, quote or contact."""
    text: str = Field("", max_length=400_000)
    path: str = Field("", max_length=2000, description="File on this computer: PDF, DOCX, EPUB, ODT, PPTX, HTML, Markdown, text")
    url: str = Field("", max_length=4000, description="Web page to read")
    quote: dict[str, Any] | None = Field(None, description="{uri, title, text, locator?}: a passage with its source")
    contact: dict[str, Any] | None = Field(None, description="{name, phone?, email?, organization?, role?, notes?}")
    title: str = Field("", max_length=300)
    origin: str | dict[str, Any] = Field("", description="hoard:// address it comes from, or {uri, revision}")


class EntitySave(Arguments):
    name: str = Field(min_length=1, max_length=200)
    type: Literal["person", "project", "organization", "place", "tool", "concept", "event", "other"] = "other"
    aliases: list[str] = []
    summary: str = Field("", max_length=4000)
    relations: list[dict[str, Any]] = Field([], description="[{rel, value | to, to_type?, valid_from?, valid_until?}], such as works_at, lives_in, phone")
    mentions: list[str] = Field([], description="Notes that name it: note:<path>")


def _usual(uri: str, lang: str) -> list[str]:
    """What the person keeps and discards when somebody changes this thing: the Hub learns it from their decisions."""
    from ..hoard_link import fam_taste
    said = fam_taste.brief(uri, lang=lang, timeout=1.0) if uri else None
    return [line[2:] for line in said["text"].splitlines() if line.startswith("- ")] if said else []


def known(context, args):
    from ..known import markdown
    from ._caller import caller

    if args.exclude_app is None and caller.get() not in ("", "faustus", "hoardhub", "mopple"):
        args.exclude_app = caller.get()
    found = ask(context.store, context.data_dir, args)
    if not args.parts or "prefers" in args.parts:
        usual = _usual(args.uri, args.lang)
        if usual:
            found["prefers"] = usual
    if args.format == "markdown":
        return {"ok": True, "title": found["title"], "markdown": markdown(found, args.lang), "took_ms": found["took_ms"]}
    return found


def note(context, args):
    from ..known import note as write
    from ._caller import caller
    return {"ok": True, "note": write(context.store, **args.model_dump(), by_app=caller.get())}


def settle(context, args):
    from ..known import settle as write
    from ._caller import caller
    return {"ok": True, **write(context.store, **args.model_dump(), by_app=caller.get())}


def keep(context, args):
    from ..keep import keep as write
    return {"ok": True, "kept": write(context.store, context.data_dir, **args.model_dump())}


def entity_save(context, args):
    from ..keep import keep_entity
    return {"ok": True, "entity": keep_entity(context.data_dir, **args.model_dump())}


TOOLS = (
    ("mopple_known", "What is already known about a thing or a text: names, facts, clashes, links, notes, how the person wants it / Qué se sabe ya de algo", Known, known),
    ("mopple_note", "File a note about a thing of any app; it shows wherever that thing is open / Apuntar algo sobre una cosa", NoteWrite, note),
    ("mopple_settle", "Say which of two clashing figures holds / Decir qué dato vale cuando dos no cuadran", SettleWrite, settle),
    ("mopple_keep", "Keep a text, passage, file, page or contact in the memory / Guardar algo en la memoria", Keep, keep),
    ("mopple_entity_save", "Create or complete a person, place, project or thing / Crear o completar una persona, lugar, proyecto o cosa",
     EntitySave, entity_save),
)
