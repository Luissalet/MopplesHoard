"""Prepare or import a Links knowledge snapshot using Mopple's public Store API."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ._meta import short_meta


APP = "links"
SCOPE = {"sphere": "personal", "project": None, "world": None}
MIGRATION = "links:v1"
LAYER_FILES = {
    "card": "card.md", "index": "index.md", "visual": "visual.md",
    "sound": "sound.md", "transcript": "transcript.md", "full": "digest.md",
}
FIELDS = {
    "links": "id url url_original title site description content_text excerpt byline lang "
             "word_count kind saved_at tags notes source fetched_at",
    "highlights": "id link_id text note created_at",
    "link_media": "link_id source_kind source_fp duration has_audio transcript_status transcript_via "
                  "transcript_model transcript_lang transcript_text created_at updated_at finished_at",
    "link_digest": "link_id status focus source_fp stats created_at updated_at finished_at",
    "link_frames": "link_id idx t_s reason file width height",
    "link_segments": "link_id idx start_s end_s text",
    "link_sounds": "link_id idx start_s end_s label detail",
    "link_visual": "link_id idx start_s end_s t_s file same_as kind caption important ocr",
    "link_folds": "link_id lang version status data model created_at updated_at",
    "link_translations": "link_id lang paragraph_id text model created_at",
}
# Fragment locators. Article paragraphs and the transcript are the source's own text; every
# other fragment is generated or derived and carries one of these unambiguous prefixes.
LOCATORS = (
    ("article", re.compile(r"p-[0-9a-f]{16}-[0-9]+")),
    ("transcript", re.compile(r"s[0-9]+|transcript")),
    ("layer", re.compile(r"layer:[a-z_]+")),
    ("sound", re.compile(r"a[0-9]+")),
    ("screen_text", re.compile(r"v[0-9]+")),
    ("fold", re.compile(r"fold:.+")),
    ("translation", re.compile(r"translation:[^:]+:p-[0-9a-f]{16}-[0-9]+")),
)
SOURCE_TEXT = ("article", "transcript")


def locator_class(locator):
    """The family of a fragment locator (see ``LOCATORS``), or None for one this importer never writes."""
    for name, pattern in LOCATORS:
        if pattern.fullmatch(locator):
            return name
    return None


def _iso(value):
    """A source timestamp as fixed-width ISO-8601 UTC, so the strings sort like the instants."""
    if value in (None, ""):
        return None
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


MODEL_FIELDS = (
    "version", "generated_at", "title", "platform", "uploader", "upload_date", "duration",
    "width", "height", "language", "post_text", "focus", "seg_info", "media", "photos",
    "photo_source", "focus_photo", "chapters", "summary", "ocr_engine", "ocr_done",
    "vision_model", "vision_done", "chapter_model", "sheets", "overview_tiles", "tokens",
)


def _uri(kind, identifier):
    if not isinstance(identifier, str) or re.fullmatch(r"[A-Za-z0-9_-]+", identifier) is None:
        raise ValueError(f"Invalid {kind} identifier in Links snapshot")
    return f"hoard://{APP}/{kind}/{identifier}"


def _fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _rows(db, table, link_id=None):
    columns = ", ".join(FIELDS[table].split())
    if link_id is None:
        return [dict(row) for row in db.execute(f"SELECT {columns} FROM {table} ORDER BY id")]
    return [
        dict(row)
        for row in db.execute(
            f"SELECT {columns} FROM {table} WHERE link_id = ? ORDER BY {', '.join(ORDER[table])}",
            (link_id,),
        )
    ]


ORDER = {
    "highlights": ("id",), "link_media": ("link_id",), "link_digest": ("link_id",),
    "link_frames": ("idx",), "link_segments": ("idx",), "link_sounds": ("idx",),
    "link_visual": ("idx",), "link_folds": ("lang",), "link_translations": ("lang", "paragraph_id"),
}


def _text(*parts):
    return "\n\n".join(part for part in parts if part and part.strip())


def _add_chunk(chunks, locator, text):
    if text and text.strip():
        chunks.append({"locator": locator, "text": text})


def _sidecar(directory, filename, report, *, required):
    path = directory / filename
    # The source controls the directory tree. A sidecar must resolve to its expected location.
    if path.resolve() != path:
        report["sidecar_issues"][f"redirected:{filename}"] += 1
        return None
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        if required:
            report["sidecar_issues"][f"missing:{filename}"] += 1
        return None
    except (OSError, UnicodeError):
        report["sidecar_issues"][f"unreadable:{filename}"] += 1
        return None
    report["sidecars_read"][filename] += 1
    return text


def _digest_sidecars(root, identifier, job, report):
    if not job or job["status"] not in {"done", "partial"}:
        return {}, {}
    directory = root / "video" / identifier / "digest"
    raw = _sidecar(directory, "digest.json", report, required=True)
    model = {}
    if raw is not None:
        try:
            model = json.loads(raw)
        except ValueError:
            model = None
        if not isinstance(model, dict) or any(
            model.get(key) != value
            for key, value in (("link_id", identifier), ("source_fp", job["source_fp"]))
        ):
            report["sidecar_issues"]["invalid_or_stale:digest.json"] += 1
            return {}, {}
    layers = {}
    for layer, filename in LAYER_FILES.items():
        text = _sidecar(directory, filename, report, required=layer != "sound" or bool(model.get("sound")))
        if text is not None:
            layers[layer] = text
    return {key: model[key] for key in MODEL_FIELDS if key in model}, layers


def _frame_ref(row, identifier, *, visual):
    row = {**row}
    file = row.pop("file")
    prefix = f"/api/links/{identifier}"
    if visual:
        if re.fullmatch(r"frames/[A-Za-z0-9_-]+\.jpg", file or ""):
            row["asset"] = f"{prefix}/digest/files/{file}"
    elif file:
        row["asset"] = f"{prefix}/frames/{row['idx']}"
    return row


def _item(uri, kind, title, text, source, valid_from, meta):
    return ("put_item", dict(uri=uri, kind=kind, title=title, text=text,
                             source=source, valid_from=valid_from, meta=meta))


def _document(uri, title, source, valid_from, chunks, meta):
    # The Store keeps no metadata with add_document; run() writes ``meta`` on the document item after it.
    return ("add_document", dict(uri=uri, title=title, origin=source,
                                 valid_from=valid_from, chunks=chunks, meta=meta))


def _edge(from_uri, to_uri, rel, valid_from):
    return ("link", dict(from_uri=from_uri, to_uri=to_uri, rel=rel,
                         valid_from=valid_from, source=from_uri))


def _link_writes(root, row, children, report):
    identifier = row["id"]
    link_uri = _uri("link", identifier)
    title = row["title"] or row["url"]
    creation = row["saved_at"]
    source = {"uri": link_uri, "table": "links", "url": row["url"], "url_original": row["url_original"],
              "capture": row["source"], "saved_at": creation, "fetched_at": row["fetched_at"]}
    article = row["content_text"]
    # Metadata holds short fields to filter and sort by: the article, description and notes are already the item's
    # text and the article's fragments, so they are not copied here; an excerpt stays only while it is short.
    link_meta = short_meta({key: row[key] for key in ("site", "excerpt", "byline", "lang", "word_count", "kind")})
    link_meta["tags"] = json.loads(row["tags"])
    # Links lists everything by the link's saved date; each item, document and digest carries it.
    order = {"link_id": identifier, "saved_at": _iso(creation)}
    link_meta.update(order)
    tags = ", ".join(link_meta["tags"])
    yield _item(link_uri, "link", title, _text(row["description"], article, row["notes"], tags),
                source, creation, link_meta)
    for highlight in children["highlights"]:
        uri = _uri("highlight", highlight["id"])
        created_at = highlight["created_at"]
        evidence = {**source, "uri": uri, "link_uri": link_uri, "table": "highlights", "created_at": created_at}
        # The highlight's text and note are its item text.
        meta = {"link_id": highlight["link_id"], **order}
        yield _item(uri, "highlight", f"{title} · Highlight", _text(highlight["text"], highlight["note"]),
                    evidence, created_at, meta)
        yield _edge(uri, link_uri, "highlight_of", created_at)

    chunks = []
    version = hashlib.sha256(article.encode("utf-8")).hexdigest()
    prefix = f"p-{version[:16]}-"
    paragraph_ids = set()
    # Use the same nonempty-line indexing as the legacy reader.
    for line in re.findall(r"[^\r\n]+", article):
        paragraph = line.strip("\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004"
                               "\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")
        if paragraph:
            locator = f"{prefix}{len(paragraph_ids) + 1}"
            paragraph_ids.add(locator)
            _add_chunk(chunks, locator, paragraph)
    folds = []
    for fold in children["link_folds"]:
        if fold["status"] not in {"done", "partial"}:
            report["excluded_rows"]["link_folds:unfinished"] += 1
            continue
        fold = {**fold, "data": json.loads(fold["data"]), "current": fold["version"] == version}
        folds.append(fold)
        if fold["current"]:
            _add_chunk(chunks, f"fold:{fold['lang']}", json.dumps(fold["data"], ensure_ascii=False))
        else:
            report["historical_rows"]["link_folds"] += 1
    translations = []
    for entry in children["link_translations"]:
        current = entry["paragraph_id"] in paragraph_ids
        stored = {**entry, "current": current}
        if current:
            _add_chunk(chunks, f"translation:{entry['lang']}:{entry['paragraph_id']}", stored.pop("text"))
        else:
            report["historical_rows"]["link_translations"] += 1
        translations.append(stored)
    if chunks or folds or translations:
        uri = _uri("document", f"article-{identifier}")
        origin = {**source, "link_uri": link_uri, "article_version": version, "folds": folds,
                  "translations": translations}
        yield _document(uri, title, origin, row["fetched_at"] or creation, chunks,
                        {**order, "document": "article", "fetched_at": _iso(row["fetched_at"])})
        yield _edge(uri, link_uri, "article_of", creation)

    yield from _digest_writes(root, identifier, row, children, source, report, order)


def _digest_writes(root, identifier, link, children, source, report, order):
    job = next(iter(children["link_digest"]), None)
    media = next(iter(children["link_media"]), {})
    segments, sounds = children["link_segments"], children["link_sounds"]
    frames = [_frame_ref(row, identifier, visual=False) for row in children["link_frames"]]
    visual = [_frame_ref(row, identifier, visual=True) for row in children["link_visual"]]
    ready = job is not None and job["status"] in {"done", "partial"}
    transcript = media.get("transcript_text", "")
    if job is not None and not ready:
        report["excluded_rows"]["link_digest:unfinished_job"] += 1
    if not (ready or transcript or segments or sounds or frames or visual):
        if media:
            report["excluded_rows"]["link_media:no_knowledge"] += 1
        return
    model, layers = _digest_sidecars(root, identifier, job, report)
    chunks = []
    for layer, contents in layers.items():
        # Full is the source's concatenation of the other views. Keep its exact rendering in metadata.
        if layer != "full":
            _add_chunk(chunks, f"layer:{layer}", contents)
    for row in segments:
        _add_chunk(chunks, f"s{row['idx']}", row["text"])
    for row in sounds:
        _add_chunk(chunks, f"a{row['idx']}", _text(row["label"], row["detail"]))
    for row in visual:
        _add_chunk(chunks, f"v{row['idx']}", _text(row["ocr"], row["caption"]))
    if not segments:
        _add_chunk(chunks, "transcript", transcript)
    created = ((job["finished_at"] if ready else None) or media.get("finished_at")
               or media.get("created_at") or (job["created_at"] if job else None) or link["saved_at"])
    legacy_job = {**job} if ready else {}
    if legacy_job:
        stats = json.loads(legacy_job["stats"])
        # The export path is operational and may point outside the source directory.
        legacy_job["stats"] = {key: value for key, value in stats.items() if key != "exported_to"}
    title = model.get("title") or link["title"] or link["url"]
    uri = _uri("digest", identifier)
    origin = {**source, "uri": uri, "link_uri": source["uri"], "table": "link_digest" if ready else "link_media",
              "materialized_at": created}
    # The transcript, segments, sounds, screen text and layers are the digest document's fragments (the full layer is
    # their concatenation): metadata keeps the job, the media's short fields, the frame references and the model
    # without long text, and the names of the layers.
    meta = short_meta({"link_digest": legacy_job, "link_media": {k: v for k, v in media.items() if k != "transcript_text"},
                       "frames": frames, "visual": [{k: v for k, v in row.items() if k not in ("ocr", "caption")}
                                                    for row in visual],
                       "model": model, "layers": sorted(layers), **order, "finished_at": _iso(created),
                       "counts": {"segments": len(segments), "sounds": len(sounds), "frames": len(frames),
                                  "visual": len(visual)}})
    yield _item(uri, "digest", title, _text(layers.get("card"), layers.get("index")),
                origin, created, meta)
    yield _edge(uri, source["uri"], "digest_of", created)
    if chunks:
        document_uri = _uri("document", f"digest-{identifier}")
        yield _document(document_uri, title, origin, created, chunks,
                        {**order, "document": "digest", "finished_at": _iso(created)})
        yield _edge(document_uri, uri, "layers_of", created)


def _prepare(source_path):
    path = Path(source_path).resolve(strict=True)
    if path.is_dir():
        path = path / "links-hoard.db"
    report = {
        "source_rows": {}, "orphan_rows": {}, "excluded_rows": Counter(), "historical_rows": Counter(),
        "sidecars_read": Counter(), "sidecar_issues": Counter(),
        "target": dict(items=0, documents=0, chunks=0, edges=0),
    }
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for table, fields in FIELDS.items():
            db.execute(f"SELECT {', '.join(fields.split())} FROM {table} LIMIT 0")
            report["source_rows"][table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            if table != "links":
                report["orphan_rows"][table] = db.execute(
                    f"SELECT count(*) FROM {table} c LEFT JOIN links l ON l.id=c.link_id WHERE l.id IS NULL"
                ).fetchone()[0]
        batches = []
        for row in _rows(db, "links"):
            children = {table: _rows(db, table, row["id"]) for table in ORDER}
            batches.append(list(_link_writes(path.parent, row, children, report)))
    report["locators"] = Counter()
    for batch in batches:
        for method, payload in batch:
            if method == "add_document":
                report["target"]["chunks"] += len(payload["chunks"])
                for chunk in payload["chunks"]:
                    report["locators"][locator_class(chunk["locator"]) or "unclassified"] += 1
            key = {"put_item": "items", "add_document": "documents", "link": "edges"}[method]
            report["target"][key] += 1
    return report, batches


def plan(source_path) -> dict:
    """Return only counts and issue categories. The source database and sidecars are read-only."""
    report, _ = _prepare(source_path)
    return report


def run(source_path, store, dry_run=True) -> dict:
    """Compare with a Store; apply a quiescent snapshot only when dry_run is false.

    Edges are replayable stable requests. An interrupted write run can restart from
    the same snapshot. Source removals are for cutover reconciliation.
    """
    report, batches = _prepare(source_path)
    differences = dict(added=0, changed=0, unchanged=0, conflicts=0, blocked=0)
    report.update(dry_run=dry_run, differences=differences, writes=0, edge_requests=0)
    for batch in batches:
        pending, edges = [], []
        conflict = False
        for method, payload in batch:
            if method == "link":
                edges.append(payload)
                continue
            fingerprint = _fingerprint([method, payload])
            key = "source" if method == "put_item" else "origin"
            request = {**payload, key: {**payload[key], "migration": MIGRATION, "fingerprint": fingerprint}}
            timestamp = payload["valid_from"]
            valid_at = datetime.now(timezone.utc)
            if timestamp:
                start = datetime.fromisoformat(timestamp)
                valid_at = max(valid_at, start if start.tzinfo else start.replace(tzinfo=timezone.utc))
            old = store.get_item(payload["uri"], scope=SCOPE, as_of=valid_at, include_silenced=True)
            origin = old.get("source") if old else None
            if old and (not isinstance(origin, dict) or origin.get("migration") != MIGRATION):
                differences["conflicts"] += 1
                conflict = True
                continue
            if (old and origin.get("fingerprint") == fingerprint
                    and (method != "add_document" or old.get("meta") == payload["meta"])):
                differences["unchanged"] += 1
                continue
            previous = old["recorded_from"] if old else None
            receipt = f"{MIGRATION}:{_fingerprint([fingerprint, previous])}"
            pending.append((method, request, receipt, "changed" if old else "added"))
        if conflict:
            differences["blocked"] += len(pending)
            continue
        for method, payload, receipt, change in pending:
            differences[change] += 1
            if not dry_run:
                if method == "add_document":
                    meta = payload.pop("meta")
                    store.add_document(**payload, scope=SCOPE, by_app=APP, idempotency_key=receipt)
                    store.put_item(payload["uri"], "document", payload["title"], "", scope=SCOPE,
                                   source=payload["origin"], valid_from=payload["valid_from"], meta=meta,
                                   by_app=APP, idempotency_key=receipt + ":meta")
                else:
                    getattr(store, method)(**payload, scope=SCOPE, by_app=APP, idempotency_key=receipt)
                report["writes"] += 1
        for payload in edges:
            report["edge_requests"] += 1
            if not dry_run:
                receipt = f"{MIGRATION}:{_fingerprint(['link', payload])}"
                store.link(**payload, scope=SCOPE, by_app=APP, idempotency_key=receipt)
    return report
