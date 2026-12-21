"""Keeping something from the interface: a text, a file and what cannot be kept."""

from fastapi.testclient import TestClient

from mopple_hoard.app import create_app
from mopple_hoard.brain_index import sync
from mopple_hoard.skillbank.routes import bank_of


def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
    monkeypatch.setenv("MOPPLE_VECTOR_FILLER", "0")
    return TestClient(create_app(tmp_path))


def test_a_text_is_kept_with_its_first_line_as_title_and_opens_at_once(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    kept = c.post("/api/keep", json={"text": "Junta de 24 mm\n\nLa vende el almacén de la esquina."}).json()
    assert kept["title"] == "Junta de 24 mm"
    page = c.get("/api/store/item_page", params={"uri": kept["uri"], "scope_mode": "all"}).json()
    assert page["item"]["title"] == "Junta de 24 mm" and page["item"]["text"].strip() == "La vende el almacén de la esquina."
    one = c.post("/api/keep", json={"text": "Una sola línea"}).json()
    assert "Una sola línea" in c.get("/api/store/item_page", params={"uri": one["uri"], "scope_mode": "all"}).json()["item"]["text"]


def test_a_file_is_read_into_passages(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    kept = c.post("/api/keep/file", params={"name": "../garantía.txt"}, content="La caldera tiene garantía hasta marzo.".encode()).json()
    assert kept["kind"] == "document" and kept["passages"] == 1
    page = c.get("/api/store/item_page", params={"uri": kept["uri"], "scope_mode": "all"}).json()
    assert "garantía hasta marzo" in page["chunks"][0]["text"]
    assert not (tmp_path.parent / "garantía.txt").exists()


def test_nothing_to_keep_says_why(tmp_path, monkeypatch):
    answer = client(tmp_path, monkeypatch).post("/api/keep", json={"text": "  "})
    assert answer.status_code == 422 and isinstance(answer.json()["detail"], str)


def test_a_new_name_is_recognised_as_soon_as_it_reaches_the_library(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    c.post("/api/known", json={"uri": "hoard://x/note/1", "text": "Llamar a Bruno Sanz"})
    c.post("/api/brain/entities", json={"name": "Bruno Sanz", "type": "person", "summary": "Fontanero."})
    sync(bank_of(c.app).store, tmp_path)
    known = c.post("/api/known", json={"uri": "hoard://x/note/1", "text": "Llamar a Bruno Sanz"}).json()
    assert [n["name"] for n in known["names"]] == ["Bruno Sanz"]
