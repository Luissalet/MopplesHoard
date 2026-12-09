from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from mopple_hoard.migrate._meta import MAX_META_TEXT, long_values, short_meta
from mopple_hoard.migrate.links import SOURCE_TEXT, locator_class, plan, run
from mopple_hoard.store import open_store


ARTICLE_VERSION = hashlib.sha256(b"Migration corpus").hexdigest()
WHEN = "2024-02-19T13:00:00.000Z"
URL = "https://example.test/lecture"
LINK = "hoard://links/link/demo"
DIGEST = "hoard://links/digest/demo"
ARTICLE_DOC = "hoard://links/document/article-demo"
DIGEST_DOC = "hoard://links/document/digest-demo"


@pytest.fixture
def library(tmp_path):
    source_dir = tmp_path / "source #1"
    source_dir.mkdir()
    path = source_dir / "links-hoard.db"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute(
            """INSERT INTO links(id, url, url_original, title, site, content_text, tags,
                                 notes, saved_at, fetched_at)
               VALUES ('demo', ?, ?, 'Example lecture', 'example.test', 'Migration corpus',
                       '["tutorial"]', 'Example note', ?, ?)""",
            (URL, URL + "?example=1", WHEN, WHEN),
        )
        db.execute(
            """INSERT INTO links(id, url, url_original, archived, favorite, saved_at)
               VALUES ('pending', 'https://example.test/pending', 'https://example.test/pending', 1, 1, ?)""",
            (WHEN,),
        )
        db.execute("INSERT INTO highlights(id, link_id, text, note, created_at) VALUES ('h1', 'demo', 'A quote', 'A note', ?)", (WHEN,))
        db.execute(
            """INSERT INTO link_media(link_id, status, source_kind, source_path, source_fp,
                                      transcript_status, transcript_via, transcript_text,
                                      created_at, updated_at, finished_at)
               VALUES ('demo', 'done', 'upload', '/private/example.mp4', 'fp',
                       'done', 'subtitles', 'Imaginary transcript', ?, ?, ?)""",
            (WHEN, WHEN, WHEN),
        )
        db.execute("INSERT INTO link_media(link_id, created_at, updated_at) VALUES ('pending', ?, ?)", (WHEN, WHEN))
        db.execute(
            """INSERT INTO link_digest(link_id, status, source_fp, stats, created_at, updated_at, finished_at)
               VALUES ('demo', 'partial', 'fp', '{"exported_to":"/private/example","chapters":1}', ?, ?, ?)""",
            (WHEN, WHEN, WHEN),
        )
        db.execute("INSERT INTO link_digest(link_id, created_at, updated_at) VALUES ('pending', ?, ?)", (WHEN, WHEN))
        db.execute("INSERT INTO link_frames VALUES ('demo', 0, 0.1, 'timed', 'frame-000.jpg', 320, 180)")
        db.execute("INSERT INTO link_segments VALUES ('demo', 0, 0.1, 4, 'Imaginary transcript')")
        db.execute("INSERT INTO link_sounds VALUES ('demo', 0, 0.1, 4, 'Bell', 'Soft ring')")
        db.execute(
            """INSERT INTO link_visual VALUES
               ('demo', 0, 0.1, 4, 1.1, 'frames/frame-000.jpg', NULL, 'slide', 'A diagram', 1, 'Optics'),
               ('demo', 1, 4, 5, 4, '', 0, 'slide', '', 0, '')"""
        )
        db.execute(
            """INSERT INTO link_folds(link_id, lang, version, status, data, model, created_at, updated_at)
               VALUES ('demo', 'es', ?, 'done', '{"sections":["Folded headings"]}', 'test', ?, ?)""",
            (ARTICLE_VERSION, WHEN, WHEN),
        )
        db.execute(
            "INSERT INTO link_translations VALUES ('demo', 'es', ?, 'Texto inventado', 'test', ?)",
            (f"p-{ARTICLE_VERSION[:16]}-1", WHEN),
        )
    db.close()

    sidecar = source_dir / "video" / "demo" / "digest"
    sidecar.mkdir(parents=True)
    (sidecar / "digest.json").write_text(json.dumps({
        "link_id": "demo", "source_fp": "fp", "version": 1,
        "summary": {"tldr": "A miniature lecture"},
        "chapters": [{"id": "c1", "start": 0.1, "end": 4, "title": "Introduction"}],
        "sound": {"status": "done"},
    }), encoding="utf-8")
    for filename in ("card.md", "index.md", "visual.md", "sound.md", "transcript.md", "digest.md"):
        (sidecar / filename).write_text(f"Example rendering of {filename}\n", encoding="utf-8", newline="")
    return path, sidecar


