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


def test_a_text_without_paragraphs_is_still_cut_into_passages(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    lines = "\n".join(f"línea {n} del registro" for n in range(4000))
    kept = c.post("/api/keep/file", params={"name": "r" * 400 + ".txt"}, content=lines.encode()).json()
    page = c.get("/api/store/item_page", params={"uri": kept["uri"], "scope_mode": "all"}).json()
    assert kept["passages"] > 40 and all(len(chunk["text"]) <= 2700 for chunk in page["chunks"])
    one = c.post("/api/keep/file", params={"name": "uno.txt"}, content=b"x" * 9000).json()
    assert one["passages"] == 5


def test_what_a_pdf_leaves_in_the_clipboard_is_kept_and_does_not_stop_the_library(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    store = bank_of(c.app).store
    kept = c.post("/api/keep", json={"text": "Del pdf\x00 copiado", "title": "Pegado"})
    assert kept.status_code == 200 and c.post("/api/keep", content=b'{"text": "medio \\ud83d emoji"}', headers={"Content-Type": "application/json"}).status_code == 200
    c.post("/api/brain/entities", json={"name": "Nulo", "type": "person", "summary": "a\x00b"})
    c.post("/api/brain/note", json={"title": "Después", "content": "sigue entrando"})
    sync(store, tmp_path)
    titles = {hit["title"] for hit in c.post("/api/store/recall", json={"query": "sigue copiado"}).json()["hits"]}
    assert {"Pegado", "Después"} <= titles


def test_a_note_that_cannot_be_copied_keeps_the_copy_it_had(tmp_path, monkeypatch):
    from mopple_hoard import brain_index
    c = client(tmp_path, monkeypatch)
    store = bank_of(c.app).store
    uri = c.post("/api/keep", json={"text": "la llave está en el patio", "title": "Llave"}).json()["uri"]
    sync(store, tmp_path)

    def broken(*_args):
        raise ValueError("no")
    monkeypatch.setattr(brain_index, "_copy_note", broken)
    monkeypatch.setattr(brain_index, "_READ", {})
    brain_index.sync(store, tmp_path)
    assert store.get_item(uri, scope_mode="all")["title"] == "Llave"


def test_a_name_too_long_is_said_and_a_note_comes_back_from_the_trash_once(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    assert c.put("/api/brain/note", json={"path": "n" * 300 + ".md", "content": "x"}).status_code == 400
    assert c.get("/api/brain/note", params={"path": "n" * 300 + ".md"}).status_code == 404
    c.put("/api/brain/note", json={"path": "V/uno.md", "content": "x"})
    trash = c.delete("/api/brain/note", params={"path": "V/uno.md"}).json()["trash_id"]
    assert [c.post(f"/api/brain/trash/{trash}/restore").status_code for _ in range(2)] == [200, 400]
    assert [n["path"] for n in c.get("/api/brain/tree").json()["notes"] if n["path"].startswith("V/")] == ["V/uno.md"]


def test_two_windows_do_not_write_over_each_other(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    put = lambda text, **more: c.put("/api/brain/note", json={"path": "V/uno.md", "content": text, **more})
    read = put("# uno\n").json()["note"]["content"]
    assert put("# uno\n\nde la otra ventana\n", before=read).status_code == 200
    assert put("# uno\n\nde esta\n", before=read).status_code == 409
    assert "de la otra" in c.get("/api/brain/note", params={"path": "V/uno.md"}).json()["content"]
    assert put("# uno\n\nde esta\n").status_code == 200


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


def _pdf(text):
    body = b"BT /F1 12 Tf 60 760 Td (" + text.encode("latin-1") + b") Tj ET"
    parts = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>", b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
             b"<</Length %d>>stream\n" % len(body) + body + b"\nendstream", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"]
    out, at = b"%PDF-1.4\n", []
    for n, part in enumerate(parts, 1):
        at.append(len(out))
        out += b"%d 0 obj" % n + part + b"endobj\n"
    end = len(out)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % p for p in at) + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % end


def test_a_pdf_is_read_and_a_document_gives_back_its_headings(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    kept = c.post("/api/keep/file", params={"name": "contrato.pdf"}, content=_pdf("La renta es de 820 euros al mes.")).json()
    page = c.get("/api/store/item_page", params={"uri": kept["uri"], "scope_mode": "all"}).json()
    assert "820 euros" in page["chunks"][0]["text"]
    text = "# Muros\n\nDos veranos.\n\n## Con cal\n\nDeja pasar el vapor.\n"
    note = c.post("/api/keep/file", params={"name": "muros.md"}, content=text.encode()).json()
    token = {"Authorization": "Bearer " + (tmp_path / "mcp-token").read_text().strip()} if (tmp_path / "mcp-token").exists() else {}
    got = c.get("/api/family/material", params={"uri": note["uri"], "type": "text/markdown"}, headers=token).json()["text"]
    assert "## Con cal\n\nDeja pasar el vapor." in got
    formats = {t["uri"]: t["formats"] for t in c.get("/api/family/things", params={"kind": "document"}, headers=token).json()["things"]}
    assert formats[note["uri"]] == ["text/markdown"] and formats[kept["uri"]] == ["document/pdf", "text/markdown"]
