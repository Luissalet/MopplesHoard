"""Agent tools of the skill bank."""

from pathlib import Path

from ._operations import Unavailable, _missing, component


def _bank(context):
    return context.bank


def _found(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except KeyError as exc:
        return _missing(f"Not in the skill bank: {exc.args[0] if exc.args else ''}")


def _brief(item):
    keep = ("slug", "name", "description", "category", "tags", "state", "trust", "source_label", "license", "reuse",
            "flags", "score", "why")
    return {k: item[k] for k in keep if k in item}


def recommend(context, args):
    out = _bank(context).recommend(args.need, app=args.app, actor=args.actor, limit=args.limit,
                                   include_candidates=args.include_candidates)
    out["items"] = [_brief(i) for i in out["items"]]
    out["next"] = "Read the one you pick with mopple_skill_read, follow it, then report with mopple_skill_feedback."
    return {"ok": True, **out}


def search(context, args):
    out = _bank(context).search(args.query, tags=args.tags, category=args.category, state=args.state,
                                source=args.source, app=args.app, limit=args.limit, offset=args.offset)
    out["items"] = [_brief(i) for i in out["items"]]
    return {"ok": True, **out}


def read(context, args):
    bank = _bank(context)
    if args.file:
        found = _found(bank.read_file, args.slug, args.file)
        return found if found.get("ok") is False else {"ok": True, "file": found}
    skill = bank.get(args.slug, actor=args.actor, app=args.app)
    if skill is None:
        return _missing("No skill has that identifier. Search with mopple_skills_search.")
    return {"ok": True, "skill": skill}


def feedback(context, args):
    found = _found(_bank(context).feedback, args.slug, args.outcome, actor=args.actor, app=args.app, need=args.need,
                   note=args.note)
    if found.get("ok") is False:
        return found
    return {"ok": True, "skill": _brief(found), "helpful": found["helpful"], "unhelpful": found["unhelpful"]}


def tags(context, args):
    bank = _bank(context)
    return {"ok": True, "facets": bank.facets(), "tags": bank.tags(args.facet, lang=args.lang)[:args.limit]}


def save(context, args):
    skill = _bank(context).write(args.name, args.description, args.body, tags=args.tags, category=args.category,
                                 apps=args.apps)
    return {"ok": True, "skill": _brief(skill)}


def curate(context, args):
    found = _found(_bank(context).curate, args.slug, state=args.state, category=args.category,
                   add_tags=args.add_tags, remove_tags=args.remove_tags, duplicate_of=args.duplicate_of)
    return found if found.get("ok") is False else {"ok": True, "skill": _brief(found)}


def sources(context, args):
    bank = _bank(context)
    if args.action == "list":
        return {"ok": True, "sources": bank.sources()}
    if args.action == "add":
        if not args.kind or not args.location:
            raise ValueError("Adding a source needs kind (folder or github) and location.")
        source = bank.add_source(args.kind, args.location, label=args.label, license=args.license, state=args.state)
        return {"ok": True, "source": bank.source(source["id"]), "scan": bank.scan(source["id"])}
    if args.action == "scan":  # without a source_id, every watched source
        return _found(lambda: {**bank.scan(args.source_id or None, force=args.force), "ok": True})
    if not args.source_id:
        raise ValueError("Name the source with source_id.")
    return _found(lambda: {"ok": True, **bank.remove_source(args.source_id)})


def gaps(context, args):
    bank = _bank(context)
    return {"ok": True, "gaps": bank.gaps(args.limit), "stats": bank.stats()}


def grow(context, _args):
    harvest = component("skillbank._harvest", "The skill bank growth cycle is not installed.")
    return {"ok": True, **harvest.cycle(_bank(context))}


def export(context, args):
    folder = Path(args.folder).expanduser()
    if not folder.is_absolute():
        raise ValueError("folder must be an absolute path on this computer.")
    found = _found(_bank(context).export, args.slug, str(folder))
    return found if found.get("ok") is False else {"ok": True, **found}


def related(context, args):
    """Knowledge and skills for a described situation."""
    need = next((str(args.context.get(k)).strip() for k in ("need", "text", "query", "task", "title")
                 if str(args.context.get(k) or "").strip()), "")
    if not need:
        raise ValueError("context needs one of: need, text, query, task or title.")
    app = str(args.context.get("app") or "")
    out = {"ok": True, "need": need}
    try:
        skills = _bank(context).recommend(need, app=app, actor=str(args.context.get("actor") or ""), limit=min(args.limit, 5))
        out["skills"] = [_brief(i) for i in skills["items"]]
    except Unavailable:
        out["skills"] = []
    scope = args.scope.model_dump() if args.scope is not None else None
    hits = context.store.recall(need, scope=scope, limit=args.limit)
    out["knowledge"] = [h for h in hits if h.get("kind") != "skill"]
    return out


def review(context, args):
    module = component("skillbank._review", "The skill bank review is not installed.")
    return {"ok": True, **module.review(_bank(context), limit=args.limit)}


def for_app(context, args):
    bank = _bank(context)
    if not args.app:
        return {"ok": True, "apps": bank.apps()}
    view = bank.app(args.app, limit=args.limit)
    if view is None:
        return _missing("The bank does not know that app. Call without app to list the ones it knows.")
    view["carries"] = [_brief(i) if "description" in i else i for i in view["carries"]]
    view["suggested"] = [{**_brief(i), "assignable": i["assignable"], "exportable": i["exportable"]} for i in view["suggested"]]
    return {"ok": True, **view}


def assign(context, args):
    family = component("skillbank._family", "The skill bank family link is not installed.")
    found = _found(family.assign, _bank(context), args.app, args.slug, on=args.on, export=args.export)
    if found.get("ok") is False:
        return found
    return {"ok": True, "app": found["id"], "exported": found["exported"], "carries": [i["slug"] for i in found["carries"]]}
