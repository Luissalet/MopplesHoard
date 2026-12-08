"""Fetch a public repository as a zip and unpack what a skill may need."""

from __future__ import annotations

import io
import re
import shutil
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

MAX_ZIP_BYTES = 200 * 1024 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 400 * 1024 * 1024
_BINARY = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".mov", ".mp3", ".wav", ".zip", ".gz", ".tar", ".7z",
           ".pdf", ".woff", ".woff2", ".ttf", ".otf", ".ico", ".exe", ".dll", ".so", ".dylib", ".bin", ".onnx",
           ".safetensors", ".blend", ".glb", ".fbx", ".psd"}
_SPEC = re.compile(
    r"^(?:https?://github\.com/)?(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/(?P<repo>[A-Za-z0-9._-]{1,100}?)(?:\.git)?"
    r"(?:/tree/(?P<tref>[^/@:\s]+)(?:/(?P<tpath>[^@:\s]+))?)?(?:@(?P<ref>[^:\s]+))?(?::(?P<path>\S+))?/?$")


def parse_spec(spec: str) -> dict:
    """owner/repo, a github.com URL (also /tree/<ref>/<path>), with optional @ref and :subpath."""
    match = _SPEC.match(str(spec or "").strip())
    if match is None:
        raise ValueError("Expected owner/repo or a github.com repository URL")
    parts = match.groupdict()
    path = (parts["path"] or parts["tpath"] or "").strip("/")
    if ".." in Path(path).parts:
        raise ValueError("The subpath must stay inside the repository")
    return {"owner": parts["owner"], "repo": parts["repo"], "ref": parts["ref"] or parts["tref"] or "", "path": path}


def spec_text(spec: dict) -> str:
    text = f"{spec['owner']}/{spec['repo']}"
    if spec.get("ref"):
        text += f"@{spec['ref']}"
    if spec.get("path"):
        text += f":{spec['path']}"
    return text


def download(spec: dict, *, timeout: float = 120.0) -> bytes:
    url = f"https://codeload.github.com/{spec['owner']}/{spec['repo']}/zip/{spec.get('ref') or 'HEAD'}"
    request = Request(url, headers={"User-Agent": "mopple-hoard-skillbank", "Accept": "application/zip"})
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
        data = response.read(MAX_ZIP_BYTES + 1)
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError("The repository archive is larger than the bank accepts")
    return data


def head_commit(spec: dict, *, timeout: float = 20.0) -> str:
    """The commit the ref points at now, or "" when it cannot be asked (offline, rate limit, private)."""
    url = f"https://api.github.com/repos/{spec['owner']}/{spec['repo']}/commits/{spec.get('ref') or 'HEAD'}"
    request = Request(url, headers={"User-Agent": "mopple-hoard-skillbank", "Accept": "application/vnd.github.sha"})
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
            commit = response.read(100).decode("ascii", errors="ignore").strip()
    except Exception:  # noqa: BLE001
        return ""
    return commit if re.fullmatch(r"[0-9a-f]{40}", commit) else ""


def unpack(data: bytes, target: Path) -> str:
    """Replace ``target`` with the text files of the archive, without its top folder. Returns the commit."""
    archive = zipfile.ZipFile(io.BytesIO(data))
    commit = (archive.comment or b"").decode("ascii", errors="ignore").strip()
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    root = target.resolve()
    total = 0
    for info in archive.infolist():
        parts = Path(info.filename).parts[1:]
        if info.is_dir() or not parts or ".." in parts or Path(info.filename).is_absolute():
            continue
        if info.file_size > MAX_FILE_BYTES or Path(parts[-1]).suffix.lower() in _BINARY:
            continue
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            break
        destination = (root / Path(*parts)).resolve()
        if root not in destination.parents:
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info) as source, open(destination, "wb") as sink:
            shutil.copyfileobj(source, sink)
    return commit if re.fullmatch(r"[0-9a-f]{40}", commit) else ""