def test_plan_and_live_store_import(library, tmp_path):
    path, _ = library
    before = path.read_bytes()
    target = open_store(tmp_path / "target")

    preview = plan(path.parent)
    assert preview["source_rows"]["links"] == 2
    assert preview["source_rows"]["link_visual"] == 2
    assert preview["excluded_rows"] == {"link_digest:unfinished_job": 1, "link_media:no_knowledge": 1}
    assert not preview["sidecar_issues"]
    assert preview["target"] == {"items": 4, "documents": 2, "chunks": 11, "edges": 4}
    assert preview["locators"] == {"article": 1, "fold": 1, "translation": 1, "layer": 5,
                                   "transcript": 1, "sound": 1, "screen_text": 1}
    assert "Imaginary transcript" not in json.dumps(preview)
    assert run(path, target)["differences"]["added"] == 6
    assert target.get_item(LINK) is None

    actual = run(path, target, dry_run=False)
    assert actual["writes"] == 6
    assert actual["edge_requests"] == 4
    item = target.get_item(LINK)
    assert item["scope"] == {"sphere": "personal", "project": None, "world": None}
    assert item["source"]["url_original"] == URL + "?example=1"
    assert item["valid_from"].startswith("2024-02-19T13:00:00")
    assert item["recorded_from"] > item["valid_from"]
    assert item["meta"]["tags"] == ["tutorial"]
    # The article is the item's text and fragments, never a second copy in meta; the highlight's note is its text.
    assert "content_text" not in item["meta"] and "Migration corpus" in item["text"]
    highlight = target.get_item("hoard://links/highlight/h1")
    assert "note" not in highlight["meta"] and "A note" in highlight["text"]
    assert target.get_item("hoard://links/link/pending")["silenced_at"] is None
    digest = target.get_item(DIGEST)["meta"]
    assert digest["link_digest"]["status"] == "partial"
    assert "exported_to" not in digest["link_digest"]["stats"]
    assert "source_path" not in digest["link_media"]
    assert digest["frames"][0]["asset"] == "/api/links/demo/frames/0"
    assert digest["visual"][0]["asset"] == "/api/links/demo/digest/files/frames/frame-000.jpg"
    assert digest["visual"][1]["same_as"] == 0
    assert digest["model"]["chapters"][0]["id"] == "c1"
    assert "full" in digest["layers"] and "transcript_text" not in digest["link_media"]
    assert digest["counts"]["segments"] == 1
    with sqlite3.connect(tmp_path / "target" / "mopple.db") as db:
        metas = [(uri, json.loads(meta)) for uri, meta in db.execute("SELECT uri, meta FROM items")]
    assert all(not long_values(meta) for _, meta in metas), [(uri, long_values(meta)) for uri, meta in metas]
    article = target.get_item(ARTICLE_DOC)
    assert article["source"]["article_version"] == ARTICLE_VERSION
    assert article["source"]["folds"][0]["data"] == {"sections": ["Folded headings"]}
    for query, locator in (("Optics", "v0"), ("Imaginary", "s0"), ("Bell", "a0")):
        hits = target.recall(query, kinds=["document"])
        assert [(hit["uri"], hit["locator"]) for hit in hits] == [(DIGEST_DOC, locator)]
    assert {edge["rel"] for edge in target.around(LINK, depth=2)["edges"]} == {
        "highlight_of", "article_of", "digest_of", "layers_of",
    }
    recorded = target.get_item(DIGEST_DOC)["recorded_from"]
    saved = "2024-02-19T13:00:00.000000+00:00"
    for uri in (LINK, ARTICLE_DOC, DIGEST, DIGEST_DOC, "hoard://links/highlight/h1"):
        meta = target.get_item(uri)["meta"]
        assert (meta["link_id"], meta["saved_at"]) == ("demo", saved), uri
    assert target.get_item(ARTICLE_DOC)["meta"]["document"] == "article"
    assert target.get_item(DIGEST_DOC)["meta"]["finished_at"] == saved
    with sqlite3.connect(tmp_path / "target" / "mopple.db") as db:
        locators = [row[0] for row in db.execute("SELECT locator FROM chunks")]
    assert len(locators) == 11
    generated = [locator for locator in locators if locator_class(locator) not in SOURCE_TEXT]
    assert sorted(locator_class(locator) for locator in generated) == [
        "fold", "layer", "layer", "layer", "layer", "layer", "screen_text", "sound", "translation"]
    assert all(locator.startswith(("layer:", "fold:", "translation:", "a", "v")) for locator in generated)
    assert run(path, target, dry_run=False)["differences"]["unchanged"] == 6
    assert target.get_item(DIGEST_DOC)["recorded_from"] == recorded
    assert path.read_bytes() == before


