"""The skill bank: procedures gathered from many places, tagged, ranked by how well they served, and recommended
for a stated need.

A *source* is a place skills come from (a folder on this computer or a public repository). Scanning a source reads
its skills, keeps the ones that changed, tags them and notes near-copies. A skill is *candidate* until someone
reviews it, then *shelved*; *retired* ones stay stored and are no longer suggested. Every recommendation is logged,
feedback moves a skill's trust, and needs nobody could serve are kept as gaps.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import _github, _rank
from ._parse import detect_license, discover, license_in, read_skill, reuse_of
from ._schema import migrate as migrate_statements
from ._tags import OPEN_FACET, Vocabulary, vocabulary
from ._text import containment, jaccard, slugify, tag_form, tokens, words

__all__ = ["SkillBank", "open_bank", "STATES", "EVENTS"]

STATES = ("candidate", "shelved", "retired")
EVENTS = ("served", "opened", "used", "helpful", "unhelpful")
OWN_SOURCE = "bank"
PRIOR_WEIGHT = 4.0
STATE_WEIGHT = {"shelved": 1.0, "candidate": 0.95}
APP_SUGGEST_FLOOR, APP_SUGGEST_RATIO = 0.45, 0.5
TAG_ORIGIN_WEIGHT = {"author": 1.0, "curated": 1.0, "shelf": 1.0, "model": 0.8, "auto": 0.6}
GAP_COVERAGE = 0.34
MEANING_FLOOR = 0.3   # similarity below this says nothing
MEANING_NEAR = 0.45   # from here a skill counts as covering the need by meaning
MEANING_SERVES = 0.55  # from here a skill serves the need even with no word in common
_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,120}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def trust_of(helpful: int, unhelpful: int, prior: float) -> float:
    """Share of good outcomes, pulled toward the source's prior until there is enough feedback to speak."""
    return round((helpful + PRIOR_WEIGHT * prior) / (helpful + unhelpful + PRIOR_WEIGHT), 4)


