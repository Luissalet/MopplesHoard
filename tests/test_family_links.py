"""«Enlaces de la familia» in Mopple: the shared routes are mounted when the vendored package brings ``fam_open``
(ahead of the SPA catch-all), and a copy without it still starts, the pages then opening a URI through
``GET /api/store/open``."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

from mopple_hoard import app as app_module

FAM_OPEN = "mopple_hoard.hoard_link.fam_open"
CLIENT = Path(__file__).resolve().parents[1] / "client" / "src"


def _paths(app):
    return [getattr(route, "path", "") for route in app.router.routes]


def test_the_vendored_copy_is_checked_for_fam_open(tmp_path, monkeypatch):
    monkeypatch.delitem(sys.modules, FAM_OPEN, raising=False)
    present = (Path(app_module.__file__).resolve().parent / "hoard_link" / "fam_open.py").exists()
    assert (app_module._optional_module(FAM_OPEN) is not None) is present
    app = app_module.create_app(tmp_path)
    assert ("/api/family/open" in _paths(app)) is present   # without it the pages open through /api/store/open


def test_fam_open_is_installed_ahead_of_the_spa_when_present(tmp_path, monkeypatch):
    seen = []

    def install_fastapi(app):
        seen.append([p for p in _paths(app) if p.startswith("/{")])
        app.add_api_route("/api/family/open", lambda: {"ok": True}, methods=["GET"])
        return {"installed": True}

    monkeypatch.setitem(sys.modules, FAM_OPEN, SimpleNamespace(install_fastapi=install_fastapi))
    app = app_module.create_app(tmp_path)
    assert seen == [[]]                                  # no catch-all yet when the family routes go in
    paths = _paths(app)
    spa = [i for i, p in enumerate(paths) if p.startswith("/{")]
    assert all(paths.index("/api/family/open") < i for i in spa)


def test_the_pages_link_family_uris():
    library = (CLIENT / "screens" / "Library.tsx").read_text(encoding="utf-8")
    recent = (CLIENT / "screens" / "Recent.tsx").read_text(encoding="utf-8")
    item = (CLIENT / "screens" / "Item.tsx").read_text(encoding="utf-8")
    links = (CLIENT / "components" / "FamilyLinks.tsx").read_text(encoding="utf-8")
    assert "<code>{hit.uri}</code>" not in library and "<FamilyLink" in library and "useFamilyLinks" in library
    assert "<code>{item.uri}</code>" not in recent and "<Detail" in recent and "<Detail" in library
    assert "useFamilyLinks" in item and "item-scope-inferred" in item
    detail, rows = ((CLIENT / part).read_text(encoding="utf-8") for part in ("screens/Detail.tsx", "components/Rows.tsx"))
    assert "<OpenInApp" in detail and "data-hoard-thing={uri}" in rows
    assert "uri-links.js" in links and "resolveOpen" in links
