"""Explicit maintenance for expired write receipts."""

from argparse import ArgumentParser
from contextlib import closing
from pathlib import Path
import sqlite3

from ._records import instant


def purge_outbox(database: Path, *, before: str) -> int:
    """Delete receipts strictly before the cutoff from an existing database."""
    cutoff = instant(before)
    uri = database.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn, conn:
        return conn.execute("DELETE FROM outbox_seen WHERE created_at < ?", (cutoff,)).rowcount


def main(argv=None) -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path, help="Existing store database file.")
    parser.add_argument("--before", required=True, help="ISO date or timestamp. The boundary itself is retained.")
    args = parser.parse_args(argv)
    try:
        deleted = purge_outbox(args.database, before=args.before)
    except (ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(deleted)


if __name__ == "__main__":
    main()