class SkillBank:
    def __init__(self, data_dir: Path, *, embedder=None, store=None, vocab: Vocabulary | None = None, fetch=None,
                 head=None):
        self.dir = Path(data_dir).resolve() / "skillbank"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "skills.db"
        self.embedder = embedder
        self.store = store
        self.vocab = vocab or vocabulary()
        self._fetch = fetch or _github.download
        # Asking for the current commit lets an unchanged repository be skipped without downloading it.
        self._head = head or (_github.head_commit if fetch is None else (lambda spec: ""))
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript("BEGIN IMMEDIATE;")
            migrate_statements(conn)
            conn.execute("COMMIT")
            for row in conn.execute("SELECT id, name FROM apps"):  # each family app is a tag of the app facet
                if row["id"] not in self.vocab.tags:
                    self.vocab.add(row["id"], "app", row["name"])

    # ---- storage plumbing ------------------------------------------------------------------------------------

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _tx(self, *, write=False):
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # ---- settings --------------------------------------------------------------------------------------------

    DEFAULT_SETTINGS = {"rescan_hours": 12, "discovery_feed": True, "discovery_batch": 15, "review_batch": 40,
                        "family_sync": True}

    def settings(self) -> dict:
        with self._tx() as conn:
            stored = {r["key"]: json.loads(r["value"]) for r in conn.execute(
                "SELECT key, value FROM settings WHERE key != 'schema'")}
        return {**self.DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in self.DEFAULT_SETTINGS}}

    def configure(self, **changes) -> dict:
        unknown = set(changes) - set(self.DEFAULT_SETTINGS)
        if unknown:
            raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
        if "rescan_hours" in changes and not 1 <= float(changes["rescan_hours"]) <= 24 * 30:
            raise ValueError("rescan_hours must be between 1 and 720")
        if "discovery_batch" in changes and not 0 <= int(changes["discovery_batch"]) <= 50:
            raise ValueError("discovery_batch must be between 0 and 50")
        if "review_batch" in changes and not 0 <= int(changes["review_batch"]) <= 200:
            raise ValueError("review_batch must be between 0 and 200")
        with self._tx(write=True) as conn:
            for key, value in changes.items():
                conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                             (key, _json(value)))
        return self.settings()

    # ---- sources ---------------------------------------------------------------------------------------------

    def add_source(self, kind: str, location: str, *, label: str = "", license: str = "", state: str = "candidate",
                   trust_prior: float | None = None, watch: bool = True, source_id: str = "") -> dict:
        if kind not in ("folder", "github"):
            raise ValueError("kind must be folder or github")
        if state not in ("candidate", "shelved"):
            raise ValueError("state must be candidate or shelved")
        location = str(location or "").strip()
        if kind == "github":
            spec = _github.parse_spec(location)
            location = _github.spec_text(spec)
            base = f"{spec['owner']}-{spec['repo']}" + (f"-{spec['path']}" if spec["path"] else "")
            label = label or location
        else:
            folder = Path(location).expanduser()
            if not folder.is_dir():
                raise ValueError("That folder does not exist on this computer")
            location = str(folder.resolve())
            base = label or folder.name
        source_id = slugify(source_id or base, 60) or hashlib.sha256(location.encode()).hexdigest()[:12]
        prior = (0.7 if state == "shelved" else 0.5) if trust_prior is None else float(trust_prior)
        if not 0.05 <= prior <= 0.95:
            raise ValueError("trust_prior must be between 0.05 and 0.95")
        with self._tx(write=True) as conn:
            same = conn.execute("SELECT id FROM sources WHERE kind = ? AND location = ?", (kind, location)).fetchone()
            if same is not None:
                source_id = same["id"]
            elif conn.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone():
                source_id = f"{source_id}-{hashlib.sha256(location.encode()).hexdigest()[:6]}"
            conn.execute("""
                INSERT INTO sources(id, kind, location, label, license, default_state, trust_prior, watch, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET label = excluded.label, license = excluded.license,
                  default_state = excluded.default_state, trust_prior = excluded.trust_prior, watch = excluded.watch
            """, (source_id, kind, location, label or base, license.strip(), state, prior, int(bool(watch)), _now()))
        return self.source(source_id)

    def _source_row(self, conn, row) -> dict:
        out = dict(row)
        out["watch"] = bool(out["watch"])
        out["last_result"] = json.loads(out["last_result"] or "{}")
        out["skills"] = conn.execute("SELECT COUNT(*) FROM skills WHERE source_id = ? AND missing = 0",
                                     (row["id"],)).fetchone()[0]
        out.pop("root", None)
        return out

    def source(self, source_id: str) -> dict | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
            return self._source_row(conn, row) if row is not None else None

    def sources(self) -> list[dict]:
        with self._tx() as conn:
            return [self._source_row(conn, r) for r in conn.execute("SELECT * FROM sources ORDER BY label COLLATE NOCASE")]

    def remove_source(self, source_id: str, *, keep_skills: bool = False) -> dict:
        """Forget a source. Its skills are retired (kept, never suggested) unless ``keep_skills``."""
        with self._tx(write=True) as conn:
            if conn.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone() is None:
                raise KeyError(source_id)
            retired = 0
            if not keep_skills:
                retired = conn.execute("UPDATE skills SET state = 'retired', updated_at = ? WHERE source_id = ? AND state != 'retired'",
                                       (_now(), source_id)).rowcount
            conn.execute("DELETE FROM source_files WHERE source_id = ?", (source_id,))
            conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        return {"removed": source_id, "retired": retired}

    def _own_source(self) -> str:
        own = self.dir / "own"
        own.mkdir(exist_ok=True)
        with self._tx() as conn:
            exists = conn.execute("SELECT 1 FROM sources WHERE id = ?", (OWN_SOURCE,)).fetchone()
        if not exists:
            self.add_source("folder", str(own), label="Written here", license="own", state="shelved",
                            trust_prior=0.7, watch=True, source_id=OWN_SOURCE)
        return OWN_SOURCE

    # ---- scanning --------------------------------------------------------------------------------------------

    def scan(self, source_id: str | None = None, *, force: bool = False) -> dict:
        """Read one source, or every watched one. Returns what changed, per source."""
        with self._tx() as conn:
            if source_id is None:
                rows = conn.execute("SELECT * FROM sources WHERE watch = 1 ORDER BY id").fetchall()
            else:
                rows = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchall()
                if not rows:
                    raise KeyError(source_id)
        reports, changed = [], []
        for row in rows:
            try:
                report, slugs = self._scan_one(dict(row), force)
                changed += slugs
            except Exception as exc:  # one unreadable source must not stop the others
                report = {"source": row["id"], "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
            with self._tx(write=True) as conn:
                conn.execute("UPDATE sources SET last_scan = ?, last_result = ? WHERE id = ?",
                             (_now(), _json(report), row["id"]))
            reports.append(report)
        if changed:
            self._tail_tags(changed)
            self._mark_duplicates(changed)
            self._embed(changed)
            self._mirror(changed)
        return {"ok": all(r.get("ok") for r in reports), "sources": reports,
                "added": sum(r.get("added", 0) for r in reports), "updated": sum(r.get("updated", 0) for r in reports)}

    def _scan_one(self, source: dict, force: bool) -> tuple[dict, list[str]]:
        report = {"source": source["id"], "ok": True, "added": 0, "updated": 0, "unchanged": 0, "copies": 0,
                  "gone": 0, "flagged": 0}
        revision = source["revision"]
        if source["kind"] == "github":
            spec = _github.parse_spec(source["location"])
            checkout = self.dir / "cache" / source["id"]
            current = "" if force else self._head(spec)
            if current and current == revision and checkout.is_dir():
                with self._tx() as conn:
                    report["unchanged"] = conn.execute("SELECT COUNT(*) FROM source_files WHERE source_id = ?",
                                                       (source["id"],)).fetchone()[0]
                report.update(found=report["unchanged"], license=source["license"], revision=revision, same_commit=True)
                return report, []
            revision = _github.unpack(self._fetch(spec), checkout)
            root = checkout / spec["path"] if spec["path"] else checkout
            license_root = checkout
            base_url = f"https://github.com/{spec['owner']}/{spec['repo']}/blob/{revision or spec['ref'] or 'HEAD'}/"
            prefix = f"{spec['path']}/" if spec["path"] else ""
        else:
            root = license_root = Path(source["location"])
            base_url, prefix = "", ""
            if not root.is_dir():
                raise FileNotFoundError("the folder is not there")
        source_license = source["license"] or license_in(license_root) or license_in(root)
        now, seen, changed = _now(), set(), []
        parsed = [s for s in (read_skill(p, root) for p in discover(root)) if s is not None]
        with self._tx(write=True) as conn:
            known = {r["path"]: r for r in conn.execute("SELECT * FROM source_files WHERE source_id = ?", (source["id"],))}
            for skill in parsed:
                seen.add(skill["path"])
                previous = known.get(skill["path"])
                if previous is not None and previous["sha256"] == skill["sha256"] and not force:
                    report["unchanged"] += 1
                    conn.execute("UPDATE source_files SET seen_at = ? WHERE source_id = ? AND path = ?",
                                 (now, source["id"], skill["path"]))
                    conn.execute("UPDATE skills SET missing = 0 WHERE slug = ? AND source_id = ?", (previous["slug"], source["id"]))
                    continue
                slug = previous["slug"] if previous is not None else skill["slug"]
                holder = conn.execute("SELECT source_id, sha256, origin_path FROM skills WHERE slug = ?", (slug,)).fetchone()
                if holder is not None and (holder["source_id"], holder["origin_path"]) != (source["id"], skill["path"]):
                    if holder["sha256"] == skill["sha256"]:
                        report["copies"] += 1
                        conn.execute("INSERT OR REPLACE INTO source_files VALUES (?, ?, ?, ?, ?)",
                                     (source["id"], skill["path"], skill["sha256"], slug, now))
                        continue
                    if holder["source_id"] != source["id"]:
                        slug = f"{skill['slug']}--{source['id']}"[:120]
                    else:  # two skills of one source share a name: tell them apart by where they live
                        where = slugify(Path(skill["path"]).parent.as_posix() if Path(skill["path"]).name.lower() == "skill.md"
                                        else Path(skill["path"]).with_suffix("").as_posix(), 60)
                        slug = f"{skill['slug']}--{where}"[:120]
                    taken = conn.execute("SELECT source_id, origin_path FROM skills WHERE slug = ?", (slug,)).fetchone()
                    if taken is not None and (taken["source_id"], taken["origin_path"]) != (source["id"], skill["path"]):
                        slug = f"{slug[:100]}-{skill['sha256'][:8]}"
                is_new = conn.execute("SELECT 1 FROM skills WHERE slug = ?", (slug,)).fetchone() is None
                folder = Path(skill["path"]).parent.as_posix()
                stated = detect_license(skill["license"]) or (skill["license"] if reuse_of(skill["license"]) != "check" else "")
                skill_license = (stated or (license_in(root / folder) if folder != "." else "") or source_license
                                 or skill["license"][:80])
                self._save(conn, slug, skill, source, skill_license,
                           base_url + prefix + skill["path"] if base_url else "", now)
                conn.execute("INSERT OR REPLACE INTO source_files VALUES (?, ?, ?, ?, ?)",
                             (source["id"], skill["path"], skill["sha256"], slug, now))
                report["added" if is_new else "updated"] += 1
                report["flagged"] += bool(skill["flags"])
                changed.append(slug)
            for path, previous in known.items():
                if path not in seen:
                    report["gone"] += conn.execute(
                        "UPDATE skills SET missing = 1 WHERE slug = ? AND source_id = ? AND missing = 0",
                        (previous["slug"], source["id"])).rowcount
            conn.execute("UPDATE sources SET revision = ?, root = ?, license = CASE WHEN license = '' THEN ? ELSE license END WHERE id = ?",
                         (revision, str(root), source_license, source["id"]))
        report["found"] = len(parsed)
        report["license"] = source_license
        if revision:
            report["revision"] = revision
        return report, changed

    def _save(self, conn, slug: str, skill: dict, source: dict, license_name: str, url: str, now: str) -> None:
        old = conn.execute("SELECT state, created_at FROM skills WHERE slug = ?", (slug,)).fetchone()
        state = old["state"] if old is not None else source["default_state"]
        if old is None and skill["status"] in ("draft", "proposed", "experimental"):
            state = "candidate"
        if old is None and skill["status"] in ("deprecated", "retired", "archived"):
            state = "retired"
        meta = {k: skill[k] for k in ("apps", "triggers", "author", "accepts", "produces") if skill[k]}
        conn.execute("""
            INSERT INTO skills(slug, name, description, category, body, meta, files, version, state, source_id,
                               origin_path, origin_url, license, reuse, sha256, quality, flags, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET name = excluded.name, description = excluded.description,
              category = CASE WHEN skills.category != '' AND excluded.category = '' THEN skills.category ELSE excluded.category END,
              body = excluded.body, meta = excluded.meta, files = excluded.files, version = excluded.version,
              origin_path = excluded.origin_path, origin_url = excluded.origin_url, license = excluded.license,
              reuse = excluded.reuse, sha256 = excluded.sha256, quality = excluded.quality, flags = excluded.flags,
              missing = 0, updated_at = excluded.updated_at
        """, (slug, skill["name"], skill["description"], skill["category"], skill["body"], _json(meta),
              _json(skill["files"]), skill["version"], state, source["id"], skill["path"], url, license_name,
              reuse_of(license_name), skill["sha256"], skill["quality"], _json(skill["flags"]), now, now))
        conn.execute("DELETE FROM skill_tags WHERE slug = ? AND origin IN ('author', 'auto')", (slug,))
        author = []
        for tag in skill["tags"] + skill["apps"]:
            tag = self.vocab.canonical(tag)
            if tag and tag not in author:
                author.append(tag)
        inferred = [t for t in self.vocab.infer(skill["name"], skill["description"], " ".join(skill["triggers"]))
                    if t not in author]
        for origin, tags in (("author", author), ("auto", inferred)):
            for tag in tags:
                conn.execute("INSERT OR IGNORE INTO skill_tags(slug, tag, origin) VALUES (?, ?, ?)", (slug, tag, origin))
        self._index(conn, slug)

    def _index(self, conn, slug: str) -> None:
        row = conn.execute("SELECT name, description, body, meta FROM skills WHERE slug = ?", (slug,)).fetchone()
        tags = [r["tag"] for r in conn.execute("SELECT tag FROM skill_tags WHERE slug = ? AND origin != 'removed'", (slug,))]
        spoken = []
        for tag in tags:
            info = self.vocab.tags.get(tag) or {}
            spoken += [tag, info.get("es", ""), *info.get("aliases", [])]
        triggers = " ".join(json.loads(row["meta"]).get("triggers", []))
        conn.execute("DELETE FROM skills_fts WHERE slug = ?", (slug,))
        conn.execute("INSERT INTO skills_fts(slug, name, description, tags, body) VALUES (?, ?, ?, ?, ?)",
                     (slug, f"{row['name']} {slug.replace('-', ' ')}", f"{row['description']} {triggers}",
                      " ".join(s.replace("-", " ") for s in spoken if s), row["body"]))

    def _tail_tags(self, slugs: list[str]) -> None:
        """Tag a skill with the words of its own name that other skills already carry as tags."""
        with self._tx(write=True) as conn:
            popular = {r["tag"] for r in conn.execute(
                "SELECT tag FROM skill_tags WHERE origin IN ('author', 'curated') GROUP BY tag HAVING COUNT(*) >= 2")}
            for slug in slugs:
                row = conn.execute("SELECT name FROM skills WHERE slug = ?", (slug,)).fetchone()
                if row is None:
                    continue
                added = False
                for word in set(words(f"{row['name']} {slug.split('--')[0]}")):
                    tag = self.vocab.canonical(word)
                    if tag in popular and len(tag) > 2:
                        added |= conn.execute("INSERT OR IGNORE INTO skill_tags(slug, tag, origin) VALUES (?, ?, 'auto')",
                                              (slug, tag)).rowcount > 0
                if added:
                    self._index(conn, slug)

    def _mark_duplicates(self, slugs: list[str]) -> None:
        """Point each changed skill at an older near-copy, if there is one. The copy stays readable."""
        with self._tx(write=True) as conn:
            rows = conn.execute("""
                SELECT s.slug, s.body, s.sha256, s.state, s.created_at, s.duplicate_of, src.trust_prior
                FROM skills AS s LEFT JOIN sources AS src ON src.id = s.source_id WHERE s.missing = 0
            """).fetchall()
            bodies = {r["slug"]: tokens(r["body"]) for r in rows}
            info = {r["slug"]: r for r in rows}

            def rank(slug):  # the original is the reviewed one, then the more trusted source, then the older
                r = info[slug]
                return (r["state"] != "shelved", -(r["trust_prior"] or 0.5), r["created_at"], slug)

            for slug in slugs:
                if slug not in bodies:
                    continue
                mine, best = bodies[slug], None
                for other, theirs in bodies.items():
                    if other == slug or info[other]["duplicate_of"]:
                        continue
                    same = info[other]["sha256"] == info[slug]["sha256"]
                    if same or (len(mine) >= 25 and containment(mine, theirs) >= 0.9 and jaccard(mine, theirs) >= 0.8):
                        if rank(other) < rank(slug) and (best is None or rank(other) < rank(best)):
                            best = other
                conn.execute("UPDATE skills SET duplicate_of = ? WHERE slug = ?", (best, slug))

    def _embed(self, slugs: list[str] | None = None, *, limit: int = 2000) -> int:
        """Give the named skills a vector, or every skill that lacks one of the model in use. Returns how many."""
        if self.embedder is None:
            return 0
        from ..store._embeddings import embed_documents, embed_query
        if slugs is None:
            probe, _status = embed_query(self.embedder, "skill")
            if probe is None:
                return 0
            with self._tx() as conn:
                slugs = [r["slug"] for r in conn.execute("""
                    SELECT s.slug FROM skills AS s LEFT JOIN skill_vecs AS v ON v.slug = s.slug
                    WHERE s.missing = 0 AND (v.slug IS NULL OR v.sha256 != s.sha256 OR v.model != ? OR v.dim != ?)
                    ORDER BY s.state = 'shelved' DESC, s.slug LIMIT ?""", (probe[0], probe[1], limit))]
        if not slugs:
            return 0
        with self._tx() as conn:
            rows = conn.execute(
                f"SELECT slug, name, description, sha256 FROM skills WHERE slug IN ({','.join('?' * len(slugs))})",
                slugs).fetchall()
            texts = []
            for r in rows:
                tags = [t["tag"] for t in conn.execute("SELECT tag FROM skill_tags WHERE slug = ? AND origin != 'removed'", (r["slug"],))]
                texts.append(f"{r['name']}\n{r['description']}\n{', '.join(tags)}")
        vectors = embed_documents(self.embedder, texts) if texts else None
        if vectors is None:
            return 0
        model, dim, blobs = vectors
        with self._tx(write=True) as conn:
            for r, blob in zip(rows, blobs):
                conn.execute("INSERT OR REPLACE INTO skill_vecs(slug, model, dim, sha256, vector) VALUES (?, ?, ?, ?, ?)",
                             (r["slug"], model, dim, r["sha256"], blob))
        return len(rows)

    def index_meaning(self) -> dict:
        """Bring the meaning index up to date with the model in use."""
        done = self._embed(None)
        with self._tx() as conn:
            total = conn.execute("SELECT COUNT(*) FROM skill_vecs").fetchone()[0]
        return {"embedded": done, "indexed": total, "model_available": self.embedder is not None}

    def _mirror(self, slugs: list[str]) -> None:
        """Make the skills findable through the general store too."""
        if self.store is None:
            return
        for slug in slugs:
            skill = self.get(slug, log=False)
            if skill is None:
                continue
            try:
                self.store.put_item(
                    f"hoard://mopple/skill/{slug}", "skill", skill["name"],
                    f"{skill['description']}\n{', '.join(skill['tags'])}", by_app="mopple",
                    source={"skillbank": skill["source"], "path": skill["origin_path"], "url": skill["origin_url"]},
                    meta={"category": skill["category"], "tags": skill["tags"], "state": skill["state"]})
            except Exception:  # the bank stays usable when the store is not
                continue

    # ---- reading ---------------------------------------------------------------------------------------------

    _SUMMARY = """s.slug, s.name, s.description, s.category, s.version, s.state, s.source_id, s.origin_url,
        s.license, s.reuse, s.quality, s.flags, s.served, s.opened, s.uses, s.helpful, s.unhelpful,
        s.duplicate_of, s.missing, s.updated_at, s.last_used_at, s.meta, src.label AS source_label,
        COALESCE(src.trust_prior, 0.5) AS prior"""

    def _summary(self, conn, row) -> dict:
        tags = conn.execute("SELECT tag, origin FROM skill_tags WHERE slug = ? AND origin != 'removed' ORDER BY origin = 'auto', tag",
                            (row["slug"],)).fetchall()
        meta = json.loads(row["meta"] or "{}")
        return {
            "slug": row["slug"], "name": row["name"], "description": row["description"], "category": row["category"],
            "tags": [t["tag"] for t in tags], "auto_tags": [t["tag"] for t in tags if t["origin"] == "auto"],
            "apps": meta.get("apps", []), "version": row["version"], "state": row["state"],
            "source": row["source_id"], "source_label": row["source_label"] or row["source_id"],
            "origin_url": row["origin_url"], "license": row["license"], "reuse": row["reuse"],
            "quality": row["quality"], "flags": json.loads(row["flags"] or "[]"),
            "trust": trust_of(row["helpful"], row["unhelpful"], row["prior"]),
            "served": row["served"], "opened": row["opened"], "uses": row["uses"], "helpful": row["helpful"],
            "unhelpful": row["unhelpful"], "duplicate_of": row["duplicate_of"], "missing": bool(row["missing"]),
            "updated_at": row["updated_at"], "last_used_at": row["last_used_at"],
        }

    def get(self, slug: str, *, actor: str = "", app: str = "", log: bool = True) -> dict | None:
        with self._tx(write=log) as conn:
            row = conn.execute(f"SELECT {self._SUMMARY}, s.body, s.files, s.origin_path FROM skills AS s "
                               "LEFT JOIN sources AS src ON src.id = s.source_id WHERE s.slug = ?", (slug,)).fetchone()
            if row is None:
                return None
            out = self._summary(conn, row)
            meta = json.loads(row["meta"] or "{}")
            read = conn.execute("SELECT model, procedure, quality, reason, at, sha256 FROM reviews WHERE slug = ?", (slug,)).fetchone()
            out["review"] = None if read is None else {
                "model": read["model"], "procedure": bool(read["procedure"]), "quality": read["quality"],
                "reason": read["reason"], "at": read["at"]}
            out.update(body=row["body"], files=json.loads(row["files"] or "[]"), origin_path=row["origin_path"],
                       triggers=meta.get("triggers", []), accepts=meta.get("accepts", []), produces=meta.get("produces", []),
                       author=meta.get("author", ""))
            out["copies"] = [r["slug"] for r in conn.execute("SELECT slug FROM skills WHERE duplicate_of = ? ORDER BY slug", (slug,))]
            if log:
                self._event(conn, slug, "opened", actor, app, "", "")
        return out

    def read_file(self, slug: str, path: str) -> dict:
        """A support file of a skill, as text, read from where the source keeps it."""
        with self._tx() as conn:
            row = conn.execute("SELECT s.files, s.origin_path, src.root FROM skills AS s LEFT JOIN sources AS src "
                               "ON src.id = s.source_id WHERE s.slug = ?", (slug,)).fetchone()
        if row is None:
            raise KeyError(slug)
        wanted = Path(str(path or "")).as_posix()
        if wanted not in {f["path"] for f in json.loads(row["files"] or "[]")}:
            raise KeyError(path)
        folder = (Path(row["root"] or "") / row["origin_path"]).parent.resolve()
        target = (folder / wanted).resolve()
        if folder not in target.parents or not target.is_file():
            raise KeyError(path)
        raw = target.read_bytes()[:400_000]
        return {"slug": slug, "path": wanted, "bytes": target.stat().st_size, "text": raw.decode("utf-8", errors="replace")}

    def search(self, query: str = "", *, tags=None, category: str = "", state: str = "", source: str = "",
               app: str = "", include_copies: bool = False, limit: int = 30, offset: int = 0) -> dict:
        """Browse the bank. With a query the order is relevance; without one it is trust, then use, then name."""
        wanted = [self.vocab.canonical(t) for t in (tags or []) if str(t).strip()]
        where, params = ["s.missing = 0"], []
        if state:
            if state not in STATES:
                raise ValueError("state must be candidate, shelved or retired")
            where.append("s.state = ?"); params.append(state)
        else:
            where.append("s.state != 'retired'")
        if category:
            where.append("s.category = ?"); params.append(tag_form(category))
        if source:
            where.append("s.source_id = ?"); params.append(source)
        if not include_copies:
            where.append("s.duplicate_of IS NULL")
        for tag in wanted:
            where.append("EXISTS (SELECT 1 FROM skill_tags t WHERE t.slug = s.slug AND t.tag = ? AND t.origin != 'removed')")
            params.append(tag)
        if app:
            where.append("EXISTS (SELECT 1 FROM skill_tags t WHERE t.slug = s.slug AND t.tag = ? AND t.origin != 'removed')")
            params.append(self.vocab.canonical(app))
        with self._tx() as conn:
            allowed = {r["slug"] for r in conn.execute(
                f"SELECT s.slug FROM skills AS s WHERE {' AND '.join(where)}", params)}
            if str(query or "").strip():
                ranked = [e for e in self._rank(conn, query, app, suggest=False) if e["slug"] in allowed]
                order = [e["slug"] for e in ranked]
                scores = {e["slug"]: e for e in ranked}
            else:
                order = [r["slug"] for r in conn.execute(f"""
                    SELECT s.slug FROM skills AS s LEFT JOIN sources AS src ON src.id = s.source_id
                    WHERE {' AND '.join(where)}
                    ORDER BY (s.helpful + {PRIOR_WEIGHT} * COALESCE(src.trust_prior, 0.5)) / (s.helpful + s.unhelpful + {PRIOR_WEIGHT}) DESC,
                             s.uses DESC, s.name COLLATE NOCASE""", params)]
                scores = {}
            page = order[offset:offset + limit]
            items = []
            for slug in page:
                row = conn.execute(f"SELECT {self._SUMMARY} FROM skills AS s LEFT JOIN sources AS src "
                                   "ON src.id = s.source_id WHERE s.slug = ?", (slug,)).fetchone()
                item = self._summary(conn, row)
                if slug in scores:
                    item["score"] = round(scores[slug]["score"], 4)
                    item["why"] = scores[slug]["why"]
                items.append(item)
        return {"total": len(order), "offset": offset, "items": items}

    # ---- ranking ---------------------------------------------------------------------------------------------

    def _rank(self, conn, need: str, app: str = "", *, suggest: bool = True, info: dict | None = None) -> list[dict]:
        """Proposals for a need, strongest first. ``suggest`` leaves out what must not be offered: retired skills,
        missing ones and copies."""
        need_words = words(need)
        need_tokens = frozenset(need_words)
        if not need_tokens:
            return []
        need_tags = self.vocab.infer(need)
        for token in need_tokens:  # a word that is itself a tag someone wrote, outside the core vocabulary
            if token not in need_tags and conn.execute("SELECT 1 FROM skill_tags WHERE tag = ? LIMIT 1", (token,)).fetchone():
                need_tags.append(token)
        signals: dict[str, list[tuple[str, float]]] = {}

        # A need in one language also searches the other spellings of its tags, each as a phrase.
        phrases = {f'"{t}"*' for t in need_tokens}
        same: dict[str, frozenset] = {}  # per word of the need, the words that mean the same
        for token in need_tokens:
            tag = self.vocab.canonical(token)
            spellings = (tag, *(self.vocab.tags.get(tag) or {}).get("aliases", [])) if tag in self.vocab.tags else ()
            same[token] = frozenset({token}) | frozenset(w for sp in spellings for w in [" ".join(words(sp.replace("-", " ")))] if w)
        for tag in need_tags:
            for spelling in (tag, *(self.vocab.tags.get(tag) or {}).get("aliases", [])):
                phrase = " ".join(words(spelling.replace("-", " ")))
                if phrase:
                    phrases.add(f'"{phrase}"')
        match = " OR ".join(sorted(phrases))
        try:
            text_rows = conn.execute("""
                SELECT slug, -bm25(skills_fts, 0.0, 6.0, 4.0, 5.0, 1.0) AS relevance FROM skills_fts
                WHERE skills_fts MATCH ? ORDER BY relevance DESC LIMIT 80""", (match,)).fetchall()
        except sqlite3.OperationalError:
            text_rows = []
        if text_rows:
            top = max(text_rows[0]["relevance"], 1e-9)
            signals["text"] = [(r["slug"], r["relevance"] / top) for r in text_rows]

        matched_tags: dict[str, list[str]] = {}
        if need_tags:
            total = max(conn.execute("SELECT COUNT(*) FROM skills WHERE missing = 0").fetchone()[0], 1)
            idf = {}
            for tag in need_tags:
                df = conn.execute("SELECT COUNT(*) FROM skill_tags WHERE tag = ? AND origin != 'removed'", (tag,)).fetchone()[0]
                idf[tag] = math.log(1.0 + total / (1.0 + df))
            weight = sum(idf.values()) or 1.0
            tag_scores: dict[str, float] = {}
            for r in conn.execute(
                    f"SELECT slug, tag, origin FROM skill_tags WHERE origin != 'removed' AND tag IN ({','.join('?' * len(need_tags))})",
                    need_tags):
                tag_scores[r["slug"]] = tag_scores.get(r["slug"], 0.0) + idf[r["tag"]] * TAG_ORIGIN_WEIGHT.get(r["origin"], 1.0)
                matched_tags.setdefault(r["slug"], []).append(r["tag"])
            signals["tags"] = sorted(((s, v / weight) for s, v in tag_scores.items()), key=lambda p: (-p[1], p[0]))[:80]

        # Skills whose own name says a word of the need are about it; a word many names share says less.
        names = {r["slug"]: f" {' '.join(words(r['name'] + ' ' + r['slug'].split('--')[0]))} "
                 for r in conn.execute("SELECT slug, name FROM skills WHERE missing = 0")}
        holders = {token: [slug for slug, padded in names.items() if any(f" {w} " in padded for w in same[token])]
                   for token in need_tokens}
        rarity = {token: math.log(1.0 + len(names) / (1.0 + len(found))) for token, found in holders.items()}
        whole = sum(rarity.values()) or 1.0
        named: dict[str, float] = {}
        for token, found in holders.items():
            for slug in found:
                named[slug] = named.get(slug, 0.0) + rarity[token] / whole
        if named:
            best = max(named.values())
            signals["name"] = sorted(((s, v / best) for s, v in named.items()), key=lambda p: (-p[1], p[0]))[:80]

        meaning, status = self._meaning(conn, need)
        if info is not None:
            info["meaning"] = status
        close: dict[str, float] = {}
        if meaning:
            top = meaning[0][1]
            spread = max(top - MEANING_FLOOR, 1e-6)
            signals["meaning"] = [(slug, max(sim - MEANING_FLOOR, 0.0) / spread) for slug, sim in meaning]
            close = dict(meaning)

        slugs = sorted({slug for proposals in signals.values() for slug, _ in proposals})
        if not slugs:
            return []
        heads, priors, coverage, terms, said = {}, {}, {}, {}, {}
        app_tag = self.vocab.canonical(app) if app else ""
        rows = conn.execute(f"""
            SELECT s.slug, s.name, s.description, s.meta, s.state, s.quality, s.flags, s.helpful, s.unhelpful,
                   s.duplicate_of, s.missing, COALESCE(src.trust_prior, 0.5) AS prior
            FROM skills AS s LEFT JOIN sources AS src ON src.id = s.source_id
            WHERE s.slug IN ({','.join('?' * len(slugs))})""", slugs).fetchall()
        for r in rows:
            slug = r["slug"]
            tags = [t["tag"] for t in conn.execute("SELECT tag FROM skill_tags WHERE slug = ? AND origin != 'removed'", (slug,))]
            meta = json.loads(r["meta"] or "{}")
            spoken = []
            for tag in tags:
                spoken += [tag, *(self.vocab.tags.get(tag) or {}).get("aliases", [])]
            heads[slug] = tokens(f"{r['name']} {slug} {r['description']}")
            reach = heads[slug] | tokens(" ".join(spoken)) | tokens(" ".join(meta.get("triggers", [])))
            terms[slug] = sorted(need_tokens & reach)
            said[slug] = len(terms[slug]) / len(need_tokens)
            coverage[slug] = 0.6 * said[slug] + 0.4 * named.get(slug, 0.0)
            if close.get(slug, 0.0) >= MEANING_NEAR:  # says the same in other words
                coverage[slug] = max(coverage[slug], 0.85 * (close[slug] - MEANING_FLOOR) / (1.0 - MEANING_FLOOR) + 0.45)
            if suggest and (r["state"] == "retired" or r["missing"] or r["duplicate_of"]):
                priors[slug] = 0.0
                continue
            prior = (0.8 + 0.4 * trust_of(r["helpful"], r["unhelpful"], r["prior"])) * (0.9 + 0.2 * r["quality"])
            prior *= STATE_WEIGHT.get(r["state"], 1.0)
            if app_tag and (app_tag in tags or app_tag in meta.get("apps", [])):
                prior *= 1.2
            if json.loads(r["flags"] or "[]"):
                prior *= 0.6
            priors[slug] = prior
        ranked = _rank.pool(signals, coverage, priors)
        for entry in ranked:
            entry["coverage"] = round(said.get(entry["slug"], 0.0), 3)
            entry["head"] = heads.get(entry["slug"], frozenset())
            if entry["slug"] in close:
                entry["signals"]["meaning"] = round(close[entry["slug"]], 4)  # report the similarity itself
            entry["why"] = {"signals": entry["signals"], "matched_tags": sorted(set(matched_tags.get(entry["slug"], []))),
                            "matched_terms": terms.get(entry["slug"], []), "coverage": entry["coverage"],
                            "agreement": entry["agreement"]}
        return [e for e in ranked if e["score"] > 0]

    def _meaning(self, conn, need: str) -> tuple[list[tuple[str, float]], str]:
        if self.embedder is None:
            return [], "no_model"
        from ..hoard_link.docs.vecmath import topk, unpack_vec
        from ..store._embeddings import embed_query
        query, status = embed_query(self.embedder, need)
        if query is None:
            return [], "no_model" if status == "no_model" else "model_unavailable"
        model, dim, vector = query
        rows = conn.execute("SELECT slug, vector FROM skill_vecs WHERE model = ? AND dim = ?", (model, dim)).fetchall()
        if not rows:
            return [], "not_indexed"
        matrix = [unpack_vec(r["vector"], dim) for r in rows]
        return [(rows[pos]["slug"], float(sim)) for pos, sim in topk(matrix, vector, 40, min_score=MEANING_FLOOR)], "used"

    def recommend(self, need: str, *, app: str = "", actor: str = "", limit: int = 5, include_candidates: bool = True) -> dict:
        """The skills that best fit a stated need, each with the reason. An unserved need is kept as a gap."""
        need = " ".join(str(need or "").split())
        if not need:
            raise ValueError("Say what the work is")
        with self._tx(write=True) as conn:
            info: dict = {}
            ranked = self._rank(conn, need, app, info=info)
            if not include_candidates:
                shelved = {r["slug"] for r in conn.execute("SELECT slug FROM skills WHERE state = 'shelved'")}
                ranked = [e for e in ranked if e["slug"] in shelved]
            chosen = _rank.select(ranked, {e["slug"]: e["head"] for e in ranked}, limit)
            items = []
            for entry in chosen:
                row = conn.execute(f"SELECT {self._SUMMARY} FROM skills AS s LEFT JOIN sources AS src "
                                   "ON src.id = s.source_id WHERE s.slug = ?", (entry["slug"],)).fetchone()
                item = self._summary(conn, row)
                item["score"] = round(entry["score"], 4)
                item["why"] = entry["why"]
                items.append(item)
                self._event(conn, entry["slug"], "served", actor, app, need, "")
            best = chosen[0] if chosen else None
            strong = best is not None and (best["coverage"] >= GAP_COVERAGE or best["signals"].get("meaning", 0) >= MEANING_SERVES)
            gap = None
            if not strong:
                gap = self._gap(conn, need, app, best)
        return {"need": need, "items": items, "served": strong, "gap": gap, "meaning": info.get("meaning", "no_model")}

    # ---- use, feedback, gaps ---------------------------------------------------------------------------------

    def _event(self, conn, slug, event, actor, app, need, note) -> None:
        now = _now()
        conn.execute("INSERT INTO usage(slug, event, actor, app, need, note, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (slug, event, str(actor or "")[:80], str(app or "")[:60], str(need or "")[:500], str(note or "")[:500], now))
        column = {"served": "served", "opened": "opened", "used": "uses", "helpful": "helpful", "unhelpful": "unhelpful"}[event]
        extra = ", last_used_at = ?" if event in ("used", "helpful") else ""
        conn.execute(f"UPDATE skills SET {column} = {column} + 1{extra} WHERE slug = ?",
                     (now, slug) if extra else (slug,))

    def feedback(self, slug: str, outcome: str, *, actor: str = "", app: str = "", need: str = "", note: str = "") -> dict:
        """Say how a skill did: used (it was followed), helpful (it led to a good result) or unhelpful."""
        if outcome not in ("used", "helpful", "unhelpful"):
            raise ValueError("outcome must be used, helpful or unhelpful")
        with self._tx(write=True) as conn:
            if conn.execute("SELECT 1 FROM skills WHERE slug = ?", (slug,)).fetchone() is None:
                raise KeyError(slug)
            self._event(conn, slug, outcome, actor, app, need, note)
            if outcome == "helpful":
                self._event(conn, slug, "used", actor, app, need, "")
                norm = " ".join(sorted(tokens(need)))
                if norm:
                    conn.execute("UPDATE gaps SET resolved_by = ? WHERE norm = ? AND resolved_by IS NULL", (slug, norm))
        return self.get(slug, log=False)

    def _gap(self, conn, need, app, best) -> dict | None:
        norm = " ".join(sorted(tokens(need)))
        if not norm:
            return None
        now = _now()
        conn.execute("""
            INSERT INTO gaps(norm, need, app, best, best_slug, first_at, last_at) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(norm) DO UPDATE SET hits = hits + 1, last_at = excluded.last_at, best = excluded.best,
              best_slug = excluded.best_slug, resolved_by = NULL
        """, (norm, need[:500], str(app or "")[:60], round(best["score"], 4) if best else 0.0,
              best["slug"] if best else "", now, now))
        return dict(conn.execute("SELECT need, app, hits, best, best_slug, first_at, last_at FROM gaps WHERE norm = ?",
                                 (norm,)).fetchone())

    def gaps(self, limit: int = 30, *, include_resolved: bool = False) -> list[dict]:
        with self._tx() as conn:
            where = "" if include_resolved else "WHERE resolved_by IS NULL"
            return [dict(r) for r in conn.execute(
                f"SELECT need, app, hits, best, best_slug, first_at, last_at, resolved_by FROM gaps {where} "
                "ORDER BY hits DESC, last_at DESC LIMIT ?", (limit,))]

    def close_gap(self, need: str, slug: str = "") -> bool:
        norm = " ".join(sorted(tokens(need)))
        with self._tx(write=True) as conn:
            return conn.execute("UPDATE gaps SET resolved_by = ? WHERE norm = ?", (slug or "dismissed", norm)).rowcount > 0

    # ---- curating and writing --------------------------------------------------------------------------------

    def curate(self, slug: str, *, state: str | None = None, category: str | None = None, add_tags=(), remove_tags=(),
               duplicate_of: str | None = None) -> dict:
        if state is not None and state not in STATES:
            raise ValueError("state must be candidate, shelved or retired")
        with self._tx(write=True) as conn:
            if conn.execute("SELECT 1 FROM skills WHERE slug = ?", (slug,)).fetchone() is None:
                raise KeyError(slug)
            if state is not None:
                conn.execute("UPDATE skills SET state = ?, updated_at = ? WHERE slug = ?", (state, _now(), slug))
            if category is not None:
                conn.execute("UPDATE skills SET category = ?, updated_at = ? WHERE slug = ?", (tag_form(category), _now(), slug))
            if duplicate_of is not None:
                target = duplicate_of or None
                if target and (target == slug or conn.execute("SELECT 1 FROM skills WHERE slug = ?", (target,)).fetchone() is None):
                    raise ValueError("duplicate_of must name another skill in the bank")
                conn.execute("UPDATE skills SET duplicate_of = ? WHERE slug = ?", (target, slug))
            for tag in add_tags:
                tag = self.vocab.canonical(tag)
                if tag:
                    conn.execute("INSERT INTO skill_tags(slug, tag, origin) VALUES (?, ?, 'curated') "
                                 "ON CONFLICT(slug, tag) DO UPDATE SET origin = 'curated'", (slug, tag))
            for tag in remove_tags:
                tag = self.vocab.canonical(tag)
                if tag:
                    conn.execute("INSERT INTO skill_tags(slug, tag, origin) VALUES (?, ?, 'removed') "
                                 "ON CONFLICT(slug, tag) DO UPDATE SET origin = 'removed'", (slug, tag))
            self._index(conn, slug)
        self._embed([slug])
        self._mirror([slug])
        return self.get(slug, log=False)

    def write(self, name: str, description: str, body: str, *, tags=(), category: str = "", apps=(), slug: str = "") -> dict:
        """Write a skill of the bank's own. It is stored as a SKILL.md under the data folder and shelved."""
        name, description, body = str(name or "").strip(), " ".join(str(description or "").split()), str(body or "").strip()
        if not name or len(description) < 20 or len(body) < 40:
            raise ValueError("A skill needs a name, a description that says when to use it, and a procedure")
        slug = slugify(slug or name)
        if not _SLUG.match(slug):
            raise ValueError("The name does not make a usable identifier")
        source = self._own_source()
        with self._tx() as conn:
            holder = conn.execute("SELECT source_id FROM skills WHERE slug = ?", (slug,)).fetchone()
        if holder is not None and holder["source_id"] != source:
            raise ValueError(f"The bank already has '{slug}' from another source; choose another name")
        folder = self.dir / "own" / slug
        folder.mkdir(parents=True, exist_ok=True)
        import yaml
        front = {"name": name, "description": description}
        if category:
            front["category"] = tag_form(category)
        if tags:
            front["tags"] = [tag_form(t) for t in tags if tag_form(t)]
        if apps:
            front["apps"] = [tag_form(a) for a in apps if tag_form(a)]
        text = "---\n" + yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=1000) + "---\n\n" + body + "\n"
        (folder / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")
        self.scan(source)
        return self.get(slug, log=False)

    def export(self, slug: str, folder: str) -> dict:
        """Copy a skill, with its support files, into ``folder/<slug>/`` in the layout agent tools read."""
        skill = self.get(slug, log=False)
        if skill is None:
            raise KeyError(slug)
        target = Path(folder).expanduser().resolve() / slug.split("--")[0]
        target.mkdir(parents=True, exist_ok=True)
        import yaml
        front = {"name": skill["name"], "description": skill["description"]}
        for key in ("category", "version", "license"):
            if skill[key]:
                front[key] = skill[key]
        if skill["tags"]:
            front["tags"] = skill["tags"]
        if skill["origin_url"]:
            front["source"] = skill["origin_url"]
        text = "---\n" + yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=1000) + "---\n\n" + skill["body"]
        (target / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")
        copied = 1
        for item in skill["files"]:
            try:
                content = self.read_file(slug, item["path"])
            except (KeyError, OSError):
                continue
            destination = target / item["path"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content["text"], encoding="utf-8", newline="\n")
            copied += 1
        return {"slug": slug, "folder": str(target), "files": copied}

    # ---- the family's apps ---------------------------------------------------------------------------------

    def record_app(self, app_id: str, name: str, purpose: str, shelf: list[str], *, library: str = "") -> int:
        """Remember an app and the skills on its shelf; the skills get the app as a tag. Returns 1 if it changed."""
        app_id = tag_form(app_id)
        if not app_id:
            return 0
        if app_id not in self.vocab.tags:
            self.vocab.add(app_id, "app", name)
        shelf = sorted({str(s) for s in shelf})
        with self._tx(write=True) as conn:
            old = conn.execute("SELECT shelf FROM apps WHERE id = ?", (app_id,)).fetchone()
            conn.execute("""INSERT INTO apps(id, name, purpose, shelf, library, seen_at) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET name = excluded.name, purpose = excluded.purpose, shelf = excluded.shelf,
                  library = excluded.library, seen_at = excluded.seen_at""",
                         (app_id, name, purpose, _json(shelf), library, _now()))
            if old is not None and json.loads(old["shelf"]) == shelf:
                return 0
            before = {r["slug"] for r in conn.execute("SELECT slug FROM skill_tags WHERE tag = ? AND origin = 'shelf'", (app_id,))}
            conn.execute("DELETE FROM skill_tags WHERE tag = ? AND origin = 'shelf'", (app_id,))
            now = set()
            for slug in shelf:
                if conn.execute("SELECT 1 FROM skills WHERE slug = ?", (slug,)).fetchone():
                    conn.execute("INSERT OR IGNORE INTO skill_tags(slug, tag, origin) VALUES (?, ?, 'shelf')", (slug, app_id))
                    now.add(slug)
            for slug in before ^ now:
                self._index(conn, slug)
        return 1

    def apps(self) -> list[dict]:
        with self._tx() as conn:
            return [{"id": r["id"], "name": r["name"], "purpose": r["purpose"], "carries": len(json.loads(r["shelf"])),
                     "seen_at": r["seen_at"]} for r in conn.execute("SELECT * FROM apps ORDER BY name COLLATE NOCASE")]

    def assignable(self, app_id: str, slug: str) -> bool:
        """Whether the app's shelf can take this skill: it must come from the library that shelf copies from."""
        with self._tx() as conn:
            row = conn.execute("""SELECT a.library, src.kind, src.location FROM apps AS a, skills AS s
                LEFT JOIN sources AS src ON src.id = s.source_id WHERE a.id = ? AND s.slug = ?""",
                               (tag_form(app_id), slug)).fetchone()
        if row is None or not row["library"] or row["kind"] != "folder":
            return False
        return Path(row["library"]).resolve() == Path(row["location"]).resolve()

    def app(self, app_id: str, *, limit: int = 8) -> dict | None:
        """One app: the skills it carries and the ones the bank would add for what the app is for."""
        app_id = tag_form(app_id)
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM apps WHERE id = ?", (app_id,)).fetchone()
            if row is None:
                return None
            shelf = json.loads(row["shelf"])
            carried = []
            for slug in shelf:
                found = conn.execute(f"SELECT {self._SUMMARY} FROM skills AS s LEFT JOIN sources AS src "
                                     "ON src.id = s.source_id WHERE s.slug = ?", (slug,)).fetchone()
                carried.append(self._summary(conn, found) if found is not None else {"slug": slug, "name": slug, "unknown": True})
            suggested = []
            if limit > 0:
                need = f"{row['name'].replace('Hoard', '')} {row['purpose']}"
                foreign = {r["slug"] for r in conn.execute(
                    """SELECT slug FROM skill_tags WHERE origin != 'shelf' AND tag IN (SELECT id FROM apps)
                       GROUP BY slug HAVING SUM(tag = ?) = 0""", (app_id,))}  # written for other apps' tools
                ranked = [e for e in self._rank(conn, need, app_id) if e["slug"] not in shelf and e["slug"] not in foreign]
                floor = max(APP_SUGGEST_FLOOR, APP_SUGGEST_RATIO * ranked[0]["score"]) if ranked else 0
                ranked = [e for e in ranked if e["score"] >= floor]
                for entry in _rank.select(ranked, {e["slug"]: e["head"] for e in ranked}, limit):
                    found = conn.execute(f"SELECT {self._SUMMARY} FROM skills AS s LEFT JOIN sources AS src "
                                         "ON src.id = s.source_id WHERE s.slug = ?", (entry["slug"],)).fetchone()
                    item = self._summary(conn, found)
                    item["score"], item["why"] = round(entry["score"], 4), entry["why"]
                    suggested.append(item)
        for item in suggested:
            item["assignable"] = self.assignable(app_id, item["slug"])
            item["exportable"] = (not item["assignable"] and item["reuse"] == "free" and not item["flags"] and bool(row["library"])
                                  and not (Path(row["library"]) / item["slug"].split("--")[0]).exists())
        return {"id": row["id"], "name": row["name"], "purpose": row["purpose"], "library": row["library"],
                "carries": carried, "suggested": suggested}

    def unreported_gaps(self, min_hits: int = 2) -> list[dict]:
        with self._tx() as conn:
            return [dict(r) for r in conn.execute("""
                SELECT g.need, g.app, g.hits, g.best_slug FROM gaps AS g LEFT JOIN gap_reports AS p ON p.norm = g.norm
                WHERE g.resolved_by IS NULL AND g.hits >= ? AND p.norm IS NULL ORDER BY g.hits DESC""", (min_hits,))]

    def mark_gap_reported(self, need: str, target: str) -> None:
        norm = " ".join(sorted(tokens(need)))
        with self._tx(write=True) as conn:
            conn.execute("INSERT OR REPLACE INTO gap_reports(norm, target, at) VALUES (?, ?, ?)", (norm, target, _now()))

    # ---- first reading by a model ------------------------------------------------------------------------------

    def unreviewed(self, limit: int = 25) -> list[str]:
        """Candidates no model has read at their current text, the most complete first."""
        with self._tx() as conn:
            return [r["slug"] for r in conn.execute("""
                SELECT s.slug FROM skills AS s LEFT JOIN reviews AS r ON r.slug = s.slug AND r.sha256 = s.sha256
                WHERE s.state = 'candidate' AND s.missing = 0 AND s.duplicate_of IS NULL AND r.slug IS NULL
                ORDER BY s.quality DESC, s.slug LIMIT ?""", (limit,))]

    def record_review(self, slug: str, verdict: dict, *, shelve: bool = False) -> None:
        with self._tx(write=True) as conn:
            row = conn.execute("SELECT sha256, category FROM skills WHERE slug = ?", (slug,)).fetchone()
            if row is None:
                raise KeyError(slug)
            conn.execute("INSERT OR REPLACE INTO reviews(slug, sha256, model, procedure, quality, reason, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (slug, row["sha256"], verdict.get("model", ""), int(bool(verdict["procedure"])), int(verdict["quality"]),
                          verdict.get("reason", ""), _now()))
            for tag in verdict.get("tags", []):
                tag = self.vocab.canonical(tag)
                if tag in self.vocab.tags:
                    conn.execute("INSERT OR IGNORE INTO skill_tags(slug, tag, origin) VALUES (?, ?, 'model')", (slug, tag))
            if verdict.get("category") and not row["category"]:
                conn.execute("UPDATE skills SET category = ? WHERE slug = ?", (verdict["category"], slug))
            if shelve:
                conn.execute("UPDATE skills SET state = 'shelved', updated_at = ? WHERE slug = ? AND state = 'candidate'",
                             (_now(), slug))
            self._index(conn, slug)
        self._embed([slug])

    # ---- overview --------------------------------------------------------------------------------------------

    def tags(self, facet: str = "", *, lang: str = "en") -> list[dict]:
        """Every tag in use, with how many skills carry it, grouped by facet."""
        with self._tx() as conn:
            counts = {r["tag"]: r["n"] for r in conn.execute("""
                SELECT t.tag, COUNT(*) AS n FROM skill_tags AS t JOIN skills AS s ON s.slug = t.slug
                WHERE t.origin != 'removed' AND s.missing = 0 AND s.state != 'retired' AND s.duplicate_of IS NULL
                GROUP BY t.tag""")}
        out = [{"tag": tag, "facet": self.vocab.facet(tag), "label": self.vocab.label(tag, lang), "count": n}
               for tag, n in counts.items()]
        if facet:
            out = [t for t in out if t["facet"] == facet]
        out.sort(key=lambda t: (-t["count"], t["tag"]))
        return out

    def facets(self) -> dict:
        return {**self.vocab.facets, OPEN_FACET: "Other tags authors wrote"}

    def stats(self) -> dict:
        with self._tx() as conn:
            one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
            live = "missing = 0 AND duplicate_of IS NULL"
            return {
                "skills": one(f"SELECT COUNT(*) FROM skills WHERE {live} AND state != 'retired'"),
                "shelved": one(f"SELECT COUNT(*) FROM skills WHERE {live} AND state = 'shelved'"),
                "candidates": one(f"SELECT COUNT(*) FROM skills WHERE {live} AND state = 'candidate'"),
                "retired": one("SELECT COUNT(*) FROM skills WHERE state = 'retired'"),
                "copies": one("SELECT COUNT(*) FROM skills WHERE duplicate_of IS NOT NULL"),
                "flagged": one(f"SELECT COUNT(*) FROM skills WHERE {live} AND flags != '[]'"),
                "sources": one("SELECT COUNT(*) FROM sources"),
                "apps": one("SELECT COUNT(*) FROM apps"),
                "tags": one("SELECT COUNT(DISTINCT tag) FROM skill_tags WHERE origin != 'removed'"),
                "recommendations": one("SELECT COUNT(*) FROM usage WHERE event = 'served'"),
                "feedback": one("SELECT COUNT(*) FROM usage WHERE event IN ('helpful', 'unhelpful')"),
                "open_gaps": one("SELECT COUNT(*) FROM gaps WHERE resolved_by IS NULL"),
                "unread_candidates": one("""SELECT COUNT(*) FROM skills AS s LEFT JOIN reviews AS r
                    ON r.slug = s.slug AND r.sha256 = s.sha256 WHERE s.state = 'candidate' AND s.missing = 0
                    AND s.duplicate_of IS NULL AND r.slug IS NULL"""),
                "categories": {r[0] or "uncategorized": r[1] for r in conn.execute(
                    f"SELECT category, COUNT(*) FROM skills WHERE {live} AND state != 'retired' GROUP BY category ORDER BY 2 DESC")},
                "meaning_search": self.embedder is not None and one("SELECT COUNT(*) FROM skill_vecs") > 0,
                "meaning_indexed": one("SELECT COUNT(*) FROM skill_vecs"),
            }

    # ---- probes kept for the discovery feed ------------------------------------------------------------------

    def probed(self, repo: str) -> bool:
        with self._tx() as conn:
            return conn.execute("SELECT 1 FROM probes WHERE repo = ?", (repo.lower(),)).fetchone() is not None

    def note_probe(self, repo: str, found: bool, note: str = "") -> None:
        with self._tx(write=True) as conn:
            conn.execute("INSERT OR REPLACE INTO probes(repo, at, found, note) VALUES (?, ?, ?, ?)",
                         (repo.lower(), _now(), int(found), note[:200]))


def open_bank(data_dir, *, embedder=None, store=None, fetch=None, head=None) -> SkillBank:
    return SkillBank(Path(data_dir), embedder=embedder, store=store, fetch=fetch, head=head)
