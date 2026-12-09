"""Agent tool for the periodic refresh of the imported sources."""

from ._operations import component


def sources_refresh(context, args):
    module = component("migrate.refresh", "The sources refresh is not installed.")
    if args.action == "status":
        return {"ok": True, **module.status(context.data_dir)}
    return {"ok": True, **module.start_run(context.data_dir, only=args.only, force=args.force)}
