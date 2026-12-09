"""Import published meeting minutes and curated work summaries."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_AUDIO_DATABASE = Path("activity/data/audio/scribe-hoard.db")
_EXPORT = "mopple-summaries.jsonl"
_ELIGIBLE = """
    FROM minutes AS m JOIN sessions AS s ON s.id = m.session_id
    WHERE s.kind = 'meeting' AND s.status = 'done' AND s.ended_at IS NOT NULL
      AND length(trim(m.summary, char(9, 10, 13, 32))) > 0
"""
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_EXPORT_FIELDS = frozenset({
    "id", "kind", "title", "text", "scope", "started_at", "ended_at", "recorded_at",
})
_TYPES = {
    "meeting_minutes": ("digest", "meeting", "audio-session"),
    "project_session": ("digest", "session", "work-session"),
    "procedure": ("procedure", "procedure", "procedure-draft"),
}


def _inputs(source_path: str | Path) -> tuple[Path | None, Path | None]:
    root = Path(source_path).resolve(strict=True)
    if root.is_file():
        return (None, root) if root.name == _EXPORT else (root, None)
    audio = root / _AUDIO_DATABASE
    export = root / _EXPORT
    if not audio.is_file() and not export.is_file():
        raise FileNotFoundError("Expected the native audio database or a summary export.")
    return audio if audio.is_file() else None, export if export.is_file() else None


def _utc(value: str | float | int) -> str:
    if isinstance(value, str):
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError("A summary timestamp needs an explicit timezone.")
    else:
        stamp = datetime.fromtimestamp(value, timezone.utc)
    return stamp.astimezone(timezone.utc).isoformat()


def _item(source_id, summary_type, title, text, scope, start, end, recorded) -> dict:
    if not isinstance(source_id, str) or not _ID.fullmatch(source_id):
        raise ValueError("Invalid summary identifier.")
    if not isinstance(title, str) or not title.strip() or not isinstance(text, str) or not text.strip():
        raise ValueError("A summary needs a title and text.")
    start, end, recorded = _utc(start), _utc(end), _utc(recorded)
    if datetime.fromisoformat(end) <= datetime.fromisoformat(start):
        raise ValueError("The summary window must have positive duration.")
    kind, prefix, origin_kind = _TYPES[summary_type]
    return {
        "uri": f"hoard://talos/{kind}/{prefix}-{source_id}",
        "kind": kind,
        "title": title,
        "text": text,
        "scope": scope,
        "source": {"uri": f"hoard://talos/{origin_kind}/{source_id}"},
        "valid_from": start,
        "meta": {"summary_type": summary_type, "window_end": end, "source_recorded_at": recorded},
        "by_app": "talos",
    }


def _exports(path: Path | None) -> Iterator[dict]:
    if path is None:
        return
    with path.open(encoding="utf-8") as file:
        for line_number, line in enumerate(file, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or row.keys() != _EXPORT_FIELDS:
                    raise ValueError
                kind = row["kind"]
                if kind not in _TYPES:
                    raise ValueError
                scope = row["scope"]
                if not isinstance(scope, dict) or scope.keys() != {"sphere", "project", "world"}:
                    raise ValueError
                if scope["sphere"] not in ("personal", "work", "freelance"):
                    raise ValueError
                for field in ("project", "world"):
                    value = scope[field]
                    if value is not None and (not isinstance(value, str) or not value.strip() or value != value.strip()):
                        raise ValueError
                if kind == "project_session" and scope["project"] is None:
                    raise ValueError
                dates = [row[field] for field in ("started_at", "ended_at", "recorded_at")]
                if any(not isinstance(value, str) for value in dates):
                    raise ValueError
                yield _item(row["id"], kind, row["title"], row["text"], scope, *dates)
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"Invalid curated summary on line {line_number}.") from None


def _text_list(value: str) -> list[str]:
    values = json.loads(value)
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise ValueError("Expected a list of summary statements.")
    return [v.strip() for v in values if v.strip()]


def _minutes(db: sqlite3.Connection, curated_ids: set[str]) -> Iterator[dict]:
    # Project only the minutes' summary prose and statements. The nested action
    # evidence, participant names, transcript and media stay in the source.
    columns = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
    sphere_col = "s.sphere" if "sphere" in columns else "NULL"
    project_col = "s.project" if "project" in columns else "NULL"
    cursor = db.execute(
        "SELECT m.session_id, s.title, s.started_at, s.ended_at, m.created_at,"
        f" m.summary, m.decisions, m.open_questions, {sphere_col}, {project_col} " + _ELIGIBLE + " ORDER BY m.session_id"
    )
    for source_id, title, start, end, recorded, summary, decisions, questions, sphere, project in cursor:
        if source_id in curated_ids:
            continue
        try:
            sphere = (sphere or "personal").strip() or "personal"
            if sphere not in ("personal", "work", "freelance"):
                raise ValueError("Invalid session sphere")
            scope = {"sphere": sphere, "project": (project or "").strip() or None, "world": None}
            sections = [summary.strip()]
            for heading, values in (("Decisions", decisions), ("Open questions", questions)):
                statements = _text_list(values)
                if statements:
                    sections.append(f"## {heading}\n" + "\n".join(f"- {v}" for v in statements))
            yield _item(
                source_id, "meeting_minutes", title.strip() or "Meeting minutes",
                "\n\n".join(sections), scope,
                start, end, recorded,
            )
        except (AttributeError, TypeError, ValueError, OverflowError, OSError):
            raise ValueError("Invalid native meeting summary.") from None


def _read(source_path: str | Path, *, include_items: bool) -> tuple[dict, list[dict]]:
    audio, export = _inputs(source_path)
    items = list(_exports(export))
    counts = dict.fromkeys(_TYPES, 0)
    counts.update(Counter(item["meta"]["summary_type"] for item in items))
    if len({item["uri"] for item in items}) != len(items):
        raise ValueError("Duplicate curated summary identifier for that kind.")
    # An exported meeting and its native session have the same canonical URI.
    curated_ids = {item["source"]["uri"].rsplit("/", 1)[1] for item in items
                   if item["meta"]["summary_type"] == "meeting_minutes"}
    seen_minutes = native_minutes = 0
    if audio is not None:
        with closing(sqlite3.connect(audio.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            seen_minutes = db.execute("SELECT COUNT(*) FROM minutes").fetchone()[0]
            native_minutes = db.execute("SELECT COUNT(*) " + _ELIGIBLE).fetchone()[0]
            overlap = 0
            if curated_ids:
                overlap = sum(row[0] in curated_ids for row in db.execute("SELECT m.session_id " + _ELIGIBLE))
            counts["meeting_minutes"] += native_minutes - overlap
            if include_items:
                items.extend(_minutes(db, curated_ids))
    return {
        "candidates": sum(counts.values()),
        "by_kind": counts,
        "ineligible_minutes": seen_minutes - native_minutes,
        "sources": {"native_minutes": audio is not None, "curated_export": export is not None},
    }, items


def plan(source_path: str | Path) -> dict:
    """Count eligible minutes and validate the shape of the optional curated export."""
    return _read(source_path, include_items=False)[0]


def run(source_path: str | Path, store: Any, dry_run: bool = True) -> dict:
    """Compare or insert summaries without replacing existing destination edits."""
    report, items = _read(source_path, include_items=True)
    changes = {key: 0 for key in ("missing", "inserted", "unchanged", "different")}
    differing_fields: Counter[str] = Counter()
    for item in items:
        uri = item["uri"]
        lookup = {"scope": item["scope"], "include_silenced": True}
        existing = store.get_item(uri, **lookup)
        if existing is None:
            existing = store.get_item(uri, as_of=item["valid_from"], **lookup)
        if existing is None and item["meta"]["summary_type"] == "meeting_minutes":
            # Older imports assigned native minutes to personal. Report scope drift like any other
            # destination difference, preserving edits and avoiding reuse of a conflicting receipt.
            personal = {"sphere": "personal", "project": None, "world": None}
            if item["scope"] != personal:
                existing = store.get_item(uri, scope=personal, include_silenced=True, as_of=item["valid_from"])
        if existing is None:
            if dry_run:
                changes["missing"] += 1
                continue
            store.put_item(**item, idempotency_key=f"migration/talos/v1/{uri}")
            changes["inserted"] += 1
            continue
        different = []
        for field, expected in item.items():
            value = existing.get(field)
            if field == "valid_from" and value is not None:
                value = _utc(value)
            if value != expected:
                different.append(field)
        if existing.get("valid_to") is not None:
            different.append("valid_to")
        if different:
            changes["different"] += 1
            differing_fields.update(different)
        else:
            changes["unchanged"] += 1
    return {**report, "dry_run": dry_run, **changes, "differing_fields": dict(differing_fields)}
