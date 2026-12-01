"""Adapt brain operations to one app instance's data directory."""

from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import unquote

from ._operations import Unavailable, _missing, component

_ENTITY_PREFIX = "hoard://mopple/entity/"


@contextmanager
def _brain(context, args):
    if args.scope and (
        args.scope.sphere != "personal" or args.scope.project is not None or args.scope.world is not None
    ):
        raise Unavailable("This brain operation currently supports only the default personal scope.")
    host = component("brain.host", "The brain is not installed.")
    bind = getattr(host, "use_data_dir", None)
    if bind is None and Path(host.data_dir()).resolve() != context.data_dir:
        raise Unavailable("The brain cannot bind to this Mopple instance's data directory.")
    with bind(context.data_dir) if bind else nullcontext():
        db = component("brain.db", "The brain database is not installed.")
        if not Path(db.db_path()).resolve().is_relative_to(context.data_dir):
            raise Unavailable("The brain database must be inside this Mopple instance's data directory.")
        owner = host.owner_id()
        vault = component("brain.vault", "The brain vault is not installed.")
        root = Path(vault.vault_root(owner)).resolve()
        if not root.is_relative_to(context.data_dir):
            raise Unavailable("The brain vault must be inside this Mopple instance's data directory.")
        yield owner, vault, root


def _note_path(vault, root, owner, raw_path):
    path = vault.validate_path(raw_path)
    if not Path(vault.abs_path(owner, path)).resolve().is_relative_to(root):
        raise ValueError("The note path must stay inside the instance's vault.")
    return path


async def ask(context, args):
    with _brain(context, args) as (owner, _, _):
        graph = component("brain.graph_ask", "The brain graph question service is not installed.")
        answer = await graph.ask(owner, args.question)
    status = answer["status"]
    if status == "degraded" and not answer["answer"]:
        if answer.get("fragments"):
            return {**answer, "ok": False, "kind": "tool_error",
                    "error": "The fallback search found fragments, but the model did not answer."}
        return {**answer, "ok": False, "kind": "not_found",
                "error": "The fallback search found no matching fragments."}
    if status in {"ok", "degraded"}:
        return {"ok": True, **answer}
    kind = {"no_model": "not_available", "empty": "not_found"}.get(status, "tool_error")
    return {"ok": False, "kind": kind, **answer}


def note_read(context, args):
    with _brain(context, args) as (owner, vault, root):
        notes = component("brain.notes", "The brain note service is not installed.")
        path = _note_path(vault, root, owner, args.path)
        try:
            return {"ok": True, "note": notes.read_note(owner, path)}
        except FileNotFoundError:
            return _missing("No note matches that vault path.")


def note_write(context, args):
    with _brain(context, args) as (owner, vault, root):
        notes = component("brain.notes", "The brain note service is not installed.")
        path = _note_path(vault, root, owner, args.path)
        return {"ok": True, **notes.write_note(owner, path, args.content)}


def entity_profile(context, args):
    if args.believed_at is not None:
        raise Unavailable("Recorded-time snapshots are available for store facts, not brain entity profiles.")
    with _brain(context, args) as (owner, _, _):
        entities = component("brain.entities", "The brain entity index is not installed.")
        query = args.name_or_uri
        if query.startswith(_ENTITY_PREFIX):
            entity = entities.get_entity(unquote(query[len(_ENTITY_PREFIX):]))
        elif query.startswith("hoard://"):
            entity = None
        else:
            entity = entities.find_entity(owner, query)
        if entity is None or entity["owner"] != owner or entity.get("hidden"):
            return _missing("No visible brain entity matches that name or URI.")
        profile = entities.profile(entity["id"], as_of=args.as_of)
    return {"ok": True, "uri": _ENTITY_PREFIX + entity["id"], **profile}


def timeline(context, args):
    profile = entity_profile(context, args)
    if not profile["ok"]:
        return profile
    events = profile["timeline"][-args.limit:][::-1]
    return {"ok": True, "uri": profile["uri"], "events": events}


def review(context, args):
    with _brain(context, args) as (owner, _, _):
        review = component("brain.review", "The brain review queue is not installed.")
        overview = review.overview(owner)
    overview["contradictions"] = overview["contradictions"][:args.limit]
    overview["expired"] = overview["expired"][:args.limit]
    return {"ok": True, **overview}
