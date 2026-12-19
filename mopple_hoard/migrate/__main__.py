"""Command-line entry point for planning and applying snapshot imports."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import IMPORTERS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mopple_hoard.migrate")
    parser.add_argument("command", choices=("plan", "run"))
    parser.add_argument("--source", required=True, choices=IMPORTERS)
    parser.add_argument("--source-path", type=Path, required=True,
                        help="source snapshot or manifest input")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="preview only (the default)")
    mode.add_argument("--apply", action="store_true", help="explicitly enable writes for run")
    parser.add_argument("--data-dir", type=Path, help="explicit destination Store data directory")
    parser.add_argument("--output-dir", type=Path, help="operational-a fragment directory")
    parser.add_argument("--catalog-data-dir", type=Path,
                        help="optional operational-b read-only catalog snapshot")
    parser.add_argument("--sync-library", action="store_true", help="reconcile a complete Writer library snapshot")
    parser.add_argument("--sync-personal", action="store_true", help="reconcile a complete People or Dorian snapshot")
    args = parser.parse_args(argv)
    if args.sync_personal and (not args.apply or args.source != "personal"):
        parser.error("--sync-personal requires personal --apply")
    if args.sync_library and (not args.apply or args.source != "writer-library"):
        parser.error("--sync-library requires --source writer-library --apply")
    importer = IMPORTERS[args.source]

    if args.apply and args.command != "run":
        parser.error("--apply requires run")
    if args.data_dir is not None and (not args.apply or importer.destination != "store"):
        parser.error("--data-dir requires run --apply with a Store importer")
    if args.output_dir is not None and (args.command != "run" or importer.destination != "fragments"):
        parser.error("--output-dir requires run with operational-a")
    if args.catalog_data_dir is not None and not importer.catalog:
        parser.error("--catalog-data-dir requires operational-b")
    if args.apply:
        required = {"store": "--data-dir", "fragments": "--output-dir"}
        if importer.destination == "report":
            parser.error("this source only generates a report")
        if args.data_dir is None and args.output_dir is None:
            parser.error(f"--apply requires {required[importer.destination]}")

    try:
        module = importer.load()
        options = {"data_dir": args.catalog_data_dir} if args.catalog_data_dir is not None else {}
        if args.sync_library or args.sync_personal:
            options["sync"] = True
        if args.command == "plan":
            report = module.plan(args.source_path, **options)
        elif not args.apply and importer.preview_needs_store:
            report = {**module.plan(args.source_path), "dry_run": True}
        else:
            destination = args.output_dir
            if args.data_dir is not None:
                from ..store import open_store

                destination = open_store(args.data_dir)
            report = module.run(args.source_path, destination, dry_run=not args.apply, **options)
    except (ImportError, OSError, ValueError, sqlite3.Error) as error:
        print(f"{args.source}: {args.command} failed ({type(error).__name__})", file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))
    return int(
        report.get("complete") is False
        or (args.source == "personal" and bool(report.get("differences")))
        or report.get("ok") is False
        or bool(report.get("error") or report.get("failed"))
        # An importer that could not bring the destination to the snapshot must not look successful.
        or report.get("status") in ("conflict", "partial")
    )


if __name__ == "__main__":
    raise SystemExit(main())