def test_resume_after_a_committed_write(library, tmp_path, monkeypatch):
    path, _ = library
    target = open_store(tmp_path / "target")
    original = target.add_document

    def lost_reply(**arguments):
        original(**arguments)
        raise TimeoutError("Lost reply after commit")

    with monkeypatch.context() as patch:
        patch.setattr(target, "add_document", lost_reply)
        with pytest.raises(TimeoutError):
            run(path, target, dry_run=False)
    assert target.get_item(ARTICLE_DOC)
    result = run(path, open_store(tmp_path / "target"), dry_run=False)
    # The article document was committed without its metadata, so it is written again.
    assert result["differences"] == {
        "added": 3, "changed": 1, "unchanged": 2, "conflicts": 0, "blocked": 0,
    }
    assert target.get_item(ARTICLE_DOC)["meta"]["link_id"] == "demo"
    assert len(target.around(LINK, depth=2)["edges"]) == 4


def test_changed_snapshot_can_restore_an_earlier_value(library, tmp_path):
    path, _ = library
    target = open_store(tmp_path / "target")
    run(path, target, dry_run=False)
    target.silence(LINK)

    for body in ("Replacement text", "Migration corpus"):
        with sqlite3.connect(path) as db:
            db.execute("UPDATE links SET content_text = ? WHERE id = 'demo'", (body,))
        db.close()
        preview = run(path, target)
        assert preview["differences"]["changed"] == 2
        if body == "Replacement text":
            assert preview["historical_rows"] == {"link_folds": 1, "link_translations": 1}
        assert run(path, target, dry_run=False)["differences"]["changed"] == 2
        assert body in target.get_item(LINK, include_silenced=True)["text"]
        assert target.get_item(LINK) is None


def test_short_meta_drops_long_strings_at_any_depth():
    long = "x" * (MAX_META_TEXT + 1)
    meta = {"a": "short", "b": long, "c": [1, long, "y"], "d": {"e": long, "f": 2}, "g": None}
    assert short_meta(meta) == {"a": "short", "c": [1, "y"], "d": {"f": 2}, "g": None}
    assert long_values(meta) == ["meta.b", "meta.c[1]", "meta.d.e"]
    assert long_values(short_meta(meta)) == []


def test_long_texts_never_go_to_meta_and_a_refresh_corrects_old_items(library, tmp_path):
    path, _ = library
    target = open_store(tmp_path / "target")
    article = "\n".join(f"Paragraph {n} of a long invented article about lighthouses." for n in range(200))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE links SET content_text = ?, excerpt = ?, notes = ? WHERE id = 'demo'",
                   (article, "e" * 2000, "n" * 2000))
        db.execute("UPDATE link_media SET transcript_text = ? WHERE link_id = 'demo'", ("t" * 5000,))
    db.close()
    # An item written the old way, with the article in its meta, under the importer's own URI and migration.
    run(path, target, dry_run=False)
    old_meta = {**target.get_item(LINK)["meta"], "content_text": article}
    item = target.get_item(LINK)
    target.put_item(LINK, "link", item["title"], item["text"], source={**item["source"], "fingerprint": "older"},
                    meta=old_meta, valid_from=item["valid_from"], by_app="links")
    assert target.get_item(LINK)["meta"]["content_text"] == article
    report = run(path, target, dry_run=False)
    assert report["differences"]["changed"] == 1
    fixed = target.get_item(LINK)
    assert "content_text" not in fixed["meta"] and "excerpt" not in fixed["meta"] and "Paragraph 199" in fixed["text"]
    with sqlite3.connect(tmp_path / "target" / "mopple.db") as db:
        metas = [(uri, json.loads(meta)) for uri, meta in db.execute("SELECT uri, meta FROM items")]
    assert metas and all(not long_values(meta) for _, meta in metas), [(u, long_values(m)) for u, m in metas]


def test_invalid_sidecar_and_existing_record_are_reported(library, tmp_path):
    path, sidecar = library
    (sidecar / "digest.json").write_text('{"link_id":"demo","source_fp":"older"}', encoding="utf-8")
    target = open_store(tmp_path / "target")
    target.put_item(LINK, "link", "Existing destination")
    preview = plan(path)
    assert preview["sidecar_issues"] == {"invalid_or_stale:digest.json": 1}
    assert preview["target"]["chunks"] == 6
    result = run(path, target, dry_run=False)
    assert result["differences"] == {
        "added": 1, "changed": 0, "unchanged": 0, "conflicts": 1, "blocked": 4,
    }
    assert target.get_item(LINK)["title"] == "Existing destination"
    assert target.get_item(DIGEST) is None


