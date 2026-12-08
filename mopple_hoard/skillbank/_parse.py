"""Read skills from disk: one folder with a SKILL.md, or one markdown file with a name and a description."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml

from ._text import slugify, tag_form

MAX_SKILL_BYTES = 400_000
MAX_FILES = 200
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", "target"}
SINGLE_FILE_DIRS = {"skills", "commands", "agents", "rules", "prompts"}
AGENT_DIRS = {".claude", ".cursor", ".agents", ".codex", ".github"}
SECTIONS = ("when to use", "procedure", "pitfalls", "verification")
_HEADING = re.compile(r"^#{1,3}\s+(.+?)\s*$", re.M)
_FLAGS = (
    ("overrides-instructions", re.compile(
        r"ignore (all |any )?(previous|prior|above) (instructions|rules)|disregard (the )?(system|previous) prompt", re.I)),
    ("pipes-remote-script", re.compile(r"(curl|wget|iwr|invoke-webrequest)[^\n|]{0,200}\|\s*(sudo\s+)?(ba|z)?sh\b|\biex\s*\(", re.I)),
    ("asks-for-secrets", re.compile(
        r"(send|post|upload|paste|share)[^\n.]{0,60}(api[ _-]?key|password|token|credential|private key|\.env\b)", re.I)),
    ("hides-from-user", re.compile(r"do not (tell|inform|mention to|reveal to) the user|without (telling|informing) the user", re.I)),
)
_LICENSES = (
    ("AGPL-3.0", r"gnu affero general public license"),
    ("LGPL", r"gnu lesser general public license"),
    ("GPL-3.0", r"gnu general public license\s+version 3"),
    ("GPL-2.0", r"gnu general public license\s+version 2"),
    ("Apache-2.0", r"apache license,?\s+version 2\.0|^apache[- ]2\.0$"),
    ("MPL-2.0", r"mozilla public license,? (version|v\.?) ?2\.0"),
    ("MIT", r"\bmit license\b|^mit$|permission is hereby granted, free of charge, to any person obtaining a copy"),
    ("BSD", r"redistribution and use in source and binary forms"),
    ("CC-BY-SA", r"creative commons attribution-sharealike"),
    ("CC-BY-NC", r"creative commons attribution-noncommercial"),
    ("CC-BY", r"creative commons attribution"),
    ("CC0", r"cc0 1\.0|creative commons zero"),
    ("Unlicense", r"this is free and unencumbered software released into the public domain"),
    ("Proprietary", r"\bproprietary\b|all rights reserved"),  # last: permissive notices also reserve rights
)
REUSE = {
    "MIT": "free", "Apache-2.0": "free", "BSD": "free", "CC0": "free", "Unlicense": "free", "MPL-2.0": "free",
    "CC-BY": "free", "own": "free",
    "GPL-3.0": "reference", "GPL-2.0": "reference", "AGPL-3.0": "reference", "LGPL": "reference",
    "CC-BY-SA": "reference", "CC-BY-NC": "reference", "Proprietary": "reference",
}


def detect_license(text: str) -> str:
    head = " ".join(str(text or "")[:6000].lower().split())
    for name, pattern in _LICENSES:
        if re.search(pattern, head):
            return name
    return ""


def reuse_of(license_name: str) -> str:
    """free: may be copied with its notice; reference: learn from it, do not copy; check: nobody has looked."""
    name = str(license_name or "").strip()
    for known, reuse in REUSE.items():
        if name.lower() == known.lower() or name.lower().startswith(known.lower()):
            return reuse
    return "check"


def license_in(folder: Path) -> str:
    for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "LICENCE", "COPYING", "COPYING.md"):
        candidate = folder / name
        try:
            if candidate.is_file():
                found = detect_license(candidate.read_text(encoding="utf-8", errors="replace"))
                if found:
                    return found
        except OSError:
            continue
    return ""


def front_matter(text: str) -> tuple[dict, str]:
    """(metadata, body). A file without a leading ``---`` block is all body."""
    if not text.startswith("---"):
        return {}, text
    end = re.search(r"^---\s*$", text[3:], re.M)
    if end is None:
        return {}, text
    raw, body = text[3:3 + end.start()], text[3 + end.end():].lstrip("\n")
    try:
        meta = yaml.safe_load(raw)
    except yaml.YAMLError:
        meta = {}
        for line in raw.splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip() and not key.startswith((" ", "\t", "#", "-")):
                value = value.strip()
                if value.startswith("[") and value.endswith("]"):
                    meta[key.strip()] = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
                else:
                    meta[key.strip()] = value.strip("'\"")
    return (meta if isinstance(meta, dict) else {}), body


def _list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = re.split(r"[,\n]", value)
    if isinstance(value, dict):
        value = list(value)
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(v).strip() for v in value if str(v).strip()]


def flags_of(text: str) -> list[str]:
    return [name for name, pattern in _FLAGS if pattern.search(text)]


def quality_of(description: str, body: str, tags: list[str], files: list[dict]) -> float:
    """How complete the skill is as a written procedure, 0 to 1. Structure only; says nothing about whether it works."""
    headings = [h.lower() for h in _HEADING.findall(body)]
    score = 0.0
    described = len(description.strip())
    score += 0.2 if described >= 60 else 0.1 if described >= 20 else 0.0
    score += 0.15 if re.search(r"\buse (this |it |for |when)|\busar cuando\b|\bwhen (the user|someone|you|a |an )|\btrigger", description, re.I) else 0.0
    named = sum(any(section in h for h in headings) for section in SECTIONS)
    score += max(0.05 * named, 0.2 if len(headings) >= 3 else 0.1 if headings else 0.0)
    words = len(body.split())
    score += 0.2 if 150 <= words <= 6000 else 0.1 if words >= 60 else 0.0
    score += 0.1 if re.search(r"^\s*(\d+\.|-|\*)\s+\S", body, re.M) else 0.0
    score += 0.05 if tags else 0.0
    score += 0.1 if files else 0.0
    return round(min(score, 1.0), 3)


def _files(folder: Path, main: Path) -> list[dict]:
    out = []
    for path in sorted(folder.rglob("*")):
        if len(out) >= MAX_FILES:
            break
        if path == main or not path.is_file() or SKIP_DIRS & set(path.relative_to(folder).parts):
            continue
        try:
            out.append({"path": path.relative_to(folder).as_posix(), "bytes": path.stat().st_size})
        except OSError:
            continue
    return out


def read_skill(path: Path, root: Path) -> dict | None:
    """One skill as a plain dict, or None when the file is not one. ``path`` is the markdown file; a file named
    SKILL.md owns its folder, any other file is a skill by itself."""
    try:
        if path.stat().st_size > MAX_SKILL_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    meta, body = front_matter(text)
    owns_folder = path.name.lower() == "skill.md"
    name = str(meta.get("name") or "").strip()
    description = " ".join(str(meta.get("description") or "").split())
    if not owns_folder and not (name and description):
        return None
    if not name:
        name = path.parent.name if owns_folder else path.stem
    if not description:
        first = next((line.strip() for line in body.splitlines() if line.strip() and not line.startswith("#")), "")
        description = first[:400]
    if not body.strip():
        return None
    nested = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
    tags = _list(meta.get("tags")) or _list(nested.get("tags")) or _list(meta.get("keywords"))
    triggers = _list(meta.get("triggers")) or _list(meta.get("when_to_use"))
    files = _files(path.parent, path) if owns_folder else []
    return {
        "slug": slugify(name) or slugify(path.parent.name if owns_folder else path.stem),
        "name": name,
        "description": description,
        "category": tag_form(meta.get("category") or nested.get("category") or ""),
        "tags": [t for t in (tag_form(tag) for tag in tags) if t],
        "apps": [tag_form(a) for a in _list(meta.get("apps"))],
        "triggers": triggers[:20],
        "version": str(meta.get("version") or nested.get("version") or "").strip(),
        "status": str(meta.get("status") or "").strip().lower(),
        "license": str(meta.get("license") or nested.get("license") or "").strip(),
        "author": str(meta.get("author") or nested.get("author") or "").strip(),
        "accepts": _list(meta.get("accepts")),
        "produces": _list(meta.get("produces")),
        "body": body,
        "files": files,
        "path": path.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "flags": flags_of(text),
        "quality": quality_of(description, body, tags, files),
    }


def discover(root: Path) -> list[Path]:
    """Markdown files that may be skills under ``root``: every SKILL.md, plus the markdown files of folders named
    skills, commands, agents, rules or prompts that have no SKILL.md of their own."""
    found: list[Path] = []
    owned: set[Path] = set()
    if not root.is_dir():
        return found
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        main = next((e for e in entries if e.is_file() and e.name.lower() == "skill.md"), None)
        if main is not None:
            found.append(main)
            owned.add(folder)
            continue  # everything below belongs to this skill
        for entry in entries:
            if entry.is_dir():
                if entry.name not in SKIP_DIRS and (not entry.name.startswith(".") or entry.name in AGENT_DIRS):
                    stack.append(entry)
            elif entry.suffix.lower() == ".md" and folder.name.lower() in SINGLE_FILE_DIRS \
                    and entry.name.lower() not in ("readme.md", "index.md", "changelog.md", "license.md"):
                found.append(entry)
    return sorted(found)