def test_missing_source_does_not_create_database(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        plan(tmp_path)
    assert not list(tmp_path.iterdir())


SCHEMA = """
CREATE TABLE links (
  id TEXT PRIMARY KEY,
  url TEXT NOT NULL UNIQUE,
  url_original TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  site TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  content_text TEXT NOT NULL DEFAULT '',
  excerpt TEXT NOT NULL DEFAULT '',
  byline TEXT NOT NULL DEFAULT '',
  lang TEXT NOT NULL DEFAULT '',
  word_count INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL DEFAULT 'other',
  saved_at TEXT NOT NULL,
  read_at TEXT NULL,
  archived INTEGER NOT NULL DEFAULT 0,
  favorite INTEGER NOT NULL DEFAULT 0,
  tags TEXT NOT NULL DEFAULT '[]',
  notes TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'manual',
  fetch_status TEXT NOT NULL DEFAULT 'pending',
  fetch_error TEXT NOT NULL DEFAULT '',
  fetched_at TEXT NULL
);

CREATE TABLE highlights (
  id TEXT PRIMARY KEY,
  link_id TEXT NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE link_media (
  link_id TEXT PRIMARY KEY REFERENCES links(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'queued',
  detail TEXT NOT NULL DEFAULT '',
  source_kind TEXT NOT NULL DEFAULT '',
  source_path TEXT NOT NULL DEFAULT '',
  source_fp TEXT NOT NULL DEFAULT '',
  download_id TEXT NULL,
  duration REAL NULL,
  has_audio INTEGER NULL,
  frames_status TEXT NOT NULL DEFAULT 'pending',
  frames_error TEXT NOT NULL DEFAULT '',
  transcript_status TEXT NOT NULL DEFAULT 'pending',
  transcript_error TEXT NOT NULL DEFAULT '',
  transcript_via TEXT NOT NULL DEFAULT '',
  transcript_model TEXT NOT NULL DEFAULT '',
  transcript_lang TEXT NOT NULL DEFAULT '',
  transcript_text TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0,
  next_retry_at TEXT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  finished_at TEXT NULL
);

CREATE TABLE link_frames (
  link_id TEXT NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  t_s REAL NOT NULL,
  reason TEXT NOT NULL DEFAULT 'timed',
  file TEXT NOT NULL,
  width INTEGER NOT NULL DEFAULT 0,
  height INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (link_id, idx)
);

CREATE TABLE link_segments (
  link_id TEXT NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  start_s REAL NOT NULL,
  end_s REAL NOT NULL,
  text TEXT NOT NULL,
  PRIMARY KEY (link_id, idx)
);

CREATE TABLE link_digest (
  link_id TEXT PRIMARY KEY REFERENCES links(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'queued',
  stage TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  focus TEXT NOT NULL DEFAULT '',
  source_fp TEXT NOT NULL DEFAULT '',
  stats TEXT NOT NULL DEFAULT '{}',
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  finished_at TEXT NULL
);

CREATE TABLE link_visual (
  link_id TEXT NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  start_s REAL NOT NULL,
  end_s REAL NOT NULL,
  t_s REAL NOT NULL,
  file TEXT NOT NULL DEFAULT '',
  same_as INTEGER NULL,
  kind TEXT NOT NULL DEFAULT '',
  caption TEXT NOT NULL DEFAULT '',
  important INTEGER NOT NULL DEFAULT 0,
  ocr TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (link_id, idx)
);

CREATE TABLE link_sounds (
  link_id TEXT NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  start_s REAL NOT NULL,
  end_s REAL NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (link_id, idx)
);

CREATE TABLE link_folds (
  link_id TEXT NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  lang TEXT NOT NULL,
  version TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'none',
  data TEXT NOT NULL DEFAULT '{}',
  model TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (link_id, lang)
);

CREATE TABLE link_translations (
  link_id TEXT NOT NULL REFERENCES links(id) ON DELETE CASCADE,
  lang TEXT NOT NULL,
  paragraph_id TEXT NOT NULL,
  text TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  PRIMARY KEY (link_id, lang, paragraph_id)
);
ALTER TABLE highlights ADD COLUMN card_sent_at TEXT NULL;
ALTER TABLE highlights ADD COLUMN card_deck TEXT NOT NULL DEFAULT '';
ALTER TABLE links ADD COLUMN resurfaced_at TEXT NULL;
"""


def test_locator_classes_are_unambiguous():
    version = "0123456789abcdef"
    cases = {
        f"p-{version}-3": "article", "s12": "transcript", "transcript": "transcript",
        "layer:card": "layer", "a4": "sound", "v7": "screen_text", "fold:es": "fold",
        f"translation:es:p-{version}-3": "translation",
    }
    assert {locator: locator_class(locator) for locator in cases} == cases
    for stray in ("p-1", "x1", "layer:", "translation:es", "page:1", "a", "v1a"):
        assert locator_class(stray) is None
